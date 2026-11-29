"""Traces with eBPF (bpftrace) instead of strace: the kernel reports the calls, nothing is stopped.

One session watches every unit of a run. A unit asks to be watched by trying to `chdir` into a
path only Ichnos knows, since process ids differ between a container and the kernel. The events
are then sorted out per unit and turned into the same calls the strace reader produces, so the
rules that build a footprint are shared.

Needs root (directly or through `sudo -n`) and bpftrace. Anything doubtful (lost events, a path
cut short, an unknown descriptor) makes the unit untraced: it ran, it is not remembered.
"""

from __future__ import annotations

import errno
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Iterable, Iterator

from .strace import Call

EVENTS = "/sys/kernel/tracing/events/syscalls"
LOST = re.compile(r"[Ll]ost \d+ event")  # bpftrace saying that the trace has holes
OLD_STRLEN = 200  # the most bpftrace can carry before 0.21, where it has to be asked for
AT_FDCWD = -100

# tracepoint: (name the footprint rules know, path argument, first number, second number)
CALLS = {
    "open": ("open", "filename", "flags", None),
    "openat": ("openat", "filename", "dfd", "flags"),
    "openat2": ("openat2", "filename", "dfd", None),
    "stat": ("stat", "filename", None, None),
    "lstat": ("lstat", "filename", None, None),
    "newstat": ("stat", "filename", None, None),
    "newlstat": ("lstat", "filename", None, None),
    "newfstatat": ("newfstatat", "filename", "dfd", "flag"),
    "statx": ("statx", "filename", "dfd", "flags"),
    "access": ("access", "filename", None, None),
    "faccessat": ("faccessat", "filename", "dfd", None),
    "faccessat2": ("faccessat2", "filename", "dfd", None),
    "readlink": ("readlink", "path", None, None),
    "readlinkat": ("readlinkat", "pathname", "dfd", None),
    "execveat": ("execveat", "filename", "fd", None),
    "chdir": ("chdir", "filename", None, None),
    "fchdir": ("fchdir", None, "fd", None),
    "getdents": ("getdents", None, "fd", None),
    "getdents64": ("getdents64", None, "fd", None),
    "sendfile64": ("sendfile", None, "out_fd", "in_fd"),
    "copy_file_range": ("copy_file_range", None, "fd_in", "fd_out"),
    "close": ("close", None, "fd", None),
    "close_range": ("close_range", None, "fd", "max_fd"),
    "dup": ("dup", None, "fildes", None),
    "dup2": ("dup2", None, "oldfd", "newfd"),
    "dup3": ("dup2", None, "oldfd", "newfd"),
    "fcntl": ("fcntl", None, "fd", "cmd"),
}
AT_NAMES = {"openat", "openat2", "newfstatat", "statx", "faccessat", "faccessat2", "readlinkat", "execveat"}
F_DUPFD, F_SETFD, F_DUPFD_CLOEXEC = 0, 2, 1030
AT_EMPTY_PATH = 0x1000
CLOEXEC = getattr(os, "O_CLOEXEC", 0o2000000)


def version() -> tuple[int, int]:
    try:
        text = subprocess.run(["bpftrace", "--version"], capture_output=True, text=True, timeout=10).stdout
        found = re.search(r"v(\d+)\.(\d+)", text)
        return (int(found.group(1)), int(found.group(2))) if found else (0, 0)
    except (OSError, subprocess.TimeoutExpired):
        return (0, 0)


