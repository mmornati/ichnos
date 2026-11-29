"""Turns the syscalls of one run into a footprint: what the run's result depends on.

A footprint holds four kinds of entry, each checked against a snapshot:

* files     path -> content hash   the file was read
* exists    path -> "file"/"dir"   the path was only looked at (stat, access)
* listings  dir -> hash of names   the directory was listed
* absent    path                   the path was looked for and not found

Copies are followed. When a run copies a repository file elsewhere and reads the copy, the
dependency is on the original, and the copy itself is not a read.
"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field

from .snapshot import Snapshot, parents
from .strace import Call, fd_path, string

IGNORED = re.compile(r"(^|/)(\.git|\.ichnos|\.hg|\.svn)(/|$)")
PYCACHE = re.compile(r"^(.*/)?__pycache__/([^/]+?)\.[^/.]+(\.opt-\d)?\.pyc$")
# Tools whose whole job is to copy: an input they open while creating a file of the same name
# is that file's source, even when the copy itself is invisible (a reflink).
COPIERS = {"cp", "install", "mv"}
OPEN_CALLS = {"open", "openat", "openat2"}
STAT_CALLS = {"stat", "lstat", "newfstatat", "fstatat64", "statx", "access", "faccessat", "faccessat2",
              "readlink", "readlinkat"}
AT_CALLS = {"openat", "openat2", "newfstatat", "fstatat64", "statx", "faccessat", "faccessat2", "readlinkat",
            "execveat"}
FORKS = {"clone", "clone3", "fork", "vfork"}


@dataclass
class Footprint:
    files: dict[str, str] = field(default_factory=dict)
    exists: dict[str, str] = field(default_factory=dict)
    listings: dict[str, str] = field(default_factory=dict)
    absent: list[str] = field(default_factory=list)
    # Reads git could not see (ignored or generated files): not checked, reported for awareness.
    unseen: int = 0
    # Set for a result that depends on every file of the repository, known without tracing.
    tree: str = ""

    def to_json(self) -> dict:
        data = {"files": self.files, "exists": self.exists, "listings": self.listings, "absent": sorted(self.absent)}
        if self.tree:
            data["tree"] = self.tree
        return data

    @classmethod
    def from_json(cls, data: dict) -> "Footprint":
        return cls(dict(data.get("files", {})), dict(data.get("exists", {})), dict(data.get("listings", {})),
                   list(data.get("absent", [])), tree=str(data.get("tree", "")))

    def changes(self, snapshot: Snapshot, limit: int = 0) -> list[str]:
        """What differs between this footprint and a snapshot. Empty means the result still holds."""
        out: list[str] = []

        def add(text: str) -> bool:
            out.append(text)
            return bool(limit) and len(out) >= limit

        if self.tree and snapshot.tree() != self.tree and add("the files of the repository are not the same"):
            return out
        for path, sha in self.files.items():
            now = snapshot.files.get(path)
            if now != sha and add(f"{path} {'changed' if now else 'was removed'}"):
                return out
        for path, kind in self.exists.items():
            if snapshot.kind(path) != kind and add(f"{path} is no longer a {kind}"):
                return out
        for path, digest in self.listings.items():
            now = snapshot.listing(path)
            if now != digest and add(f"{path or '.'}/ {'has different entries' if now else 'was removed'}"):
                return out
        for path in self.absent:
            if snapshot.kind(path) is not None and add(f"{path} now exists"):
                return out
        return out

    def size(self) -> int:
        return len(self.files) + len(self.exists) + len(self.listings) + len(self.absent) + bool(self.tree)


@dataclass
class _Access:
    kind: str  # read | stat | list | absent
    path: str  # relative to the repository root
    pid: int
    transit: bool = False
    copy: bool = False  # reached through a copy, not at its place in the repository


class Builder:
    """Consumes the syscalls of a run in order, then produces its footprint."""

    def __init__(self, root: str, cwd: str | None = None, strict_stat: bool = False):
        self.root = posixpath.normpath(root)
        self.strict_stat = strict_stat
        self.accesses: list[_Access] = []
        self.cwd: dict[int, list[str]] = {}
        self.initial_cwd = cwd or self.root
        self.forking: list[int] = []
        # Copies: an outside path that holds the content, or the entries, of a repository path.
        self.file_alias: dict[str, str] = {}
        self.dir_alias: dict[str, set[str]] = {}
        self.copied_from: dict[str, set[int]] = {}  # repository dir -> pids that copied out of it
        self.last_read: dict[tuple[int, str], int] = {}  # (pid, absolute path) -> access index
        self.open_reads: dict[int, list[tuple[str, int]]] = {}  # pid -> regular files it opened to read
        # Programs look at the same paths over and over. What a path stands for, and the looks
        # already recorded, are remembered until a new copy changes what paths stand for.
        self._stands_for: dict[str, list[str]] = {}
        self._looked: set[tuple[str, str]] = set()

    # -- paths -------------------------------------------------------------
    def _cwd(self, pid: int) -> list[str]:
        cell = self.cwd.get(pid)
        if cell is None:
            # A new process: it inherits from the one that is in the middle of a fork.
            parent = self.forking[-1] if self.forking else None
            cell = [self.cwd[parent][0] if parent in self.cwd else self.initial_cwd]
            self.cwd[pid] = cell
        return cell

    def _absolute(self, call: Call) -> str | None:
        """The absolute path a path-taking syscall refers to."""
        args = call.args
        if call.name in AT_CALLS:
            if len(args) < 2:
                return None
            path = string(args[1])
            base = fd_path(args[0])
            if args[0].startswith("AT_FDCWD") and base:
                self._cwd(call.pid)[0] = base  # strace tells us the working directory for free
            if path is None:
                return None
            if path == "":
                return None  # refers to the descriptor itself, already seen when it was opened
            if not path.startswith("/"):
                base = base or self._cwd(call.pid)[0]
                path = posixpath.join(base, path)
        else:
            if not args:
                return None
            path = string(args[0])
            if path is None:
                return None
            if not path.startswith("/"):
                path = posixpath.join(self._cwd(call.pid)[0], path)
        return posixpath.normpath(path)

    def _relative(self, path: str) -> list[str]:
        """Repository paths an absolute path stands for: itself, or the originals of a copy."""
        known = self._stands_for.get(path)
        if known is None:
            known = self._stands_for[path] = self._resolve(path)
        return known

    def _resolve(self, path: str) -> list[str]:
        if path == self.root:
            return [""]
        if path.startswith(self.root + "/"):
            return [path[len(self.root) + 1:]]
        if path in self.file_alias:
            return [self.file_alias[path]]
        if not self.dir_alias:
            return []
        rest: list[str] = []
        current = path
        while True:
            sources = self.dir_alias.get(current)
            if sources:
                tail = "/".join(reversed(rest))
                return [posixpath.join(s, tail) if s and tail else (s or tail) for s in sorted(sources)]
            parent = posixpath.dirname(current)
            if parent == current:
                return []
            rest.append(posixpath.basename(current))
            current = parent

    # -- copies ------------------------------------------------------------
    def _copied(self, pid: int, src: str, dst: str, index: int | None = None) -> None:
        sources = self._relative(src)
        if not sources or dst.startswith(self.root + "/"):
            return
        origin = sources[0]
        self.file_alias[dst] = origin
        self._stands_for.clear()
        self._looked.clear()
        if index is None:
            index = self.last_read.get((pid, src))
        if index is not None:
            self.accesses[index].transit = True
        # The copy's folder now mirrors the original's folder, and so on upwards while names match.
        src_dir, dst_dir = posixpath.dirname(origin), posixpath.dirname(dst)
        if posixpath.basename(origin) != posixpath.basename(dst):
            return
        while True:
            self.dir_alias.setdefault(dst_dir, set()).add(src_dir)
            self.copied_from.setdefault(src_dir, set()).add(pid)
            if not src_dir or posixpath.basename(src_dir) != posixpath.basename(dst_dir):
                break
            src_dir, dst_dir = posixpath.dirname(src_dir), posixpath.dirname(dst_dir)

    # -- syscalls ----------------------------------------------------------
    def _record(self, kind: str, path: str, pid: int) -> int | None:
        index = None
        direct = path == self.root or path.startswith(self.root + "/")
        for rel in self._relative(path):
            self.accesses.append(_Access(kind, rel, pid, copy=not direct))
            index = len(self.accesses) - 1
        return index

    def feed(self, call: Call) -> None:
        name, pid = call.name, call.pid
        if name in FORKS:
            if call.result.split()[0].isdigit():
                child = int(call.result.split()[0])
                flags = " ".join(call.args)
                parent = self._cwd(pid)
                if child not in self.cwd:
                    # Threads share the working directory, processes get a copy of it.
                    self.cwd[child] = parent if "CLONE_FS" in flags else [parent[0]]
            if pid in self.forking:
                self.forking.remove(pid)
            return
        if name == "chdir":
            path = self._absolute(call)
            if call.ok and path:
                self._cwd(pid)[0] = path
            return
        if name == "fchdir":
            path = fd_path(call.args[0]) if call.args else None
            if call.ok and path:
                self._cwd(pid)[0] = path
            return
        if name in ("getdents", "getdents64"):
            path = fd_path(call.args[0]) if call.args else None
            if call.ok and path:
                self._record("list", posixpath.normpath(path), pid)
            return
        if name == "sendfile":
            if call.ok and len(call.args) >= 2:
                dst, src = fd_path(call.args[0]), fd_path(call.args[1])
                if src and dst:
                    self._copied(pid, src, dst)
            return
        if name == "copy_file_range":
            if call.ok and len(call.args) >= 3:
                src, dst = fd_path(call.args[0]), fd_path(call.args[2])
                if src and dst:
                    self._copied(pid, src, dst)
            return
        path = self._absolute(call)
        if path is None:
            return
        if name in ("execve", "execveat"):
            if call.ok:
                self._record("read", path, pid)
            return
        if name in OPEN_CALLS:
            flags = " ".join(call.args[1:] if name == "open" else call.args[2:])
            # O_RDWR reads as well as writes: it stays a read, and the run is then found impure
            # if it really changed the file.
            writing = "O_WRONLY" in flags
            if call.ok:
                if writing:
                    if "O_CREAT" in flags and call.comm in COPIERS:
                        base = posixpath.basename(path)
                        for src, index in reversed(self.open_reads.get(pid, [])):
                            if posixpath.basename(src) == base:
                                self._copied(pid, src, path, index)
                                break
                    return
                if "O_PATH" in flags:
                    self._record("stat", path, pid)
                    return
                index = self._record("read", path, pid)
                if index is not None:
                    self.last_read[(pid, path)] = index
                    if "O_DIRECTORY" not in flags:
                        self.open_reads.setdefault(pid, []).append((path, index))
            elif call.missing and not writing:
                self._record("absent", path, pid)
            return
        if name in STAT_CALLS:
            kind = "stat" if call.ok else "absent" if call.missing else None
            # Who looked does not matter for a look, so one record per path is enough.
            if kind and (kind, path) not in self._looked:
                self._looked.add((kind, path))
                self._record(kind, path, pid)

    def mark_forking(self, call_name: str, pid: int) -> None:
        if call_name in FORKS and pid not in self.forking:
            self.forking.append(pid)

    # -- result ------------------------------------------------------------
    def build(self, snapshot: Snapshot, still_missing=None) -> Footprint:
        """Checks every access against the snapshot taken before the run."""
        fp = Footprint()
        absent: set[str] = set()
        for a in self.accesses:
            if a.transit:
                continue
            if a.kind == "list" and not a.copy and a.pid in self.copied_from.get(a.path, ()):
                continue  # listed in order to copy it: the copy's own listing is what counts
            path = a.path
            pyc = PYCACHE.match(path)
            kind = a.kind
            if pyc:
                # Bytecode stands for its source: reading one is depending on the other. Merely
                # looking at it (a copy tool checking its date) is only looking at the source.
                path = f"{pyc.group(1) or ''}{pyc.group(2)}.py"
            if IGNORED.search(path) or "__pycache__" in path.split("/"):
                continue
            path, crossed = snapshot.resolve(path)
            for link in crossed:
                fp.files[link] = snapshot.files[link]
            present = snapshot.kind(path)
            if kind == "absent":
                if present is None:
                    absent.add(path)
                continue
            if present is None:
                fp.unseen += 1
                continue
            if present == "dir":
                if kind == "list":
                    fp.listings[path] = snapshot.listing(path)
                else:
                    fp.exists[path] = "dir"
            elif kind == "read" or self.strict_stat:
                fp.files[path] = snapshot.files[path]
            else:
                fp.exists[path] = "file"
        for path in fp.files:
            fp.exists.pop(path, None)
        # A path the run created itself was absent by its own doing: not an input.
        fp.absent = sorted(p for p in absent if still_missing is None or still_missing(p))
        return fp


def from_trace(lines, root: str, snapshot: Snapshot, cwd: str | None = None, strict_stat: bool = False,
               still_missing=None) -> Footprint:
    from .strace import _LINE, calls

    builder = Builder(root, cwd, strict_stat)

    def watched():
        # Notes which process is mid-fork, so a child seen before its parent returns is placed.
        for line in lines:
            if line.rstrip().endswith("<unfinished ...>"):
                m = _LINE.match(line)
                if m:
                    builder.mark_forking(m.group(3).split("(", 1)[0], int(m.group(1)))
            yield line

    for call in calls(watched()):
        builder.feed(call)
    return builder.build(snapshot, still_missing)


def declared(patterns: list[str], snapshot: Snapshot) -> dict[str, str]:
    """Files matching the inputs a user declared by hand, for what tracing cannot see."""
    import fnmatch

    out = {}
    for pattern in patterns:
        prefix = pattern.rstrip("/") + "/"
        for path, sha in snapshot.files.items():
            if path == pattern or path.startswith(prefix) or fnmatch.fnmatch(path, pattern):
                out[path] = sha
    return out


def lexists(root: str):
    return lambda rel: not os.path.lexists(os.path.join(root, rel))
