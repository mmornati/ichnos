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

LOST = re.compile(r"[Ll]ost \d+ event")  # bpftrace saying that the trace has holes
OLD_STRLEN = 200  # the most bpftrace can carry before 0.21, where it has to be asked for
AT_FDCWD = -100
AT_EMPTY_PATH = 0x1000
F_DUPFD, F_SETFD, F_DUPFD_CLOEXEC = 0, 2, 1030
CLOEXEC = getattr(os, "O_CLOEXEC", 0o2000000)

# Syscall numbers, and where a syscall's number and arguments are when it returns.
ARCH = {
    "x86_64": {
        "nr": "orig_ax", "args": ["di", "si", "dx", "r10"], "compat": "{r}->cs != 0x33",
        "calls": {"open": 2, "close": 3, "stat": 4, "lstat": 6, "access": 21, "dup": 32, "dup2": 33, "sendfile": 40,
                  "execve": 59, "fcntl": 72, "getdents": 78, "chdir": 80, "fchdir": 81, "readlink": 89,
                  "chroot": 161, "getdents64": 217, "openat": 257, "newfstatat": 262, "readlinkat": 267,
                  "faccessat": 269, "dup3": 292, "execveat": 322, "copy_file_range": 326, "statx": 332,
                  "io_uring_setup": 425, "close_range": 436, "openat2": 437, "faccessat2": 439},
    },
    "aarch64": {
        # The first argument's register holds the result by then: the kernel keeps a copy of it.
        "nr": "syscallno", "args": ["orig_x0", "regs[1]", "regs[2]", "regs[3]"], "compat": "({r}->pstate & 0x10) != 0",
        "calls": {"dup": 23, "dup3": 24, "fcntl": 25, "faccessat": 48, "chdir": 49, "fchdir": 50, "chroot": 51,
                  "openat": 56, "close": 57, "getdents64": 61, "sendfile": 71, "readlinkat": 78, "newfstatat": 79,
                  "execve": 221, "execveat": 281, "copy_file_range": 285, "statx": 291, "io_uring_setup": 425,
                  "close_range": 436, "openat2": 437, "faccessat2": 439},
    },
}
# Calls that only look at a path are told apart: most of them can be left out (see QUIET).
LOOK_FIRST = ("stat", "lstat", "access", "readlink")
PATH_FIRST = ("open", "chdir", "execve", "chroot")
LOOK_SECOND = ("newfstatat", "statx", "faccessat", "faccessat2", "readlinkat")
PATH_SECOND = ("openat", "openat2", "execveat")
NO_PATH = ("fchdir", "getdents", "getdents64", "sendfile", "copy_file_range", "close", "close_range", "dup",
           "dup2", "dup3", "fcntl", "io_uring_setup")
AT_NAMES = set(PATH_SECOND) | set(LOOK_SECOND)
# Half of what a Python program does is look for modules under these, which says nothing about
# the repository. Looks under them are not reported, unless the repository is there itself. The
# one case where they would matter, a file of the repository copied there, is checked afterwards.
QUIET = ("/usr/", "/lib/", "/lib64/", "/bin/", "/sbin/", "/etc/", "/opt/", "/proc/", "/sys/", "/dev/", "/snap/", "/nix/")
assert all(len(prefix) <= 8 for prefix in QUIET)  # they are compared as one 64-bit number


def quiet(root: str | None) -> tuple[str, ...]:
    if root is None:
        return ()
    return tuple(prefix for prefix in QUIET if not (os.path.normpath(root) + "/").startswith(prefix))

# What cannot be followed: a unit that does one of these is not remembered.
BLIND = {"io_uring_setup": "io_uring, whose file accesses are not syscalls",
         "chroot": "chroot, after which paths mean something else",
         "compat": "a 32-bit program, whose syscalls are numbered differently"}


def arch() -> dict | None:
    import platform

    return ARCH.get(platform.machine())


def version() -> tuple[int, int]:
    try:
        text = subprocess.run(["bpftrace", "--version"], capture_output=True, text=True, timeout=10).stdout
        found = re.search(r"v(\d+)\.(\d+)", text)
        return (int(found.group(1)), int(found.group(2))) if found else (0, 0)
    except (OSError, subprocess.TimeoutExpired):
        return (0, 0)


