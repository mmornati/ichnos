"""The state of a repository's files at one moment: what a footprint is checked against.

A snapshot only knows the files git can see (tracked, or untracked and not ignored). Ignored
files are build outputs and local settings: they are not inputs, and a fresh CI checkout has none.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

GITLINK = "160000"
SYMLINK = "120000"


def _git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True, check=True).stdout


def git_root(path: Path) -> Path:
    return Path(os.fsdecode(_git(path, "rev-parse", "--show-toplevel")).strip())


def parents(path: str):
    """The parent directories of a relative path, nearest first, ending with "" (the root)."""
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path
    yield ""


class Snapshot:
    """Maps each visible path to a content hash, and each directory to its entries."""

    def __init__(self, files: dict[str, str], links: dict[str, str] | None = None, gitlinks: set[str] | None = None):
        self.files = files
        self.links = links or {}
        self.gitlinks = gitlinks or set()
        self.dirs: dict[str, set[str]] = {"": set()}
        self.signatures: dict[str, tuple[int, int]] = {}
        self._tree: str | None = None
        for path in files:
            child = path
            for parent in parents(path):
                names = self.dirs.setdefault(parent, set())
                name = child.rsplit("/", 1)[-1]
                if name in names:
                    break
                names.add(name)
                child = parent

    # -- constructors ------------------------------------------------------
    @classmethod
    def worktree(cls, root: Path) -> "Snapshot":
        """The working tree as it is now, uncommitted changes included."""
        files, links, gitlinks = {}, {}, set()
        for entry in _git(root, "ls-files", "-s", "-z").split(b"\0"):
            if not entry:
                continue
            meta, path = entry.split(b"\t", 1)
            mode, sha, _stage = meta.decode().split()
            path = os.fsdecode(path)
            files[path] = sha
            if mode == GITLINK:
                gitlinks.add(path)
        # Anything git reports as changed or untracked is hashed from the disk.
        dirty = []
        status = _git(root, "status", "--porcelain=v1", "-z", "-uall", "--no-renames").split(b"\0")
        for entry in status:
            # The memory itself is never an input, wherever git stands on it.
            if len(entry) > 3 and not entry[3:].startswith(b".ichnos/"):
                dirty.append(os.fsdecode(entry[3:]))
        present = []
        for path in dirty:
            if path in gitlinks:
                continue
            full = root / path
            if full.is_symlink():
                files[path] = hashlib.sha1(b"link " + os.fsencode(os.readlink(full))).hexdigest()
            elif full.is_file():
                present.append(path)
            else:
                files.pop(path, None)
        if present:
            stdin = b"\n".join(os.fsencode(p) for p in present) + b"\n"
            hashes = _git(root, "hash-object", "--stdin-paths", stdin=stdin).decode().split()
            files.update(zip(present, hashes))
        snapshot = cls(files, links, gitlinks)
        for path in files:
            full = root / path
            try:
                st = os.lstat(full)
            except OSError:
                continue
            snapshot.signatures[path] = (st.st_size, st.st_mtime_ns)
            if os.path.islink(full):
                snapshot.links[path] = os.readlink(full)
        return snapshot

    @classmethod
    def commit(cls, root: Path, rev: str) -> "Snapshot":
        """The files of one commit, read from git without checking it out."""
        files, gitlinks, symlinks = {}, set(), []
        for entry in _git(root, "ls-tree", "-r", "-z", rev).split(b"\0"):
            if not entry:
                continue
            meta, path = entry.split(b"\t", 1)
            mode, _kind, sha = meta.decode().split()
            path = os.fsdecode(path)
            files[path] = sha
            if mode == GITLINK:
                gitlinks.add(path)
            elif mode == SYMLINK:
                symlinks.append((path, sha))
        links = {}
        if symlinks:
            stdin = "".join(f"{sha}\n" for _, sha in symlinks).encode()
            out = _git(root, "cat-file", "--batch", stdin=stdin)
            for path, _sha in symlinks:
                header, out = out.split(b"\n", 1)
                size = int(header.split()[-1])
                links[path] = os.fsdecode(out[:size])
                out = out[size + 1:]
        return cls(files, links, gitlinks)

    # -- queries -----------------------------------------------------------
    def tree(self) -> str:
        """One hash for every visible file and its content."""
        if self._tree is None:
            digest = hashlib.sha1()
            for path in sorted(self.files):
                digest.update(os.fsencode(path) + b"\0" + self.files[path].encode() + b"\n")
            self._tree = digest.hexdigest()
        return self._tree

    def kind(self, path: str) -> str | None:
        if path in self.files:
            return "file"
        if path in self.dirs:
            return "dir"
        return None

    def listing(self, path: str) -> str | None:
        """A hash of the names in a directory, or None if it does not exist."""
        names = self.dirs.get(path)
        if names is None:
            return None
        return hashlib.sha1("\n".join(sorted(names)).encode("utf-8", "surrogateescape")).hexdigest()

    def resolve(self, path: str) -> tuple[str, list[str]]:
        """Follows symlinks and submodules inside the repository.

        Returns the resolved path and the links crossed on the way: each is itself a dependency.
        """
        crossed: list[str] = []
        for _ in range(16):
            parts = path.split("/") if path else []
            for i in range(1, len(parts) + 1):
                prefix = "/".join(parts[:i])
                if prefix in self.gitlinks:
                    return prefix, crossed
                target = self.links.get(prefix)
                if target is not None and i < len(parts):
                    crossed.append(prefix)
                    base = os.path.dirname(prefix)
                    joined = os.path.normpath(os.path.join(base, target, *parts[i:]))
                    if target.startswith("/") or joined.startswith(".."):
                        return prefix, crossed
                    path = "" if joined == "." else joined
                    break
            else:
                return path, crossed
        return path, crossed