def tracepoints(events: str = EVENTS) -> set[str]:
    """The syscall tracepoints of this kernel. Their folder is often readable by root only."""
    try:
        return set(os.listdir(events))
    except OSError:
        pass
    how = _root()
    if how is None:
        return set()
    try:
        listed = subprocess.run([*how, "ls", events], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return set(listed.stdout.split()) if listed.returncode == 0 else set()


def program(mark: str, events: str = EVENTS) -> str:
    """The bpftrace script, for the syscalls this kernel has."""
    known = tracepoints(events)
    row = '"%llu\\t%d\\t%d\\t{name}\\t%d\\t%d\\t%d\\t%s\\t%s\\n", nsecs, pid, tid, {ret}, {a}, {b}, comm, {s}'
    # A path is read when the call returns, not when it starts: the page that holds it may not be
    # in memory yet when the call starts (a program that has just been started), and the read then
    # gives nothing. Once the kernel has read the path itself, it is there.
    def asked(what: str, body: str) -> str:
        text = f"{mark}/{what}"
        return ("tracepoint:syscalls:sys_exit_chdir /@c[tid] != 0 && strncmp(str(@c[tid]), \"%s\", %d) == 0/ { %s }"
                % (text, len(text), body))

    # Before bpftrace 0.21 probes are attached in the reverse order of the script. The same probe
    # is therefore written first and last: once both answer, all the others do.
    ready = asked("ready", 'printf("READY-%s %%s\\n", str(@c[tid]));')
    out = [
        # Neither answers before this one is attached, so it may come before the first of the two.
        "tracepoint:syscalls:sys_enter_chdir { @c[tid] = args->filename; }",
        ready % "A",
        # A unit asks to be watched, and the session is told to end, through paths no one else uses.
        asked("exit", "exit();"),
        asked("unit/", "@p[tid] = 1; printf(" + row.format(name="mark", ret="0", a="0", b="0", s="str(@c[tid])") + ");"),
        "tracepoint:sched:sched_process_fork /@p[args->parent_pid]/ { @p[args->child_pid] = 1;",
        '  printf("%llu\\t%d\\t%d\\tfork\\t%d\\t0\\t0\\t-\\t\\n", nsecs, pid, tid, args->child_pid); }',
        "tracepoint:sched:sched_process_exit { delete(@c[tid]); }",
        "tracepoint:sched:sched_process_exit /@p[tid]/ { delete(@p[tid]); delete(@s[tid]); delete(@e[tid]); "
        "delete(@n[tid]); delete(@a[tid]); delete(@b[tid]); }",
        # A program that could not be started is named by the call that failed. One that started
        # has replaced the memory its name was in: the kernel's own record of it is used instead.
        "tracepoint:syscalls:sys_enter_execve /@p[tid]/ { @e[tid] = args->filename; }",
        "tracepoint:sched:sched_process_exec /@p[tid]/ { printf("
        + row.format(name="exec", ret="0", a="0", b="0", s="str(args->filename)") + "); delete(@e[tid]); }",
        "tracepoint:syscalls:sys_exit_execve /@p[tid] && args->ret == 0/ { printf("
        + row.format(name="execve", ret="args->ret", a="0", b="0", s='""') + "); }",
        "tracepoint:syscalls:sys_exit_execve /@e[tid] != 0 && args->ret != 0/ { printf("
        + row.format(name="execve", ret="args->ret", a="0", b="0", s="str(@e[tid])") + "); delete(@e[tid]); }",
    ]
    for trace, (name, path, a, b) in CALLS.items():
        if f"sys_enter_{trace}" not in known:
            continue
        na, nb = (f"args->{a}" if a else "0"), (f"args->{b}" if b else "0")
        if trace == "fcntl":
            nb = "args->cmd * 2 + (args->arg & 1)"  # the command, and the close-on-exec bit it may set
        if path:
            out.append(f"tracepoint:syscalls:sys_enter_{trace} /@p[tid]/ "
                       f"{{ @s[tid] = args->{path}; @a[tid] = {na}; @b[tid] = {nb}; }}")
            out.append(f"tracepoint:syscalls:sys_exit_{trace} /@s[tid]/ {{ printf("
                       + row.format(name=name, ret="args->ret", a="@a[tid]", b="@b[tid]", s="str(@s[tid])")
                       + "); delete(@s[tid]); delete(@a[tid]); delete(@b[tid]); }")
        else:
            out.append(f"tracepoint:syscalls:sys_enter_{trace} /@p[tid]/ "
                       f"{{ @n[tid] = 1; @a[tid] = {na}; @b[tid] = {nb}; }}")
            out.append(f"tracepoint:syscalls:sys_exit_{trace} /@n[tid]/ {{ printf("
                       + row.format(name=name, ret="args->ret", a="@a[tid]", b="@b[tid]", s='""')
                       + "); delete(@n[tid]); delete(@a[tid]); delete(@b[tid]); }")
    out.append(ready % "B")
    out.append("END { clear(@p); clear(@c); clear(@s); clear(@e); clear(@n); clear(@a); clear(@b); }")
    return "\n".join(out) + "\n"


def _root() -> list[str] | None:
    """How to run a command as root, or None if that is not possible without a password."""
    if os.geteuid() == 0:
        return []
    if shutil.which("sudo"):
        try:
            if subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=10).returncode == 0:
                return ["sudo", "-n"]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def available() -> bool:
    """Whether a session can be attempted here. Only starting one tells for sure: see `works`."""
    return bool(shutil.which("bpftrace")) and _root() is not None


