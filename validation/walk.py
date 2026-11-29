#!/usr/bin/env python3
"""Walks the main line of a repository merge by merge, as CI would, and audits every skip.

    walk.py <repo> <out-dir> <jobs> <rev> [<rev> ...]     (oldest first)

At each revision Ichnos runs with the memory built so far. Every class it skipped is then run
anyway, into a separate memory: it must pass, and must read exactly what the remembered run read.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from ichnos.footprint import Footprint
from ichnos.snapshot import Snapshot
from ichnos.store import Store, Unit

repo, out, jobs, revs = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4:]
out.mkdir(parents=True, exist_ok=True)
DIRS = os.environ.get("TEST_DIRS", "tests").split()
DISCOVER = """
import sys, unittest, json
sys.path.insert(0, '.')
seen = {}
def walk(s):
    for x in s:
        if isinstance(x, unittest.TestSuite): walk(x)
        elif type(x).__name__ != '_FailedTest': seen[type(x).__module__ + '.' + type(x).__name__] = 1
for d in sys.argv[1:]:
    walk(unittest.defaultTestLoader.discover(d, pattern='test_*.py', top_level_dir='.'))
print(json.dumps(sorted(seen)))
"""


def batch(name, specs, store, *flags):
    file, report = out / f"{name}.units.json", out / f"{name}.json"
    file.write_text(json.dumps(specs))
    start = time.time()
    subprocess.run([sys.executable, "-m", "ichnos", "batch", str(file), "--store", str(store), "--jobs", jobs,
                    "--report", str(report), *flags], cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return json.loads(report.read_text()), time.time() - start


steps = []
for n, rev in enumerate(revs):
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "--force", rev], check=True)
    subprocess.run(["git", "-C", str(repo), "clean", "-qfdx"], check=True)
    ids = json.loads(subprocess.run([sys.executable, "-c", DISCOVER, *DIRS], cwd=repo, capture_output=True,
                                    text=True, check=True).stdout)
    specs = [{"id": i, "cmd": [sys.executable, "-m", "unittest", i]} for i in ids]
    rows, wall = batch(f"{n:02d}", specs, out / "memo")
    hits = {r["id"]: r.get("saved", 0) for r in rows if r["status"] == "hit"}
    step = dict(rev=rev[:7], units=len(specs), skipped=len(hits), failed=sum(r["status"] == "fail" for r in rows),
                wall=round(wall), seconds_skipped=round(sum(hits.values())),
                seconds_run=round(sum(r.get("seconds", 0) for r in rows)))
    if hits and n:
        snapshot = Snapshot.worktree(repo)
        forced, _ = batch(f"{n:02d}-audit", [s for s in specs if s["id"] in hits], out / f"audit-{n:02d}", "--no-skip")
        status = {r["id"]: r["status"] for r in forced}
        wrong, differs = [], []
        for spec in specs:
            if spec["id"] not in hits:
                continue
            if status[spec["id"]] != "pass":
                wrong.append([spec["id"], status[spec["id"]]])
                continue
            unit = Unit(spec["id"], spec["cmd"])
            kept, _ = Store(out / "memo").find(unit, snapshot)
            fresh, _ = Store(out / f"audit-{n:02d}").find(unit, snapshot)
            a = Footprint.from_json(kept["footprint"]).to_json()
            b = Footprint.from_json(fresh["footprint"]).to_json()
            if a != b:
                differs.append([spec["id"], {k: sorted(set(a[k]) ^ set(b[k]))[:5] for k in a if set(a[k]) != set(b[k])}])
        step.update(audited=len(hits), wrong=wrong, footprint_differs=len(differs), examples=differs[:4])
    steps.append(step)
    print(json.dumps(step), flush=True)
    (out / "walk.json").write_text(json.dumps(steps, indent=1))
