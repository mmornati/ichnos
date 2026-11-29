#!/usr/bin/env python3
"""Replays real main-branch changes against the traced footprints.

usage: replay.py <testbed> <traced.jsonl> <untraced.jsonl> <n_merges>
"""
import collections
import fnmatch
import json
import re
import statistics as st
import subprocess
import sys
from pathlib import Path

repo, traced_f, untraced_f, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True).stdout
tracked = set(git("ls-files").split("\n")) - {""}
tracked_dirs = {str(p) for f in tracked for p in Path(f).parents} | {""}

rows = [json.loads(l) for l in open(traced_f)]
times = {}
if Path(untraced_f).exists():
    times = {r["class"]: r["seconds"] for r in map(json.loads, open(untraced_f))}
IMPORT_PROBE = re.compile(r"(\.abi3\.so|\.so|\.cpython-\d+[^/]*\.so)$|/__init__\.py$")
IMPORT_LIST_DIRS = {"", "scripts", "tests", "tests/lib", "tests/install", "tests/lint", "tests/data"}

# Footprints of the non-test jobs, as extracted from what they declare (Dockerfile COPY, etc.).
JOBS = {
    "docs": ["docs/**", "overrides/**", "mkdocs.yml", "requirements-docs.txt"],
    "docker": ["Dockerfile", ".dockerignore", "scripts/**", "web/**", "config/**", "VERSION",
               "deploy/chat/Dockerfile", "tests/evals/fixtures/base-week/**"],
    "shellcheck": ["install.sh", "scripts/*.sh", "scripts/lib/*.sh", "tests/lib/stubs/*"],
    "macos-app": ["macos/**", "scripts/test-macos-update.sh", "tests/install/test_engine_update.py",
                  "tests/lint/test_macos_updates.py"],
}
ALWAYS = [".github/workflows/tests.yml"]
IGNORE = [".github/workflows/claude*.yml", ".github/workflows/pr-labeler.yml", ".claude/**", ".impeccable/**",
          ".gitignore", ".gitattributes", "LICENSE", "graft.yaml", ".github/workflows/graft-yaml.yml"]


def match(path, patterns):
    return any(fnmatch.fnmatch(path, p) or (p.endswith("/**") and path.startswith(p[:-2])) for p in patterns)


fp = {}
for r in rows:
    fp[r["class"]] = dict(
        tier=r["tier"],
        content=set(r["reads"]) | set(r["stats"]),
        lists=set(r["lists"]),
        # Directories scanned by Python's import machinery alone are kept apart.
        lists_noimport=set(r["lists"]) - IMPORT_LIST_DIRS,
        missing={m for m in r["missing"] if not IMPORT_PROBE.search(m)},
        naive=set(r["naive"]),
    )
known = set().union(*(f["content"] | f["missing"] for f in fp.values()))
listed = set().union(*(f["lists"] for f in fp.values()))


def selected(status, path, f, strict_lists=True):
    if status != "A" and path in f["content"]:
        return True
    if status in "AD":
        parent = str(Path(path).parent) if "/" in path else ""
        dirs = f["lists"] if strict_lists else f["lists_noimport"]
        if parent in dirs or path in f["missing"]:
            return True
    return False


merges = git("log", "--first-parent", "main", f"-{n}", "--format=%H").split()
tier_total = collections.Counter()
for c, r in fp.items():
    tier_total[r["tier"]] += times.get(c, 0)
total = sum(tier_total.values())

out = collections.Counter()
frac_strict, frac_relaxed, frac_tiers, unknown_files = [], [], [], collections.Counter()
per_commit = []
for sha in merges:
    raw = git("diff", "--name-status", "--no-renames", f"{sha}^1", sha)
    changes = [(l.split("\t")[0][0], l.split("\t")[1]) for l in raw.splitlines() if "\t" in l]
    if not changes:
        continue
    out["commits"] += 1
    paths = [p for _, p in changes]
    full = False
    unknowns = []
    for s, p in changes:
        if match(p, ALWAYS):
            full = True
        known_job = any(match(p, pats) for pats in JOBS.values())
        parent = str(Path(p).parent) if "/" in p else ""
        known_test = p in known or (s in "AD" and parent in listed)
        if not (known_job or known_test or match(p, IGNORE)):
            unknowns.append(p)
    if unknowns:
        full = True
        unknown_files.update(unknowns)
        out["unknown_forces_full"] += 1
    if any(match(p, ALWAYS) for p in paths):
        out["workflow_forces_full"] += 1
    strict = {c for c, f in fp.items() if any(selected(s, p, f) for s, p in changes)}
    relaxed = {c for c, f in fp.items() if any(selected(s, p, f, False) for s, p in changes)}
    if full:
        strict = relaxed = set(fp)
        out["full_runs"] += 1
    wt = lambda cs: sum(times.get(c, 0) for c in cs) / total if total else len(cs) / len(fp)
    tiers = {fp[c]["tier"] for c in relaxed}
    jobs = {j for j, pats in JOBS.items() if full or any(match(p, pats) for p in paths)}
    for j in jobs:
        out["job_" + j] += 1
    for t in tiers:
        out["tier_" + t] += 1
    if not relaxed:
        out["no_tests_at_all"] += 1
    frac_strict.append(wt(strict))
    frac_relaxed.append(wt(relaxed))
    frac_tiers.append(sum(tier_total[t] for t in tiers) / total if total else 0)
    per_commit.append(dict(sha=sha[:7], files=len(paths), strict=round(wt(strict), 3), relaxed=round(wt(relaxed), 3),
                           full=full, unknowns=unknowns[:5]))

print("commits replayed", out["commits"], "| known paths", len(known), "of tracked", len(tracked))
print("forced full: workflow", out["workflow_forces_full"], "unknown-file", out["unknown_forces_full"], "total", out["full_runs"])
print("no test selected at all", out["no_tests_at_all"])
print("jobs:", {k: v for k, v in out.items() if k.startswith(("job_", "tier_"))})
print("test-seconds per tier:", {k: round(v) for k, v in tier_total.items()}, "total", round(total))
for name, xs in (("per-class strict", frac_strict), ("per-class relaxed", frac_relaxed), ("per-tier", frac_tiers)):
    print(f"{name}: share of test time still run: mean={st.mean(xs):.2f} median={st.median(xs):.2f} "
          f"p75={sorted(xs)[len(xs) * 3 // 4]:.2f}")
print("top unknown files:", unknown_files.most_common(15))

# How discriminating are the footprints: how many classes does each file reach?
reach = collections.Counter()
for c, f in fp.items():
    for p in f["content"]:
        if p in tracked:
            reach[p] += 1
vals = sorted(reach.values())
print(f"tracked files in a footprint: {len(reach)}; classes reached per file median={st.median(vals)} "
      f"p90={vals[len(vals) * 9 // 10]} max={vals[-1]} of {len(fp)}")
print("widest:", reach.most_common(12))
sizes = {t: [] for t in "abd"}
naive = {t: [] for t in "abd"}
for f in fp.values():
    sizes[f["tier"]].append(len(f["content"] & tracked))
    naive[f["tier"]].append(len(f["naive"] & tracked))
for t in "abd":
    print(f"tier {t}: footprint size median={st.median(sizes[t])} max={max(sizes[t])}; "
          f"without the copy window median={st.median(naive[t])}")
never = sorted(tracked - set(reach))
print("tracked files read by no test class:", len(never))
print("by top dir:", collections.Counter(p.split("/")[0] for p in never).most_common(12))
Path(traced_f).with_name("replay.json").write_text(json.dumps(per_commit, indent=0))