def works() -> tuple[bool, str]:
    """Starts a session for a moment. Returns whether it worked, and why not."""
    if not shutil.which("bpftrace"):
        return False, "bpftrace is not installed"
    if _root() is None:
        return False, "not root, and sudo asks for a password"
    try:
        session = Session()
        session.stop()
        session.close()
        return session.sound, "" if session.sound else "events were lost"
    except (OSError, RuntimeError) as error:
        return False, " ".join(str(error).split())[-300:]


class Session:
    """A running bpftrace, and the file it writes."""

    def __init__(self, timeout: float = 60.0):
        self.mark = "/.ichnos-" + os.urandom(8).hex()
        self.dir = tempfile.mkdtemp(prefix="ichnos-ebpf-")
        self.trace = os.path.join(self.dir, "trace")
        script = os.path.join(self.dir, "program.bt")
        Path(script).write_text(program(self.mark))
        env = ["BPFTRACE_PERF_RB_PAGES=8192", "BPFTRACE_MAX_MAP_KEYS=65536"]
        if version() < (0, 21):
            env.append("BPFTRACE_MAX_STRLEN=%d" % OLD_STRLEN)  # the default was 64; later versions refuse 200
        self.err = open(os.path.join(self.dir, "stderr"), "w+")
        self.process = subprocess.Popen([*(_root() or []), "env", *env, "bpftrace", "-o", self.trace, script],
                                        stdout=subprocess.DEVNULL, stderr=self.err, stdin=subprocess.DEVNULL)
        self.sound = True
        self.strlen = 0
        self._offset = 0
        self._seen: set[str] = set()
        deadline = time.time() + timeout
        modern = version() >= (0, 21)
        while True:
            # bpftrace 0.21 and later say "Attached N probes" once every probe is in place. Before
            # that, probes are attached in the reverse order of the script, so the first and the
            # last one answering means all of them do.
            self._ping("start")
            attached = "Attached " in self._stderr() if modern else {"A:start", "B:start"} <= self._seen
            if attached and {"A:start", "B:start"} & self._seen:
                break
            if self.process.poll() is not None or time.time() > deadline:
                self.process.kill()
                errors = [line for line in self._stderr().splitlines() if "ERROR" in line or "rror:" in line]
                raise RuntimeError("bpftrace did not start: " + " ".join(errors or ["no answer in time"])[-500:])
            time.sleep(0.005)

    def _ping(self, token: str) -> None:
        """Asks the session to echo `token`, and reads what it has written since the last time.

        The path is long on purpose. It fills bpftrace's output buffer, which is only written when
        full, and what comes back shows how long a path bpftrace carries whole.
        """
        path = f"{self.mark}/ready/{token}/" + "." * 3000
        for _ in range(8):
            try:
                os.chdir(path)
            except OSError:
                pass
        try:
            with open(self.trace, "rb") as f:
                f.seek(self._offset)
                fresh = f.read()
        except OSError:
            return
        cut = fresh.rfind(b"\n") + 1  # an unfinished line waits for the next round
        self._offset += cut
        head = len(self.mark) + len("/ready/")
        for line in fresh[:cut].splitlines():
            if line.startswith(b"READY-"):
                echoed = line[len(b"READY-A "):]
                self.strlen = max(self.strlen, len(echoed) + 1)  # a path this long was cut short
                self._seen.add(line[6:7].decode() + ":" + echoed[head:].split(b"/", 1)[0].decode("ascii", "replace"))

    def _stderr(self) -> str:
        self.err.seek(0)
        return self.err.read()

    def wrap(self, index: int, argv: list[str]) -> list[str]:
        """The command, preceded by the request to be watched as unit `index`."""
        return ["/bin/sh", "-c", f'cd {self.mark}/unit/{index} 2>/dev/null; exec "$@"', "ichnos", *argv]

    def stop(self, timeout: float = 60.0) -> None:
        """Ends the session once everything the units did has been written to the trace."""
        if self.process.poll() is not None:
            self.sound = False  # it ended before being asked to: what it saw is not the whole story
        deadline = time.time() + timeout
        # Events wait in the kernel's buffers until bpftrace reads them, and ending it drops what is
        # left. An echo that comes back was read after everything that happened before it was asked
        # for; a second one covers buffers that were read in the same batch as the first.
        for token in ("drain1", "drain2"):
            while self.sound and not {"A:" + token, "B:" + token} & self._seen:
                self._ping(token)
                if self.process.poll() is not None or time.time() > deadline:
                    self.sound = False
                time.sleep(0.002)
        while self.process.poll() is None and time.time() < deadline:
            try:
                os.chdir(self.mark + "/exit")
            except OSError:
                pass
            try:
                self.process.wait(0.05)
            except subprocess.TimeoutExpired:
                pass
        if self.process.poll() is None:
            self.process.kill()
            self.sound = False
        if LOST.search(self._stderr()):
            self.sound = False

    def close(self) -> None:
        self.err.close()
        if not os.environ.get("ICHNOS_KEEP_TRACE"):
            shutil.rmtree(self.dir, ignore_errors=True)

    def footprints(self, units: dict[int, str], root: str, snapshot, strict_stat: bool = False,
                   jobs: int = 0) -> dict[int, "Footprint"]:
        """For each unit (index -> working directory): its footprint, or why it cannot be trusted."""
        if not self.sound:
            return {unit: "the tracer lost events or stopped early" for unit in units}
        return footprints(self.trace, self.mark, units, root, snapshot, strict_stat, jobs, self.dir, self.strlen)


