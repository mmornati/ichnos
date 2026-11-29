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


def replay(root: Path, records: list[dict], commits: int, rev: str = "HEAD") -> dict:
    out = subprocess.run(["git", "-C", str(root), "rev-list", "--first-parent", f"-{commits + 1}", rev],
                         capture_output=True, text=True, check=True).stdout.split()
    revs = list(reversed(out))
    units = [(r["unit"], Footprint.from_json(r["footprint"]), float(r.get("seconds", 0))) for r in records]
    total = sum(s for _, _, s in units) or 1.0
    seen: list[set[str]] = [set() for _ in units]
    shares, none, everything = [], 0, 0
    for i, sha in enumerate(revs):
        snapshot = Snapshot.commit(root, sha)
        ran = 0.0
        for j, (_, footprint, seconds) in enumerate(units):
            digest = state(footprint, snapshot)
            if digest not in seen[j]:
                seen[j].add(digest)
                ran += seconds
        if i == 0:
            continue  # the first commit only fills the memory
        share = ran / total
        shares.append(share)
        none += share == 0
        everything += share >= 0.9
    if not shares:
        return {"commits": 0}
    ordered = sorted(shares)
    return {
        "commits": len(shares),
        "units": len(units),
        "seconds_per_full_run": round(total),
        "mean_share_run": round(statistics.mean(shares), 3),
        "median_share_run": round(statistics.median(shares), 3),
        "p90_share_run": round(ordered[int(len(ordered) * 0.9) - 1], 3),
        "commits_running_nothing": int(none),
        "commits_running_90_percent_or_more": int(everything),
    }
