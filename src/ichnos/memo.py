"""Shares the memory through the project's own git remote, outside its history.

The records live under one ref, `refs/ichnos/memo`, that no branch or tag points to. Clones and
pull requests never download it unless asked, and it holds a single commit without parents, so it
does not grow with time: each push replaces the previous one.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

REF = "refs/ichnos/memo"
RECORD = re.compile(r"^[0-9a-f]{2}/[0-9a-f]{64}/[0-9a-f]{24}\.json$")


def _git(root: Path, *args: str, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check,
                          env=dict(os.environ, **(env or {})))


def pull(root: Path, store: Path, remote: str = "origin") -> int:
    """Adds the remote's records to the local memory. Returns how many files the ref holds."""
    fetched = _git(root, "fetch", "--quiet", "--no-tags", remote, f"+{REF}:{REF}", check=False)
    if fetched.returncode != 0:
        return 0  # nothing shared yet, or no access: an empty memory only means running everything
    # The ref is foreign data: only plain files at the exact place a record belongs are taken,
    # and they are written here file by file, so a link or an odd path in it can reach nothing.
    wanted = []
    for line in _git(root, "ls-tree", "-r", REF).stdout.splitlines():
        meta, _, name = line.partition("\t")
        mode, kind, sha = meta.split()
        if mode == "100644" and kind == "blob" and RECORD.match(name):
            wanted.append((name, sha))
    if not wanted:
        return 0
    blobs = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], capture_output=True, check=True,
                           input="".join(f"{sha}\n" for _, sha in wanted).encode()).stdout
    store.mkdir(parents=True, exist_ok=True)
    for name, _sha in wanted:
        header, blobs = blobs.split(b"\n", 1)
        size = int(header.split()[-1])
        body, blobs = blobs[:size], blobs[size + 1:]
        target = store / name
        if target.exists() or any(part.is_symlink() for part in (store, target.parent.parent, target.parent)):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    return len(wanted)


def fresh(root: Path, store: Path, folder: Path) -> int:
    """Copies to a folder the records the shared ref does not hold yet: what this job learned."""
    import shutil

    known = set(_git(root, "ls-tree", "-r", "--name-only", REF, check=False).stdout.splitlines())
    count = 0
    for file in sorted(Path(store).glob("*/*/*.json")):
        name = file.relative_to(store).as_posix()
        if name in known or not RECORD.match(name) or file.is_symlink():
            continue
        target = Path(folder) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
        count += 1
    return count


def take(source: Path, store: Path, signing_key: str | None = None, snapshot=None) -> int:
    """Adds to the memory the records another job left in a folder. Returns how many were new.

    For a job that runs code with read access only: it hands its records over as files, and a job
    that runs nothing else publishes them. Like the shared ref, the folder is foreign data: only
    plain record files at the place a record belongs are taken. With a signing key they are signed
    here, so the job that ran the code needs neither the key nor write access.

    Signing what another job wrote is vouching for it, so with a snapshot of the files at hand a
    record is only taken if it is about those very files, and a pass that depends on no file at
    all is refused: it would be skipped for ever. What is left is what tracing always trusts, that
    the job which ran the command reported what it read.
    """
    import json

    from .footprint import Footprint
    from .store import _signature, _status

    source, taken = Path(source), 0
    if not source.is_dir():
        return 0
    for file in sorted(source.glob("*/*/*.json")):
        name = file.relative_to(source).as_posix()
        if not RECORD.match(name) or file.is_symlink() or not file.is_file() or file.stat().st_size > 50_000_000:
            continue
        try:
            record = json.loads(file.read_text())
            body = record["footprint"]
            if not isinstance(body, dict):
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if snapshot is not None:
            try:
                footprint = Footprint.from_json(body)
                if footprint.changes(snapshot, limit=1) or (_status(record) == "pass" and not footprint.size()):
                    continue
            except (TypeError, AttributeError, ValueError):
                continue
        target = store / name
        if target.exists() or any(part.is_symlink() for part in (store, target.parent.parent, target.parent)):
            continue
        if signing_key:
            record["signature"] = _signature(signing_key, file.parent.name, body, _status(record))
        target.parent.mkdir(parents=True, exist_ok=True)
        marker = store / ".gitignore"
        if not marker.exists():
            marker.write_text("*\n")
        target.write_text(json.dumps(record, sort_keys=True))
        taken += 1
    return taken


def push(root: Path, store: Path, remote: str = "origin") -> int:
    """Publishes the local memory, merged with what the remote already has."""
    pull(root, store, remote)
    if not store.is_dir():
        return 0
    with tempfile.TemporaryDirectory(prefix="ichnos-") as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        # --force: the memory folder ignores itself, to stay out of the project's own commits.
        _git(root, "--work-tree", str(store), "add", "--all", "--force", ".", env=env)
        tree = _git(root, "write-tree", env=env).stdout.strip()
    identity = {"GIT_AUTHOR_NAME": "ichnos", "GIT_AUTHOR_EMAIL": "ichnos@localhost",
                "GIT_COMMITTER_NAME": "ichnos", "GIT_COMMITTER_EMAIL": "ichnos@localhost"}
    commit = _git(root, "commit-tree", tree, "-m", "ichnos memory", env=identity).stdout.strip()
    _git(root, "update-ref", REF, commit)
    _git(root, "push", "--quiet", "--force", remote, f"{REF}:{REF}")
    return sum(1 for _ in store.rglob("*.json"))
