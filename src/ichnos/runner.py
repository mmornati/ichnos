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
from .footprint import declared, from_trace, lexists
from .snapshot import Snapshot
from .store import Store, Unit


@dataclass
class Outcome:
    id: str
    status: str  # hit | pass | fail | untraced | impure
    code: int = 0
    seconds: float = 0.0
    saved: float = 0.0
    why: list[str] | None = None
    entries: int = 0

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], 0.0) or k in ("id", "status", "code")}


def run_unit(unit: Unit, root: Path, store: Store, snapshot: Snapshot, *, skip: bool = True,
             strict_stat: bool = False, quiet: bool = False, cwd: Path | None = None, source: str = "") -> Outcome:
    record, why = store.find(unit, snapshot) if skip else (None, ["skipping is off"])
    if record is not None:
        return Outcome(unit.id, "hit", saved=record.get("seconds", 0.0))
    cwd = cwd or Path.cwd()
    env = dict(os.environ, ICHNOS="1")
    out = subprocess.DEVNULL if quiet else None
    start = time.time()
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
        if code != 0:
            return Outcome(unit.id, "fail", code, seconds, why=why)
        with open(trace, errors="surrogateescape") as lines:
            footprint = from_trace(lines, str(root), snapshot, cwd=str(cwd), strict_stat=strict_stat,
                                   still_missing=lexists(str(root)))
    footprint.files.update(declared(unit.inputs, snapshot))
    # A run that edits a file it also read has no stable input to remember.
    for path in footprint.files:
        before = snapshot.signatures.get(path)
        try:
            st = os.lstat(root / path)
        except OSError:
            return Outcome(unit.id, "impure", 0, seconds, why=[f"{path} was removed by the run"])
        if before is not None and before != (st.st_size, st.st_mtime_ns):
            return Outcome(unit.id, "impure", 0, seconds, why=[f"{path} was modified by the run"])
    store.put(unit, footprint, seconds, source)
    return Outcome(unit.id, "pass", 0, seconds, why=why, entries=footprint.size())
