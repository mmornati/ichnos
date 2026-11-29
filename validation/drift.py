#!/usr/bin/env python3
"""Checks the central claim on a real repository: a remembered result that still validates after
the repository moved on is still correct.

    drift.py <repo> <old-rev> <new-rev> <out-dir> [jobs]

1. At <old-rev>, runs every unittest class under Ichnos and remembers the passing ones.
2. At <new-rev>, asks Ichnos which classes it would skip.
3. Runs those skipped classes anyway. Each must pass, and must read exactly what it read before.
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

repo, old, new, out = Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4])
jobs = sys.argv[5] if len(sys.argv) > 5 else "8"
out.mkdir(parents=True, exist_ok=True)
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
DIRS = os.environ.get("TEST_DIRS", "tests").split()


def units():
    ids = json.loads(subprocess.run([sys.executable, "-c", DISCOVER, *DIRS], cwd=repo, capture_output=True,
                                    text=True, check=True).stdout)
    return [{"id": i, "cmd": [sys.executable, "-m", "unittest", i]} for i in ids]


def batch(name, specs, store, *flags, env=None):
    file, report = out / f"{name}.units.json", out / f"{name}.json"
    file.write_text(json.dumps(specs))
    start = time.time()
    subprocess.run([sys.executable, "-m", "ichnos", "batch", str(file), "--store", str(store), "--jobs", jobs,
                    "--report", str(report), *flags], cwd=repo, env=dict(os.environ, **(env or {})),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rows = json.loads(report.read_text())
    return rows, time.time() - start


def count(rows, status):
    return sum(r["status"] == status for r in rows)


def checkout(rev):
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "--force", rev], check=True)
    subprocess.run(["git", "-C", str(repo), "clean", "-qfdx"], check=True)


result = {}
checkout(old)
specs = units()
plain, wall_plain = batch("old-plain", specs, out / "none", "--no-skip", env={"ICHNOS_NO_TRACE": "1"})
checkout(old)
traced, wall_traced = batch("old-traced", specs, out / "memo")
cpu = lambda rows: sum(r.get("seconds", 0) for r in rows)
result["old"] = dict(units=len(specs), remembered=count(traced, "pass"), failed=count(traced, "fail"),
                     impure=count(traced, "impure"), wall_plain=round(wall_plain), wall_traced=round(wall_traced),
                     cpu_plain=round(cpu(plain)), cpu_traced=round(cpu(traced)))
print(json.dumps(result["old"]), flush=True)

checkout(new)
specs = units()
second, wall_second = batch("new", specs, out / "memo")
hits = {r["id"] for r in second if r["status"] == "hit"}
result["new"] = dict(units=len(specs), skipped=len(hits), ran=len(specs) - len(hits), failed=count(second, "fail"),
                     wall=round(wall_second), seconds_skipped=round(sum(r.get("saved", 0) for r in second)))
print(json.dumps(result["new"]), flush=True)

# The check: run what was skipped, into a separate memory, and compare.
snapshot = Snapshot.worktree(repo)
forced, _ = batch("forced", [s for s in specs if s["id"] in hits], out / "memo-forced", "--no-skip")
wrong, different, examples = [], [], []
for spec in specs:
    if spec["id"] not in hits:
        continue
    unit = Unit(spec["id"], spec["cmd"])
    status = next(r["status"] for r in forced if r["id"] == spec["id"])
    if status != "pass":
        wrong.append((spec["id"], status))
        continue
    kept, _ = Store(out / "memo").find(unit, snapshot)
    fresh, _ = Store(out / "memo-forced").find(unit, snapshot)
    a, b = Footprint.from_json(kept["footprint"]).to_json(), Footprint.from_json(fresh["footprint"]).to_json()
    if a != b:
        different.append(spec["id"])
        if len(examples) < 5:
            diff = {k: sorted(set(a[k]) ^ set(b[k]))[:6] for k in a if set(a[k]) != set(b[k])}
            examples.append((spec["id"], diff))
result["check"] = dict(skipped_then_run=len(hits), did_not_pass=wrong, footprint_differs=len(different),
                       examples=examples)
print(json.dumps(result["check"]), flush=True)
(out / "result.json").write_text(json.dumps(result, indent=1))