def _fields(line: str) -> tuple | None:
    parts = line.rstrip("\n").split("\t", 8)
    if len(parts) != 9:
        return None
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]), parts[3], int(parts[4]), int(parts[5]),
                int(parts[6]), parts[7], parts[8])
    except ValueError:
        return None


def owners(trace: str, mark: str) -> dict[int, int] | None:
    """Which unit each thread belongs to. None if a thread id was used twice: nothing can be told then.

    bpftrace writes one buffer per processor, so lines are not in order: a child may speak before
    the fork that made it is seen. Hence a first pass over the forks alone, sorted by time.
    """
    links = []
    with open(trace, errors="surrogateescape") as lines:
        for line in lines:
            if "\tfork\t" in line or "\tmark\t" in line:
                event = _fields(line)
                if event and event[3] in ("fork", "mark"):
                    links.append(event)
    links.sort()
    owner: dict[int, int] = {}
    for _ts, _pid, tid, name, ret, _a, _b, _comm, text in links:
        if name == "mark":
            try:
                unit = int(text[len(mark) + 6:])
            except ValueError:
                continue
            if owner.get(tid, unit) != unit:
                return None
            owner[tid] = unit
        elif tid in owner:
            if owner.get(ret, owner[tid]) != owner[tid]:
                return None
            owner[ret] = owner[tid]
    return owner


_work: dict = {}  # shared with the worker processes, which are forked


def _route(part: tuple[int, int, int]) -> int:
    """Copies the lines of one stretch of the trace into one file per unit.

    Returns how many lines were not events. One is enough to distrust the whole trace: a path
    with a line break in it was written as two lines, the first a believable event about another
    path, and bpftrace reports lost events on a line of its own.
    """
    number, start, end = part
    owner, folder = _work["owner"], _work["folder"]
    buckets: dict[int, list[bytes]] = {}
    odd = 0
    with open(_work["trace"], "rb") as f:
        if start:
            f.seek(start - 1)
            f.readline()  # the line that straddles the boundary belongs to the previous stretch
        while f.tell() < end:
            line = f.readline()
            if not line:
                break
            cut = line.split(b"\t")
            if len(cut) == 9 and cut[0].isdigit() and cut[1].isdigit() and cut[2].isdigit():
                unit = owner.get(int(cut[2]))
                if unit is not None:
                    buckets.setdefault(unit, []).append(line)
            elif not line.startswith((b"READY-", b"Attaching ")) and line.strip():
                odd += 1
    for unit, lines in buckets.items():
        with open(os.path.join(folder, f"{unit}.{number}"), "wb") as out:
            out.writelines(lines)
    return odd


