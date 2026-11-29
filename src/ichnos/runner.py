"""Runs one unit: skip it if its last passing run still holds, else run it traced and remember."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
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
    if tracer() != "strace":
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
    return conclude(unit, root, store, snapshot, code, seconds, footprint, why, source)


def conclude(unit: Unit, root: Path, store: Store, snapshot: Snapshot, code: int, seconds: float,
             footprint: Footprint | None, why: list[str] | None, source: str = "") -> Outcome:
    """Decides what to remember of a run that was traced (or not: no footprint)."""
    if footprint is None:
        return Outcome(unit.id, "untraced" if code == 0 else "fail", code, seconds, why=why)
    footprint.files.update(declared(unit.inputs + workflow_file(), snapshot))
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


def workflow_file() -> list[str]:
    """In GitHub Actions, the workflow that runs the unit: no command reads it, yet it decides the
    tools, their versions and the steps around. ICHNOS_WORKFLOW_INPUT=0 leaves it out."""
    # GITHUB_WORKFLOW_REF: owner/repo/.github/workflows/ci.yml@refs/heads/main
    path = os.environ.get("GITHUB_WORKFLOW_REF", "").split("@")[0].split("/", 2)[-1]
    if os.environ.get("ICHNOS_WORKFLOW_INPUT") == "0" or not path.startswith(".github/"):
        return []
    return [path]


def tracer() -> str:
    """Which tracer runs here: "ebpf", "strace" or "none". ICHNOS_TRACER forces one of the first two."""
    from . import ebpf

    wanted = os.environ.get("ICHNOS_TRACER", "auto")
    if os.environ.get("ICHNOS_NO_TRACE") == "1":
        return "none"
    if wanted in ("auto", "ebpf") and ebpf.available():
        return "ebpf"
    if wanted in ("auto", "strace") and strace.capabilities()["available"]:
        return "strace"
    return "none"


def run_units(units: list[Unit], root: Path, store: Store, snapshot: Snapshot, *, skip: bool = True,
              strict_stat: bool = False, quiet: bool = False, cwd: Path | None = None, source: str = "",
              jobs: int = 1, report=None) -> list[Outcome]:
    """Runs many units. With eBPF one session watches them all, and the trace is read at the end."""
    import concurrent.futures

    from . import ebpf

    report = report or (lambda outcome: None)
    cwd = cwd or Path.cwd()

    def each(function, items):
        with concurrent.futures.ThreadPoolExecutor(max(jobs, 1)) as pool:
            return list(pool.map(function, items))

    def with_strace(unit: Unit) -> Outcome:
        outcome = run_unit(unit, root, store, snapshot, skip=skip, strict_stat=strict_stat, quiet=quiet,
                           cwd=cwd, source=source)
        report(outcome)
        return outcome

    if tracer() != "ebpf":
        return each(with_strace, units)

    outcomes: dict[int, Outcome] = {}
    reasons: dict[int, list[str]] = {}
    for index, unit in enumerate(units):
        record, why = store.find(unit, snapshot) if skip else (None, ["skipping is off"])
        if record is not None:
            outcomes[index] = Outcome(unit.id, "hit", saved=record.get("seconds", 0.0))
            report(outcomes[index])
        else:
            reasons[index] = why
    if reasons:
        try:
            try:
                session = ebpf.Session(root=str(root))
            except RuntimeError:
                session = ebpf.Session(root=str(root))  # bpftrace sometimes fails to start: once more
        except (OSError, RuntimeError) as error:
            if os.environ.get("ICHNOS_TRACER") == "ebpf":
                raise SystemExit(f"ichnos: ICHNOS_TRACER=ebpf was asked for, but {error}")
            # bpftrace is installed but cannot attach here: strace from now on.
            os.environ["ICHNOS_TRACER"] = "strace"
            for index, outcome in zip(sorted(reasons), each(with_strace, [units[i] for i in sorted(reasons)])):
                outcomes[index] = outcome
            return [outcomes[index] for index in range(len(units))]
        env = dict(os.environ, ICHNOS="1")
        out = subprocess.DEVNULL if quiet else None

        def one(index: int) -> tuple[int, int, float]:
            start = time.time()
            code = subprocess.run(session.wrap(index, units[index].argv), cwd=cwd, env=env, stdout=out,
                                  stderr=out).returncode
            return index, code, time.time() - start

        clock = [time.time()]

        def lap(what: str) -> None:
            if os.environ.get("ICHNOS_TIMINGS"):  # where the time of a run goes, for tuning
                print(f"ichnos: {what} took {time.time() - clock[0]:.1f}s", file=sys.stderr)
            clock[0] = time.time()

        try:
            ran = each(one, sorted(reasons))
            lap("running the units")
            session.stop()
            lap("stopping the tracer")
            footprints = session.footprints({index: str(cwd) for index in reasons}, str(root), snapshot,
                                            strict_stat, jobs)
            lap("reading the trace")
        finally:
            session.close()
        for index, code, seconds in ran:
            traced = footprints.get(index, "nothing was seen of it")
            doubt = isinstance(traced, str)
            outcomes[index] = conclude(units[index], root, store, snapshot, code, seconds,
                                       None if doubt else traced, [traced] if doubt else reasons[index], source)
            report(outcomes[index])
        lap("remembering the results")
    return [outcomes[index] for index in range(len(units))]
