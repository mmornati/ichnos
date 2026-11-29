"""Replays a repository's history against the remembered footprints, to say what Ichnos would
have skipped. It approximates: the footprints of today are applied to the commits of the past.
"""

from __future__ import annotations

import hashlib
import statistics
import subprocess
from pathlib import Path

from .footprint import Footprint
from .snapshot import Snapshot


def state(footprint: Footprint, snapshot: Snapshot) -> str:
    """A hash of everything the footprint looks at, as a given snapshot has it."""
    h = hashlib.sha1()
    for path in sorted(footprint.files):
        h.update(f"f {path} {snapshot.files.get(path)}\n".encode("utf-8", "surrogateescape"))
    for path in sorted(footprint.exists):
        h.update(f"e {path} {snapshot.kind(path)}\n".encode("utf-8", "surrogateescape"))
    for path in sorted(footprint.listings):
        h.update(f"l {path} {snapshot.listing(path)}\n".encode("utf-8", "surrogateescape"))
    for path in sorted(footprint.absent):
        h.update(f"a {path} {snapshot.kind(path)}\n".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def newest_records(store: Path) -> list[dict]:
    """The newest record of every unit in a memory folder."""
    import json

    best: dict[str, dict] = {}
    for file in Path(store).glob("*/*/*.json"):
        try:
            record = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        if record.get("status", "pass") != "pass":
            continue
        key = file.parent.name
        if key not in best or record.get("created", 0) > best[key].get("created", 0):
            best[key] = record
    return list(best.values())


def _revs(root: Path, *args: str) -> list[str]:
    return subprocess.run(["git", "-C", str(root), "rev-list", *args], capture_output=True, text=True,
                          check=True).stdout.split()


class _Replay:
    """Walks commits with a memory that grows as it goes, and counts what each one would run."""

    def __init__(self, root: Path, records: list[dict], jobs: dict[str, str] | None, overhead: float):
        self.root = root
        self.units = [(r["unit"], Footprint.from_json(r["footprint"]), float(r.get("seconds", 0))) for r in records]
        self.total = sum(s for _, _, s in self.units) or 1.0
        self.jobs = {name: (jobs or {}).get(name, name) for name, _, _ in self.units} if jobs is not None else None
        self.overhead = overhead
        self.seen: list[set[str]] = [set() for _ in self.units]
        self.shares: list[float] = []
        self.job_runs: dict[str, int] = {}
        self._snapshots: dict[str, Snapshot] = {}

    def states(self, sha: str) -> list[str]:
        snapshot = self._snapshots.get(sha)
        if snapshot is None:
            snapshot = self._snapshots[sha] = Snapshot.commit(self.root, sha)
        return [state(footprint, snapshot) for _, footprint, _ in self.units]

    def visit(self, sha: str, memory: list[set[str]] | None = None, count: bool = True) -> None:
        memory = self.seen if memory is None else memory
        ran, jobs = 0.0, set()
        for j, digest in enumerate(self.states(sha)):
            if digest not in memory[j]:
                memory[j].add(digest)
                ran += self.units[j][2]
                if self.jobs is not None:
                    jobs.add(self.jobs[self.units[j][0]])
        if count:
            self.shares.append(ran / self.total)
            for job in jobs:
                self.job_runs[job] = self.job_runs.get(job, 0) + 1

    def result(self, what: str) -> dict:
        if not self.shares:
            return {what: 0}
        ordered = sorted(self.shares)
        mean = statistics.mean(self.shares)
        out = {
            what: len(self.shares),
            "units": len(self.units),
            "seconds_per_full_run": round(self.total),
            "mean_share_run": round(mean, 3),
            "median_share_run": round(statistics.median(self.shares), 3),
            "p90_share_run": round(ordered[int(len(ordered) * 0.9) - 1], 3),
            what + "_running_nothing": sum(s == 0 for s in self.shares),
            what + "_running_90_percent_or_more": sum(s >= 0.9 for s in self.shares),
            # What runs is traced, so it costs more than it did: the saving that is left.
            "overhead": self.overhead,
            "net_share_saved": round(1 - mean * self.overhead, 3),
        }
        if self.jobs is not None:
            out["jobs"] = {job: {"started": self.job_runs.get(job, 0), "skipped": len(self.shares) - self.job_runs.get(job, 0),
                                 "seconds": round(sum(s for name, _, s in self.units if self.jobs[name] == job))}
                           for job in sorted(set(self.jobs.values()))}
        return out


def replay(root: Path, records: list[dict], commits: int, rev: str = "HEAD", jobs: dict[str, str] | None = None,
           overhead: float = 1.0) -> dict:
    """Each commit of the main line, in order, against a memory filled by the ones before."""
    walk = _Replay(root, records, jobs, overhead)
    for i, sha in enumerate(reversed(_revs(root, "--first-parent", f"-{commits + 1}", rev))):
        walk.visit(sha, count=i > 0)  # the first commit only fills the memory
    return walk.result("commits")


def replay_pulls(root: Path, records: list[dict], pulls: list[dict], jobs: dict[str, str] | None = None,
                 overhead: float = 1.0) -> dict:
    """Each commit of each pull request, as one push, against what its base branch remembered.

    A pull is {"number", "headRefOid", "baseRefOid"}, as `gh pr list --json` gives them. The memory
    of a pull request starts with its base, where everything is taken as remembered, and is not
    shared with the other pull requests. The commit itself is looked at, not its merge with the base.
    """
    walk = _Replay(root, records, jobs, overhead)
    done, missing = 0, 0
    for pull in pulls:
        head, base = pull.get("headRefOid", ""), pull.get("baseRefOid", "")
        fork = subprocess.run(["git", "-C", str(root), "merge-base", head, base], capture_output=True, text=True)
        if fork.returncode or not fork.stdout.strip():
            missing += 1  # its commits are not here: `git fetch origin 'refs/pull/*/head:refs/pulls/*'`
            continue
        memory: list[set[str]] = [set() for _ in walk.units]
        walk.visit(fork.stdout.strip(), memory, count=False)
        for sha in reversed(_revs(root, "--first-parent", f"{fork.stdout.strip()}..{head}")):
            walk.visit(sha, memory)
        done += 1
    out = walk.result("pushes")
    out.update(pull_requests=done, pull_requests_not_fetched=missing)
    return out
