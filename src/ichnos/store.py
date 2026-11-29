"""The memory: one small JSON record per run worth remembering, kept in a directory.

A record is never trusted on its own. It is used only if every entry of its footprint still
matches the files at hand, so a stale or foreign record can cause a re-run but not a wrong skip.

Records have a status. "pass" allows a skip. The others only ever prevent one:
"fail" is a failed run, "probation" a pass that came right after a failure, and "flaky" marks a
unit that gave two different results on the same files.

A record also says on which branch it was made. Only probation looks at it: a pull request that
breaks a test must not make that test pass twice everywhere else before it is skipped again.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import time
from dataclasses import dataclass, field
from pathlib import Path

from .footprint import Footprint
from .snapshot import Snapshot

KEEP = 20  # records kept per unit: enough for a few live branches
FLAKY_DAYS = 14  # how long a unit caught giving two results on the same files is never skipped


@dataclass
class Unit:
    """One thing that can be skipped: a command, and what else its result depends on."""

    id: str
    argv: list[str]
    keys: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    portable: bool = False

    def key(self) -> str:
        where = [] if self.portable else [platform.system(), platform.machine()]
        blob = json.dumps([self.id, self.argv, sorted(self.keys), sorted(self.inputs), where])
        return hashlib.sha256(blob.encode()).hexdigest()


def _signature(key: str, unit_key: str, body: dict, status: str = "pass") -> str:
    message = unit_key + json.dumps(body, sort_keys=True) + ("" if status == "pass" else status)
    return hmac.new(key.encode(), message.encode(), hashlib.sha256).hexdigest()


def _status(record: dict) -> str:
    return str(record.get("status", "pass"))


class Store:
    """With a signing key (ICHNOS_SIGNING_KEY), only records signed with it are believed.

    Set the key as a CI secret in the jobs allowed to publish results. A job that cannot read the
    secret, such as a pull request from a fork, can then neither forge a pass nor reuse one.
    """

    def __init__(self, path: Path, signing_key: str | None = None, ref: str | None = None):
        self.path = Path(path)
        env = os.environ
        # GITHUB_HEAD_REF is the branch of a pull request, GITHUB_REF_NAME the branch pushed to.
        self.ref = ref if ref is not None else (env.get("ICHNOS_REF") or env.get("GITHUB_HEAD_REF")
                                                or env.get("GITHUB_REF_NAME") or "")
        self.signing_key = signing_key if signing_key is not None else os.environ.get("ICHNOS_SIGNING_KEY") or None

    def _trusted(self, unit: Unit, record: dict) -> bool:
        if not self.signing_key:
            return True
        expected = _signature(self.signing_key, unit.key(), record.get("footprint", {}), _status(record))
        return hmac.compare_digest(expected, str(record.get("signature", "")))

    def _dir(self, unit: Unit) -> Path:
        key = unit.key()
        return self.path / key[:2] / key

    def records(self, unit: Unit) -> list[dict]:
        folder = self._dir(unit)
        out = []
        if folder.is_dir():
            for file in folder.glob("*.json"):
                try:
                    out.append(json.loads(file.read_text()))
                except (OSError, ValueError):
                    continue  # unreadable record: as if it were not there
        return sorted(out, key=lambda r: r.get("created", 0), reverse=True)

    def trusted(self, unit: Unit) -> list[dict]:
        return [r for r in self.records(unit) if self._trusted(unit, r)]

    def flaky(self, unit: Unit) -> bool:
        limit = time.time() - FLAKY_DAYS * 86400
        return any(_status(r) == "flaky" and r.get("created", 0) > limit for r in self.trusted(unit))

    def holds(self, unit: Unit, snapshot: Snapshot, status: str) -> bool:
        """Whether a run with this status happened on the files as they are now."""
        for record in self.trusted(unit):
            if _status(record) != status:
                continue
            try:
                if not Footprint.from_json(record["footprint"]).changes(snapshot, limit=1):
                    return True
            except (KeyError, TypeError, AttributeError):
                continue
        return False

    def last_status(self, unit: Unit) -> str | None:
        """The status of the newest run on record made on this branch, markers aside."""
        for record in self.trusted(unit):
            if _status(record) != "flaky" and str(record.get("ref", "")) == self.ref:
                return _status(record)
        return None

    def find(self, unit: Unit, snapshot: Snapshot) -> tuple[dict | None, list[str]]:
        """A passing record whose footprint still holds, or the reasons the newest one does not."""
        why: list[str] = []
        if self.flaky(unit):
            return None, ["flaky: it gave two different results on the same files"]
        for record in self.records(unit):
            if _status(record) != "pass" or not self._trusted(unit, record):
                continue
            try:
                changes = Footprint.from_json(record["footprint"]).changes(snapshot, limit=5)
            except (KeyError, TypeError, AttributeError):
                continue
            if not changes:
                return record, []
            why = why or changes
        return None, why

    def put(self, unit: Unit, footprint: Footprint, seconds: float, source: str = "",
            status: str = "pass") -> Path:
        body = footprint.to_json()
        named = json.dumps(body, sort_keys=True) + ("" if status == "pass" else status)
        if status == "flaky":
            named += str(time.time())
        digest = hashlib.sha256(named.encode()).hexdigest()[:24]
        folder = self._dir(unit)
        folder.mkdir(parents=True, exist_ok=True)
        marker = self.path / ".gitignore"
        if not marker.exists():
            marker.write_text("*\n")  # keeps the memory out of `git status` and of commits
        record = {"unit": unit.id, "created": time.time(), "seconds": round(seconds, 3), "source": source,
                  "footprint": body}
        if status != "pass":
            record["status"] = status
        if self.ref:
            record["ref"] = self.ref
        if self.signing_key:
            record["signature"] = _signature(self.signing_key, unit.key(), body, status)
        target = folder / f"{digest}.json"
        tmp = folder / f".{digest}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(record, sort_keys=True))
        os.replace(tmp, target)
        files = sorted(folder.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in files[KEEP:]:
            old.unlink(missing_ok=True)
        return target
