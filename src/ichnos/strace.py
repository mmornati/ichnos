"""Runs a command under strace and turns its output into file-access events."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Iterator

# The `?` prefix lets strace skip a name the architecture does not have (no `open` on arm64).
SYSCALLS = (
    "open", "openat", "openat2", "stat", "lstat", "newfstatat", "fstatat64", "statx",
    "access", "faccessat", "faccessat2", "readlink", "readlinkat", "execve", "execveat",
    "getdents", "getdents64", "chdir", "fchdir", "sendfile", "copy_file_range",
    "clone", "clone3", "fork", "vfork",
)

_capabilities: dict[str, bool] | None = None


def capabilities() -> dict[str, bool]:
    """What the local strace can do. `available` is False when tracing cannot work here."""
    global _capabilities
    if _capabilities is None:
        caps = {"available": False, "seccomp": False, "comm": False}
        # ICHNOS_NO_TRACE=1 runs everything plainly: a baseline for timings, or an off switch.
        if shutil.which("strace") and os.environ.get("ICHNOS_NO_TRACE") != "1":
            def works(*flags: str) -> bool:
                cmd = ["strace", "-f", "-qq", *flags, "-e", "trace=?chdir", "-o", "/dev/null", "--", "true"]
                try:
                    return subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    return False
            caps["available"] = works()
            caps["seccomp"] = caps["available"] and works("--seccomp-bpf")
            caps["comm"] = caps["available"] and works("-Y")
        _capabilities = caps
    return _capabilities


def command(output: str, argv: list[str]) -> list[str]:
    caps = capabilities()
    flags = ["-f", "-qq", "-y", "-s", "4096"]
    if caps["seccomp"]:
        flags.append("--seccomp-bpf")  # only the listed syscalls stop the process: far less overhead
    if caps["comm"]:
        flags.append("-Y")  # prints each process's command name, which names the copy tools
    return ["strace", *flags, "-e", "trace=" + ",".join("?" + s for s in SYSCALLS), "-o", output, "--", *argv]


@dataclass
class Call:
    pid: int
    comm: str
    name: str
    args: list[str]
    result: str

    @property
    def ok(self) -> bool:
        return not self.result.startswith("-1") and not self.result.startswith("?")

    @property
    def missing(self) -> bool:
        return self.result.startswith("-1 ENOENT") or self.result.startswith("-1 ENOTDIR")


_LINE = re.compile(r"^(\d+)(?:<([^>]*)>)?\s+(.*)$")
_RESULT = re.compile(r"\)\s+= ")
_RESUMED = re.compile(r"^<\.\.\. (\w+) resumed>(.*)$")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "v": "\v", "f": "\f", '"': '"', "\\": "\\"}


def split_args(text: str) -> list[str]:
    """Splits a syscall's argument list on its top-level commas."""
    args, depth, start, i, n = [], 0, 0, 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "<" and i and (text[i - 1].isdigit() or text[i - 1] == "D"):
            # A decoded file descriptor, `3</some/path>`: the path may hold commas and brackets.
            end = text.find(">", i)
            nxt = text.find(">, ", i)
            i = nxt if nxt != -1 else (text.rfind(">") if end != -1 else i)
        elif c == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        args.append(tail)
    return args


def string(arg: str) -> str | None:
    """Decodes a quoted strace string. None if it is not one, or was cut short by strace."""
    if not arg.startswith('"') or not arg.endswith('"') or len(arg) < 2:
        return None
    body = arg[1:-1]
    if "\\" not in body:
        return body  # nothing to decode: by far the most common case
    out, i = bytearray(), 0
    while i < len(body):
        c = body[i]
        if c != "\\":
            out += c.encode("utf-8", "surrogateescape")
            i += 1
            continue
        nxt = body[i + 1] if i + 1 < len(body) else ""
        if nxt in _ESCAPES:
            out += _ESCAPES[nxt].encode()
            i += 2
        elif nxt.isdigit():
            j = i + 1
            while j < len(body) and j < i + 4 and body[j] in "01234567":
                j += 1
            out.append(int(body[i + 1:j], 8) & 0xFF)
            i = j
        elif nxt == "x":
            out.append(int(body[i + 2:i + 4], 16))
            i += 4
        else:
            out += nxt.encode()
            i += 2
    return out.decode("utf-8", "surrogateescape")


def fd_path(arg: str) -> str | None:
    """The path strace attached to a file descriptor, `3</a/b>`. None for pipes and sockets."""
    start = arg.find("<")
    if start == -1 or not arg.endswith(">"):
        return None
    path = arg[start + 1:-1]
    if path.endswith(" (deleted)"):
        path = path[: -len(" (deleted)")]
    return path if path.startswith("/") else None


def calls(lines) -> Iterator[Call]:
    """Yields the completed syscalls of a trace, joining the ones strace printed in two parts."""
    pending: dict[int, str] = {}
    for line in lines:
        m = _LINE.match(line.rstrip("\n"))
        if not m:
            continue
        pid, comm, body = int(m.group(1)), m.group(2) or "", m.group(3)
        if body.startswith(("---", "+++")):
            continue
        if body.endswith("<unfinished ...>"):
            pending[pid] = body[: -len("<unfinished ...>")]
            continue
        resumed = _RESUMED.match(body)
        if resumed:
            head = pending.pop(pid, None)
            body = (head if head is not None else resumed.group(1) + "(") + resumed.group(2)
        # strace pads short calls with spaces before the result: `chdir("/x")      = 0`.
        end = None
        for end in _RESULT.finditer(body):
            pass
        paren = body.find("(")
        if end is None or paren == -1 or paren > end.start():
            continue
        yield Call(pid, comm, body[:paren], split_args(body[paren + 1:end.start()]), body[end.end():].strip())
