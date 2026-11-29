#!/usr/bin/env python3
"""Throwaway feasibility spike: trace each test class, write its footprint as JSON.

Run inside the spoor-spike container, with the repo at /repo and results in /out.
"""
import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = "/repo"
OUT = Path("/out")
SYSCALLS = "openat,execve,getdents64,newfstatat,statx,faccessat,faccessat2,readlinkat"
BEGIN, END = "/tmp/.spoor-copy-begin", "/tmp/.spoor-copy-end"

RUNNER = f"""
import os, sys, unittest
sys.path.insert(0, {REPO!r})
from tests.lib import sandbox
_init = sandbox.Sandbox.__init__
def init(self, *a, **k):
    # Marks the copy phase in the syscall stream: not a dependency of the test.
    try: os.stat({BEGIN!r})
    except OSError: pass
    try: _init(self, *a, **k)
    finally:
        try: os.stat({END!r})
        except OSError: pass
sandbox.Sandbox.__init__ = init
sys.exit(not unittest.TextTestRunner(verbosity=0).run(
    unittest.defaultTestLoader.loadTestsFromName(sys.argv[1])).wasSuccessful())
"""

LINE = re.compile(r"^(\d+)\s+(?:<\.\.\. )?(\w+)(?: resumed>)?(.*)$")
PATH_ARG = re.compile(r'(?:AT_FDCWD<([^>]*)>|\d+<([^>]*)>)?(?:, )?"([^"]*)"')
FD_ARG = re.compile(r"^\(\d+<([^>]*)>")
SANDBOX = re.compile(r"^/tmp/arc-test-[^/]+/repo(?:/(.*))?$")


def to_repo(path):
    """Maps an absolute path to a repo-relative one (through the sandbox), or None."""
    path = os.path.normpath(path)
    m = SANDBOX.match(path)
    if m:
        return m.group(1) or ""
    if path == REPO:
        return ""
    if path.startswith(REPO + "/"):
        return path[len(REPO) + 1:]
    return None


PYC = re.compile(r"^(.*/)?__pycache__/([^/.]+)\.[^/]*\.pyc$")


def source_of(rel):
    """Bytecode is a read of its source: dropping it would hide the dependency."""
    m = PYC.match(rel)
    return f"{m.group(1) or str()}{m.group(2)}.py" if m else rel


def noise(rel):
    return rel.startswith(".git/") or rel == ".git" or "__pycache__" in rel or rel.endswith(".pyc")


def analyse(trace_path):
    reads, stats, lists, missing, execs = set(), set(), set(), set(), set()
    naive = set()
    pending, depth = {}, 0
    with open(trace_path, errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            m = LINE.match(line)
            if not m:
                continue
            pid, call, rest = m.groups()
            if rest.endswith("<unfinished ...>"):
                pending[pid] = (call, rest[: -len("<unfinished ...>")])
                continue
            if "resumed>" in line and pid in pending:
                call, head = pending.pop(pid)
                rest = head + rest
            if call != "execve" and BEGIN in rest:
                depth += 1
                continue
            if call != "execve" and END in rest:
                depth = max(0, depth - 1)
                continue
            ok = re.search(r"= (\d+|0x[0-9a-f]+)(?:<[^>]*>)?\s*$", rest) is not None
            if call == "execve":
                pm = re.match(r'\("([^"]*)"', rest)
                if pm and ok and depth == 0:
                    execs.add(os.path.basename(pm.group(1)))
                continue
            if call == "getdents64":
                fm = FD_ARG.match(rest)
                if fm:
                    rel = to_repo(fm.group(1))
                    if rel is not None and not noise(rel):
                        naive.add(rel + "/")
                        if depth == 0:
                            lists.add(rel)
                continue
            pm = PATH_ARG.search(rest)
            if not pm:
                continue
            base = pm.group(1) or pm.group(2) or "/"
            path = pm.group(3)
            full = path if path.startswith("/") else os.path.join(base, path)
            rel = to_repo(full)
            rel = source_of(rel) if rel is not None else None
            if rel is None or noise(rel):
                continue
            if call == "openat":
                if "O_WRONLY" in rest or "O_RDWR" in rest:
                    continue
                if ok:
                    naive.add(rel)
                    if depth == 0:
                        (lists if "O_DIRECTORY" in rest else reads).add(rel)
                elif depth == 0 and "ENOENT" in rest:
                    missing.add(rel)
            elif depth == 0:
                if ok:
                    stats.add(rel)
                elif "ENOENT" in rest:
                    missing.add(rel)
    return dict(reads=reads, stats=stats, lists=lists, missing=missing, execs=execs, naive=naive)


def run_class(cid, traced):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HOME="/root")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="spoor-") as tmp:
        trace = os.path.join(tmp, "t")
        cmd = [sys.executable, "-c", RUNNER, cid]
        if traced:
            cmd = ["strace", "-f", "-qq", "-y", "-s", "4096", "-e", f"trace={SYSCALLS}", "-o", trace] + cmd
        t0 = time.time()
        try:
            rc = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, timeout=900).returncode
        except subprocess.TimeoutExpired:
            rc = -1
        dt = time.time() - t0
        row = {"class": cid, "rc": rc, "seconds": round(dt, 2)}
        if traced and os.path.exists(trace):
            row["trace_mb"] = round(os.path.getsize(trace) / 1e6, 1)
            row.update({k: sorted(v) for k, v in analyse(trace).items()})
        return row


def discover():
    sys.path.insert(0, REPO)
    os.chdir(REPO)
    tiers = {"a": "tests/install", "b": "tests/lint", "d": "tests/data"}
    out = {}

    def walk(s):
        for x in s:
            if isinstance(x, unittest.TestSuite):
                yield from walk(x)
            else:
                yield x

    for tier, path in tiers.items():
        suite = unittest.defaultTestLoader.discover(path, pattern="test_*.py", top_level_dir=REPO)
        for case in walk(suite):
            c = type(case)
            if c.__name__ == "_FailedTest":
                print("DISCOVERY FAILURE", case, file=sys.stderr)
                continue
            out[f"{c.__module__}.{c.__name__}"] = tier
    return out


def main():
    mode, workers = sys.argv[1], int(sys.argv[2])
    classes = discover()
    traced = mode == "traced"
    done = 0
    t0 = time.time()
    with open(OUT / f"{mode}.jsonl", "w") as fh, cf.ThreadPoolExecutor(workers) as ex:
        futures = {ex.submit(run_class, c, traced): c for c in classes}
        for f in cf.as_completed(futures):
            row = f.result()
            row["tier"] = classes[row["class"]]
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            done += 1
            if done % 100 == 0:
                print(mode, done, "/", len(classes), round(time.time() - t0), "s", flush=True)
    print(mode, "wall", round(time.time() - t0), "s", flush=True)


if __name__ == "__main__":
    main()