def program(mark: str, machine: dict | None = None, silent: tuple[str, ...] = ()) -> str:
    """The bpftrace script.

    Everything is read when a syscall returns, from the raw tracepoint that covers all of them:

    - the per-syscall tracepoints fire on one processor only with bpftrace 0.25 on Linux 7.0;
    - a path read when the call starts may not be in memory yet (a program that has just been
      started), and the read then gives nothing. Once the kernel has read it, it is there.
    """
    machine = machine or arch()
    regs = "((struct pt_regs *)arg0)"
    nr = f"{regs}->{machine['nr']}"
    arg = [f"{regs}->{name}" for name in machine["args"]]
    calls = machine["calls"]
    row = '"%llu\\t%d\\t%d\\t{name}\\t%d\\t%d\\t%d\\t%d\\t%d\\t%s\\t%s\\n", nsecs, pid, tid, {numbers}, comm, {text}'
    plain = "0, 0, 0, 0, 0"
    numbers = f"(int64)arg1, (int32){arg[0]}, (int32){arg[1]}, (int32){arg[2]}, (int32){arg[3]}"

    def asked(what: str, body: str) -> str:
        text = f"{mark}/{what}"
        return ("rawtracepoint:sys_exit /%s == %d && strncmp(str(uptr(%s)), \"%s\", %d) == 0/ { %s }"
                % (nr, calls["chdir"], arg[0], text, len(text), body))

    def among(names: tuple[str, ...]) -> str:
        return " || ".join(f"{nr} == {calls[name]}" for name in names if name in calls)

    def group(wanted: str, pointer: str, unless: tuple[str, ...] = ()) -> str:
        line = "printf(%s);" % row.format(name="%d", numbers=f"{nr}, {numbers}", text=f"str(uptr({pointer}))")
        if unless:
            # The first eight bytes of the path are compared as one number: a second copy of the
            # whole path does not fit in the little memory a probe has before bpftrace 0.21.
            def differs(prefix: str) -> str:
                raw = prefix.encode()
                return "($w & %d) != %d" % ((1 << 8 * len(raw)) - 1, int.from_bytes(raw, "little"))
            line = "$w = *uptr((uint64 *)%s); if (%s) { %s }" % (pointer, " && ".join(map(differs, unless)), line)
        return "rawtracepoint:sys_exit /@p[tid] && (%s)/ { %s }" % (wanted, line)

    # Calls that change nothing Ichnos keeps track of are not reported: the end of a folder's
    # listing, and the fcntl commands that neither copy a descriptor nor mark it close-on-exec.
    plain_calls = [f"{nr} == {calls[name]}" for name in NO_PATH if name in calls and name not in ("fcntl", "getdents", "getdents64")]
    plain_calls += [f"(({nr} == {calls[name]}) && (int64)arg1 != 0)" for name in ("getdents", "getdents64") if name in calls]
    plain_calls.append("(%s == %d && ((int32)%s == %d || (int32)%s == %d || (int32)%s == %d))"
                       % (nr, calls["fcntl"], arg[1], F_DUPFD, arg[1], F_SETFD, arg[1], F_DUPFD_CLOEXEC))

    # Before bpftrace 0.21 probes are attached in the reverse order of the script. The same probe
    # is therefore written first and last: once both answer, all the others do.
    ready = asked("ready", 'printf("READY-%s %%s\\n", str(uptr(' + arg[0] + ')));')
    out = [
        ready % "A",
        # A unit asks to be watched, and the session is told to end, through paths no one else uses.
        asked("exit", "exit();"),
        asked("unit/", "@p[tid] = 1; printf(" + row.format(name="mark", numbers=plain, text=f"str(uptr({arg[0]}))") + ");"),
        "rawtracepoint:sched_process_fork /@p[tid]/ { @p[((struct task_struct *)arg1)->pid] = 1; printf("
        + row.format(name="fork", numbers="((struct task_struct *)arg1)->pid, 0, 0, 0, 0", text='""') + "); }",
        "rawtracepoint:sched_process_exit /@p[tid]/ { delete(@p[tid]); }",
        # A program that started has replaced the memory its name was in: the kernel's own record
        # of it is used. One that could not be started is named by the call that failed.
        "rawtracepoint:sched_process_exec /@p[tid]/ { printf("
        + row.format(name="exec", numbers=plain, text="str(((struct linux_binprm *)arg2)->filename)") + "); }",
        group(among(PATH_FIRST), arg[0]),
        *([group(among(LOOK_FIRST), arg[0], silent)] if among(LOOK_FIRST) else []),
        group(among(PATH_SECOND), arg[1]),
        group(among(LOOK_SECOND), arg[1], silent),
        "rawtracepoint:sys_exit /@p[tid] && (%s)/ { printf(%s); }"
        % (" || ".join(plain_calls), row.format(name="%d", numbers=f"{nr}, {numbers}", text='""')),
        "rawtracepoint:sys_exit /@p[tid] && %s/ { printf(%s); }"
        % (machine["compat"].format(r=regs), row.format(name="compat", numbers=plain, text='""')),
        ready % "B",
        "END { clear(@p); }",
    ]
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
    return arch() is not None and bool(shutil.which("bpftrace")) and _root() is not None


