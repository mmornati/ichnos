"""Runs one unit: skip it if its last passing run still holds, else run it traced and remember."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import strace
from .footprint import Footprint, declared, from_trace, lexists
from .snapshot import Snapshot
from .store import Store, Unit


@dataclass
class Outcome:
    id: str
    status: str  # hit | pass | fail | untraced | impure | probation | flaky
    code: int = 0
    seconds: float = 0.0
    saved: float = 0.0
    why: list[str] | None = None
    entries: int = 0

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], 0.0) or k in ("id", "status", "code")}


def run_unit(unit: Unit, root: Path, store: Store, snapshot: Snapshot, *, skip: bool = True,
             strict_stat: bool = False, quiet: bool = False, cwd: Path | None = None, source: str = "",
             whole_tree: bool = False) -> Outcome:
    record, why = store.find(unit, snapshot) if skip else (None, ["skipping is off"])
    if record is not None:
        return Outcome(unit.id, "hit", saved=record.get("seconds", 0.0))
    cwd = cwd or Path.cwd()
    env = dict(os.environ, ICHNOS="1")
    out = subprocess.DEVNULL if quiet else None
    start = time.time()
    if whole_tree:
        # No tracing: the result is tied to every file, so it is only reused on identical files.
        code = subprocess.run(unit.argv, cwd=cwd, env=env, stdout=out, stderr=out).returncode
        seconds = time.time() - start
        if code == 0 and Snapshot.worktree(root).tree() != snapshot.tree():
            return Outcome(unit.id, "impure", 0, seconds, why=["the run changed files of the repository"])
        if code == 0:
            store.put(unit, Footprint(tree=snapshot.tree()), seconds, source)
        return Outcome(unit.id, "pass" if code == 0 else "fail", code, seconds, why=why, entries=1)
    if not strace.capabilities()["available"]:
        code = subprocess.run(unit.argv, cwd=cwd, env=env, stdout=out, stderr=out).returncode
        return Outcome(unit.id, "untraced" if code == 0 else "fail", code, time.time() - start, why=why)
    with tempfile.TemporaryDirectory(prefix="ichnos-") as tmp:
        trace = os.path.join(tmp, "trace")
        code = subprocess.run(strace.command(trace, unit.argv), cwd=cwd, env=env, stdout=out, stderr=out).returncode
        seconds = time.time() - start
        keep = os.environ.get("ICHNOS_KEEP_TRACE")  # debugging: keep the raw trace of each unit
        if keep and os.path.exists(trace):
            os.makedirs(keep, exist_ok=True)
            shutil.copy(trace, os.path.join(keep, unit.key()[:16] + ".trace"))
        with open(trace, errors="surrogateescape") as lines:
            footprint = from_trace(lines, str(root), snapshot, cwd=str(cwd), strict_stat=strict_stat,
                                   still_missing=lexists(str(root)))
    footprint.files.update(declared(unit.inputs, snapshot))
    if code != 0:
        # A failure is remembered too: not to skip anything, but to recognise a later lucky pass.
        if store.holds(unit, snapshot, "pass"):
            store.put(unit, Footprint(), seconds, source, "flaky")
            why = ["flaky: it passed before on the same files"]
        store.put(unit, footprint, seconds, source, "fail")
        return Outcome(unit.id, "fail", code, seconds, why=why)
    # A run that edits a file it also read has no stable input to remember.
    for path in footprint.files:
        before = snapshot.signatures.get(path)
        try:
            st = os.lstat(root / path)
        except OSError:
            return Outcome(unit.id, "impure", 0, seconds, why=[f"{path} was removed by the run"])
        if before is not None and before != (st.st_size, st.st_mtime_ns):
            return Outcome(unit.id, "impure", 0, seconds, why=[f"{path} was modified by the run"])
    if store.holds(unit, snapshot, "fail"):
        store.put(unit, Footprint(), seconds, source, "flaky")
        return Outcome(unit.id, "flaky", 0, seconds, why=["it failed before on the same files"])
    if store.flaky(unit):
        return Outcome(unit.id, "flaky", 0, seconds, why=why)
    if store.last_status(unit) == "fail":
        # One pass after a failure proves little: it has to pass again before it can be skipped.
        store.put(unit, footprint, seconds, source, "probation")
        return Outcome(unit.id, "probation", 0, seconds, why=["its last run failed"])
    store.put(unit, footprint, seconds, source)
    return Outcome(unit.id, "pass", 0, seconds, why=why, entries=footprint.size())