def _build(unit: int):
    from .footprint import Builder, lexists

    events = []
    for number in range(_work["parts"]):
        try:
            with open(os.path.join(_work["folder"], f"{unit}.{number}"), errors="surrogateescape") as lines:
                for line in lines:
                    event = _fields(line)
                    if event is None:
                        return unit, "a line of the trace could not be read"
                    events.append(event)
        except FileNotFoundError:
            continue
    if not events:
        return unit, "nothing was seen of it"
    events.sort()
    builder = Builder(_work["root"], _work["units"][unit], _work["strict_stat"])
    for call in calls(events, _work["units"][unit], _work["strlen"]):
        if isinstance(call, str):
            return unit, call
        builder.feed(call)
    return unit, builder.build(_work["snapshot"], lexists(_work["root"])).to_json()


def footprints(trace: str, mark: str, units: dict[int, str], root: str, snapshot, strict_stat: bool = False,
               jobs: int = 0, scratch: str | None = None, strlen: int = OLD_STRLEN):
    """Reads a session's trace on every processor: first sorted out per unit, then one unit at a time."""
    import multiprocessing

    from .footprint import Footprint

    owner = owners(trace, mark)
    if owner is None:
        return {unit: "a thread id was used twice during the run" for unit in units}
    jobs = jobs or os.cpu_count() or 1
    folder = tempfile.mkdtemp(prefix="units-", dir=scratch)
    size = os.path.getsize(trace)
    step = max(size // jobs + 1, 1 << 20)
    parts = [(n, start, min(start + step, size)) for n, start in enumerate(range(0, size, step))]
    _work.update(trace=trace, owner=owner, folder=folder, parts=len(parts), root=root, units=units,
                 snapshot=snapshot, strict_stat=strict_stat, strlen=strlen)
    try:
        with multiprocessing.get_context("fork").Pool(jobs) as pool:
            if sum(pool.map(_route, parts)):
                return {unit: "the trace holds lines that are not events" for unit in units}
            built = pool.map(_build, sorted(units), chunksize=4)
    finally:
        _work.clear()
        shutil.rmtree(folder, ignore_errors=True)
    return {unit: data if isinstance(data, str) else Footprint.from_json(data) for unit, data in built}


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _flags(value: int) -> str:
    names = ["O_WRONLY"] if value & 3 == os.O_WRONLY else ["O_RDWR"] if value & 3 == os.O_RDWR else ["O_RDONLY"]
    for name in ("O_CREAT", "O_DIRECTORY", "O_PATH"):
        if value & getattr(os, name, 0):
            names.append(name)
    return "|".join(names)


def _result(ret: int) -> str:
    return str(ret) if ret >= 0 else f"-1 {errno.errorcode.get(-ret, 'E' + str(-ret))}"


def calls(events: list[tuple], cwd: str, strlen: int = OLD_STRLEN) -> Iterator[Call | None]:
    """Turns the events of one unit into calls written the way strace writes them.

    Yields a sentence instead of a call for something that cannot be told for sure: the unit must
    then not be remembered.
    """
    fds: dict[int, dict[int, str]] = {}  # process -> descriptor -> path
    cwds: dict[int, str] = {}
    closing: dict[int, set[int]] = {}  # process -> descriptors that an execve closes
    trying: dict[int, str] = {}  # thread -> the program it is about to become
    for _ts, pid, tid, name, ret, a, b, comm, text in events:
        table = fds.setdefault(pid, {})
        here = cwds.setdefault(pid, cwd)

        def fd(number: int) -> str:
            return f"{number}<{table[number]}>" if number in table else str(number)

        if name == "mark":
            continue
        if name == "exec":
            trying[tid] = text
            continue
        if name == "execve" and ret == 0:
            text = trying.pop(tid, "")
        if name == "fork":
            if ret not in fds:  # a thread shares its process's table, a new process gets a copy
                fds[ret] = dict(table)
                cwds[ret] = here
                closing[ret] = set(closing.get(pid, ()))
            yield Call(tid, comm, "clone", [], str(ret))
            continue
        if name == "close":
            table.pop(a, None)
            closing.get(pid, set()).discard(a)
            continue
        if name == "close_range":
            for number in [n for n in table if a <= n <= (b if b >= 0 else 1 << 31)]:
                del table[number]
            continue
        if name in ("dup", "dup2", "fcntl"):
            mine = closing.setdefault(pid, set())
            command, bit = (b >> 1, b & 1) if name == "fcntl" else (F_DUPFD, 0)
            if name == "fcntl" and command == F_SETFD:
                if ret == 0:
                    (mine.add if bit else mine.discard)(a)
                continue
            new = ret if name != "dup2" else b
            if ret >= 0 and command in (F_DUPFD, F_DUPFD_CLOEXEC):
                if a in table:
                    table[new] = table[a]
                else:
                    table.pop(new, None)
                # dup3 can set the flag too, which this tracer does not read: assuming it does not
                # keeps a descriptor too long, which is the harmless side.
                (mine.add if command == F_DUPFD_CLOEXEC else mine.discard)(new)
            continue
        if name in ("getdents", "getdents64", "fchdir"):
            if ret >= 0 and a not in table:
                yield f"{name} on a descriptor whose path is not known"
                continue
            if name == "fchdir" and ret == 0:
                cwds[pid] = table[a]
            yield Call(tid, comm, name, [fd(a)], _result(ret))
            continue
        if name == "sendfile":
            yield Call(tid, comm, name, [fd(a), fd(b)], _result(ret))
            continue
        if name == "copy_file_range":
            yield Call(tid, comm, name, [fd(a), "NULL", fd(b)], _result(ret))
            continue
        # The rest take a path.
        if len(text.encode("utf-8", "surrogateescape")) >= strlen - 1:
            yield f"a path longer than {strlen - 2} bytes was cut short"
            continue
        if text == "":
            if name in ("newfstatat", "statx") and b & AT_EMPTY_PATH:
                continue  # about an open descriptor, already seen when it was opened
            if ret == -errno.EFAULT or (ret == -errno.ENOENT and name != "execve"):
                continue  # the program really passed no path, and the kernel said so
            yield f"{name} on a path that could not be read"
            continue
        at = name in AT_NAMES
        if text.startswith("/"):
            path = text
        elif at and a != AT_FDCWD:
            if a not in table:
                yield f"{name} relative to a descriptor whose path is not known"
                continue
            path = posixpath.join(table[a], text)
        else:
            path = posixpath.join(here, text)
        path = posixpath.normpath(path)
        if name == "chdir":
            if ret == 0:
                cwds[pid] = path
            continue
        if name == "execve":
            if ret == 0:
                # The new program keeps the descriptors that were not marked close-on-exec.
                for number in [n for n in table if n in closing.get(pid, ())]:
                    del table[number]
                closing.pop(pid, None)
            yield Call(tid, comm, name, [_quote(path)], _result(ret))
            continue
        result = _result(ret)
        if name in ("open", "openat", "openat2"):
            flags = _flags(a if name == "open" else b) if name != "openat2" else "O_RDONLY"
            if name == "openat2":
                yield "openat2, whose flags this tracer does not read"
                continue
            if ret >= 0:
                table[ret] = path
                mine = closing.setdefault(pid, set())
                (mine.add if (a if name == "open" else b) & CLOEXEC else mine.discard)(ret)
                result = f"{ret}<{path}>"
            args = [_quote(path), flags] if name == "open" else [f"AT_FDCWD<{here}>", _quote(path), flags]
            yield Call(tid, comm, name, args, result)
            continue
        yield Call(tid, comm, name, [f"AT_FDCWD<{here}>", _quote(path)] if at else [_quote(path)], result)