def works() -> tuple[bool, str]:
    """Starts a session for a moment. Returns whether it worked, and why not."""
    if arch() is None:
        return False, "this processor architecture is not known to Ichnos"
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

    def __init__(self, timeout: float = 20.0, root: str | None = None):
        self.mark = "/.ichnos-" + os.urandom(8).hex()
        self.dir = tempfile.mkdtemp(prefix="ichnos-ebpf-")
        self.trace = os.path.join(self.dir, "trace")
        script = os.path.join(self.dir, "program.bt")
        self.silent = quiet(root)
        Path(script).write_text(program(self.mark, silent=self.silent))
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
                code = self.process.poll()
                self.process.kill()
                said = [line for line in self._stderr().splitlines() if "ERROR" in line or "rror:" in line]
                said = said or ["it ended with code %s" % code if code is not None else
                                "no answer in %ds (attached: %s, echoes: %s)" % (timeout, attached, sorted(self._seen))]
                self.close()
                raise RuntimeError("bpftrace did not start: " + " ".join(said)[-500:])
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
        return footprints(self.trace, self.mark, units, root, snapshot, strict_stat, jobs, self.dir, self.strlen,
                          self.silent)


def _fields(line: str) -> tuple | None:
    """One line of the trace as (time, process, thread, name, result, a, b, program name, text)."""
    parts = line.rstrip("\n").split("\t", 10)
    if len(parts) != 11:
        return None
    try:
        ts, pid, tid, ret = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[4])
        a0, a1, a2, a3 = int(parts[5]), int(parts[6]), int(parts[7]), int(parts[8])
    except ValueError:
        return None
    name, a, b = parts[3], 0, 0
    if name.isdigit():
        name = _names().get(int(name), "")
        if name == "open":
            a = a1
        elif name in ("openat", "statx"):
            a, b = a0, a2
        elif name == "newfstatat":
            a, b = a0, a3
        elif name in AT_NAMES or name in ("fchdir", "getdents", "getdents64", "close", "dup"):
            a = a0
        elif name in ("sendfile", "close_range", "dup2", "dup3"):
            a, b = a0, a1
            name = "dup2" if name == "dup3" else name
        elif name == "copy_file_range":
            a, b = a0, a2
        elif name == "fcntl":
            a, b = a0, a1 * 2 + (a2 & 1)  # the command, and the close-on-exec bit it may set
    return (ts, pid, tid, name, ret, a, b, parts[9], parts[10])


_by_number: dict[int, str] = {}


def _names() -> dict[int, str]:
    if not _by_number:
        _by_number.update({number: name for name, number in (arch() or {"calls": {}})["calls"].items()})
    return _by_number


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
            cut = line.split(b"\t", 11)
            if len(cut) == 11 and cut[0].isdigit() and cut[1].isdigit() and cut[2].isdigit():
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
    # Looks under some folders were not reported. That is only right if no copy went there.
    for copy in (*builder.file_alias, *builder.dir_alias):
        if copy.startswith(_work["silent"]) and _work["silent"]:
            return unit, f"a file of the repository was copied under {copy}, where looks are not traced"
    return unit, builder.build(_work["snapshot"], lexists(_work["root"])).to_json()


def footprints(trace: str, mark: str, units: dict[int, str], root: str, snapshot, strict_stat: bool = False,
               jobs: int = 0, scratch: str | None = None, strlen: int = OLD_STRLEN, silent: tuple[str, ...] = ()):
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
                 snapshot=snapshot, strict_stat=strict_stat, strlen=strlen, silent=silent)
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
    for _ts, pid, tid, name, ret, a, b, comm, text in events:
        table = fds.setdefault(pid, {})
        here = cwds.setdefault(pid, cwd)

        def fd(number: int) -> str:
            return f"{number}<{table[number]}>" if number in table else str(number)

        if name == "mark":
            continue
        if name in BLIND:
            yield BLIND[name]
            continue
        if name == "execve" and ret == 0:
            continue  # told by the kernel's own record, "exec", which comes just before
        if name == "exec":
            if not text or len(text.encode("utf-8", "surrogateescape")) >= strlen - 1:
                yield "a program whose path could not be read whole"
                continue
            # The new program keeps the descriptors that were not marked close-on-exec.
            for number in [n for n in table if n in closing.get(pid, ())]:
                del table[number]
            closing.pop(pid, None)
            yield Call(tid, comm, "execve", [_quote(posixpath.normpath(posixpath.join(here, text)))], "0")
            continue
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
        if name == "chdir" and ret != 0:
            continue  # it went nowhere, and neither tracer keeps a failed chdir: its path is not needed
        if len(text) * 4 >= strlen - 1 and len(text.encode("utf-8", "surrogateescape")) >= strlen - 1:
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
