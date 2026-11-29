"""Shares the memory through the project's own git remote, outside its history.

The records live under one ref, `refs/ichnos/memo`, that no branch or tag points to. Clones and
pull requests never download it unless asked, and it holds a single commit without parents, so it
does not grow with time: each push replaces the previous one.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

REF = "refs/ichnos/memo"


def _git(root: Path, *args: str, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check,
                          env=dict(os.environ, **(env or {})))


def pull(root: Path, store: Path, remote: str = "origin") -> int:
    """Adds the remote's records to the local memory. Returns how many files the ref holds."""
    fetched = _git(root, "fetch", "--quiet", "--no-tags", remote, f"+{REF}:{REF}", check=False)
    if fetched.returncode != 0:
        return 0  # nothing shared yet, or no access: an empty memory only means running everything
    store.mkdir(parents=True, exist_ok=True)
    names = _git(root, "ls-tree", "-r", "--name-only", REF).stdout.split("\n")
    # Records are named after their content, so adding files can never overwrite a different one.
    _git(root, "--work-tree", str(store), "checkout", REF, "--", ".",
         env={"GIT_INDEX_FILE": os.path.join(tempfile.mkdtemp(prefix="ichnos-"), "index")})
    return sum(1 for n in names if n.endswith(".json"))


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
