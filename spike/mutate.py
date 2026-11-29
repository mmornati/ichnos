#!/usr/bin/env python3
"""Safety check: breaks one file at a time, runs every class, compares with the selection.

A false negative is a class that fails because of the mutation but that the footprint
did not select. Run inside the container with the repo at /repo and results in /out.
"""
import concurrent.futures as cf
import json
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "/spike")
import harness  # noqa: E402

REPO = Path("/repo")
rows = [json.loads(l) for l in open("/out/traced.jsonl")]
FP = {r["class"]: r for r in rows}
IMPORT_DIRS = {"", "scripts", "tests", "tests/lib", "tests/install", "tests/lint", "tests/data"}
tracked = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout.split()


def git(*a):
    subprocess.run(["git", *a], cwd=REPO, capture_output=True, check=True)


def pick(rng, pattern, n):
    pool = sorted(f for f in tracked if re.search(pattern, f))
    return rng.sample(pool, min(n, len(pool)))


rng = random.Random(20261105)
MODIFY = (
    pick(rng, r"^scripts/[^/]+\.py$", 6) + pick(rng, r"^scripts/[^/]+\.sh$", 3) + pick(rng, r"^scripts/lib/", 1)
    + pick(rng, r"^config/.*\.(toml|json|ya?ml)$", 3) + pick(rng, r"^skills/.*\.md$", 2) + pick(rng, r"^agents/.*\.md$", 2)
    + pick(rng, r"^templates/", 2) + pick(rng, r"^web/", 2) + pick(rng, r"^docs/.*\.md$", 1) + ["install.sh"]
)
ADD = ["skills/spoor-new-skill/SKILL.md", "agents/spoor-new-agent.md", "scripts/spoor_new_script.py",
       "config/plans/spoor-new-plan.toml", "scripts/spoor-new.sh", "templates/spoor-new.md"]
DELETE = pick(rng, r"^config/(plans|shoes|sports|strength)/", 1) + pick(rng, r"^skills/.*\.md$", 1) + pick(rng, r"^templates/", 1)
MUTATIONS = [("C", "control")] + [("M", f) for f in MODIFY] + [("A", f) for f in ADD] + [("D", f) for f in DELETE]


def apply(kind, path):
    target = REPO / path
    if kind == "D":
        target.unlink()
    elif kind == "A":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("spoor mutation: new file\n" if not path.endswith(".py") else "raise RuntimeError('spoor')\n")
    elif kind == "M":
        data = target.read_bytes()
        if path.endswith(".py"):
            target.write_bytes(b"raise RuntimeError('spoor')\n" + data)
        elif path.endswith(".sh"):
            lines = data.split(b"\n", 1)
            target.write_bytes(lines[0] + b"\nexit 99\n" + (lines[1] if len(lines) > 1 else b""))
        elif path.endswith((".toml", ".json", ".yml", ".yaml")):
            target.write_bytes(b"{{{ spoor mutation\n" + data)
        else:
            target.write_bytes(b"")


def selected(kind, path, fp, relaxed):
    content = set(fp["reads"]) | set(fp["stats"])
    lists = set(fp["lists"]) - (IMPORT_DIRS if relaxed else set())
    if kind != "A" and path in content:
        return True
    if kind in "AD":
        parent = str(Path(path).parent) if "/" in path else ""
        return parent in lists or path in fp["missing"]
    return False


def run_all():
    with cf.ThreadPoolExecutor(10) as ex:
        return {r["class"]: r["rc"] for r in ex.map(lambda c: harness.run_class(c, False), FP)}


subprocess.run("find . -name __pycache__ -type d -prune -exec rm -rf {} +", shell=True, cwd=REPO)
baseline = None
with open("/out/mutations.jsonl", "w") as fh:
    for kind, path in MUTATIONS:
        if kind != "C":
            apply(kind, path)
        rcs = run_all()
        failed = {c for c, rc in rcs.items() if rc != 0}
        git("checkout", "-q", "--", ".")
        git("clean", "-qfd", "--exclude=__pycache__")
        if kind == "C":
            baseline = failed
        caused = failed - baseline
        sel_strict = {c for c, f in FP.items() if kind != "C" and selected(kind, path, f, False)}
        sel_relaxed = {c for c, f in FP.items() if kind != "C" and selected(kind, path, f, True)}
        row = dict(kind=kind, path=path, failed=len(caused), selected_strict=len(sel_strict),
                   selected_relaxed=len(sel_relaxed), fn_strict=sorted(caused - sel_strict),
                   fn_relaxed=sorted(caused - sel_relaxed), baseline=sorted(baseline))
        fh.write(json.dumps(row) + "\n")
        fh.flush()
        print(kind, path, "failed", len(caused), "sel", len(sel_strict), len(sel_relaxed),
              "FN", len(row["fn_strict"]), len(row["fn_relaxed"]), flush=True)
