"""Watches a whole CI job, steps and containers included, to remember what it read.

`ichnos run` wraps one command. A job made of several steps, of other people's actions or of a
docker build cannot be wrapped, so here nothing is: between `start` and `stop` the kernel is asked
which files were opened, looked at or walked through, by any process of the machine, and the
answer is kept for the files of the repository.

Files are told by their inode number, not by their path: a container that mounts the repository
somewhere else, a program that enters a folder and uses relative names, a copy made by the
kernel all touch the same inodes. The price is a coarser footprint than a traced command has:

* a folder that was walked through, to reach or to look for anything in it, is depended on for
  its list of entries. A file looked for and absent is covered that way: creating it changes the
  list. So does creating any other file there, which costs a needless run, never a wrong skip;
* what other processes did meanwhile counts too.

Start watching right after the checkout. A file made earlier in the job from a file of the
repository (compiled, bundled, copied) would be read in its place, and the original would only
be looked at. Python sources are the one case handled here: looking at one counts as reading it.

Needs bpftrace as root, a kernel with type information (BTF), and Linux. Anything doubtful makes
the job run and not be remembered.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import ebpf
from .footprint import Footprint
from .snapshot import Snapshot

WATCHED = ["watched"]  # part of the unit's key: never mixed with a traced or whole-tree result
KEYS = int(os.environ.get("ICHNOS_WATCH_KEYS") or 1_000_000)  # inodes a table can hold: a full one lost some
PROBLEM = re.compile(r"ERROR:|[Ll]ost \d+|[Mm]ap full|max_map_keys|E2BIG")
STANDS_IN = (".py", ".pyi")  # sources that a cached, compiled form can stand in for
ENTRY = re.compile(r"^@([opsl])\[(\d+)\]: ")
# What the kernel asks its security hooks, whoever the caller is: open (and execute), walking
# through or checking access, reading attributes, reading a link. Following one cannot be asked
# about on every kernel, so a link counts as followed once its folder was walked through.
HOOKS = [("o", "security_file_open", "file", "struct file", "{}->f_inode->i_ino", "({}->f_flags & 3) != 1"),
         ("p", "security_inode_permission", "inode", "struct inode", "{}->i_ino", ""),
         ("s", "security_inode_getattr", "path", "struct path", "{}->dentry->d_inode->i_ino", ""),
         ("l", "security_inode_readlink", "dentry", "struct dentry", "{}->d_inode->i_ino", "")]


def program(style: str) -> str:
    """The bpftrace script: four tables of inode numbers, written out when it is told to stop."""
    # bpftrace only writes its output once a buffer is full: READY is said often enough to fill it.
    lines = ["BEGIN { %s }" % " ".join('printf("READY%s\\n");' % ("." * 150) for _ in range(120))]
    for table, hook, name, kind, inode, unless in HOOKS:
        arg = f"args->{name}" if style == "fentry" else f"(({kind} *)arg0)"
        body = f"@{table}[{inode.format(arg)}] = 1;"
        if unless:
            body = f"if ({unless.format(arg)}) {{ {body} }}"
        lines.append(f"{style}:{hook} {{ {body} }}")
    return "\n".join(lines) + "\n"


def state_dir(root: Path, name: str) -> Path:
    base = os.environ.get("ICHNOS_WATCH_DIR") or os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    return Path(base) / ("ichnos-watch-" + hashlib.sha1(f"{root}\0{name}".encode()).hexdigest()[:16])


def _inodes(root: Path, snapshot: Snapshot) -> dict[str, int]:
    """The inode of every file and folder git can see. Folders end with a slash, the root is "/"."""
    table = {}
    for path in snapshot.files:
        try:
            table[path] = os.lstat(root / path).st_ino
        except OSError:
            pass
    for path in snapshot.dirs:
        try:
            table[path + "/"] = os.lstat(root / path).st_ino
        except OSError:
            pass
    return table


def _gitdir(root: Path, folder: Path) -> str:
    """Where the check files go: next to the repository and on its filesystem, yet not one of its files."""
    return subprocess.run(["git", "-C", str(root), "rev-parse", "--absolute-git-dir"], capture_output=True,
                          text=True).stdout.strip() or str(folder)


def _mine(folder: Path) -> bool:
    """Whether the folder is ours alone. What it holds decides which process root stops, and
    what is remembered: on a machine with other users, a folder they could write is not believed."""
    try:
        st = os.lstat(folder)
    except OSError:
        return False
    import stat
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o022


def _pattern(script: Path) -> str:
    return "^bpftrace .*" + re.escape(str(script)) + "$"


def _running(script: Path) -> bool:
    return subprocess.run(["pgrep", "-f", _pattern(script)], capture_output=True).returncode == 0


def _signal(sudo: list[str], signal: str, script: Path) -> None:
    subprocess.run([*sudo, "pkill", "-" + signal, "-f", _pattern(script)], capture_output=True)


def start(root: Path, name: str, timeout: float = 30.0) -> tuple[bool, str]:
    """Starts watching. Returns whether it did, and why not."""
    sudo = ebpf._root()
    if sudo is None or not shutil.which("bpftrace"):
        return False, "bpftrace as root is not available here"
    folder = state_dir(root, name)
    stop_quietly(folder)
    shutil.rmtree(folder, ignore_errors=True)
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.mkdir(mode=0o700)  # fails if someone else put one there in the meantime
    except OSError as error:
        return False, f"{folder} cannot be made: {error}"
    # Before the watching starts: reading the repository to describe it must not count as the job's.
    snapshot = Snapshot.worktree(root)
    state = {"root": str(root), "name": name, "tree": snapshot.tree(), "inodes": _inodes(root, snapshot)}
    gitdir, token = _gitdir(root, folder), os.urandom(6).hex()
    canary = Path(gitdir) / ("ichnos-canary-" + token)
    if not os.path.exists("/sys/kernel/tracing/available_filter_functions"):
        # In some containers the list of functions that can be watched is not mounted: bpftrace needs it.
        subprocess.run([*sudo, "mount", "-t", "tracefs", "nodev", "/sys/kernel/tracing"], capture_output=True)
    why, began = "bpftrace did not start", time.time()
    for style in ("fentry", "kprobe"):
        script, out, err = folder / f"{style}.bt", folder / f"{style}.out", folder / f"{style}.err"
        script.write_text(program(style))
        with open(err, "w") as errors:
            process = subprocess.Popen([*sudo, "env", f"BPFTRACE_MAX_MAP_KEYS={KEYS}", "bpftrace", "-o", str(out),
                                        str(script)], stdout=subprocess.DEVNULL, stderr=errors,
                                       stdin=subprocess.DEVNULL, start_new_session=True)
        deadline = time.time() + timeout
        while time.time() < deadline and process.poll() is None:
            if out.exists() and "READY" in out.read_text(errors="replace"):
                break
            time.sleep(0.05)
        if process.poll() is None and out.exists() and "READY" in out.read_text(errors="replace"):
            # Things done on purpose, to check at the end that this kernel and this filesystem
            # report the inode numbers that `stat` gives: without that nothing could be matched.
            canary.write_text("ichnos")
            link = Path(str(canary) + ".link")
            link.symlink_to(canary.name)
            seen = {"o": canary.stat().st_ino, "l": os.lstat(link).st_ino, "p": os.stat(gitdir).st_ino}
            canary.read_text()
            os.readlink(link)
            os.stat(canary)
            state.update(style=style, canary=seen, started=time.time(), token=token)
            (folder / "state.json").write_text(json.dumps(state))
            return True, f"{style}, ready in {time.time() - began:.1f}s"
        why = " ".join(err.read_text(errors="replace").split())[-300:] or why
        _signal(sudo, "KILL", script)
    shutil.rmtree(folder, ignore_errors=True)
    return False, why


def stop_quietly(folder: Path) -> None:
    """Ends a watcher left behind by an earlier start of the same job."""
    sudo = ebpf._root()
    if sudo is not None and _mine(folder):
        for style in ("fentry", "kprobe"):
            _signal(sudo, "KILL", folder / f"{style}.bt")


def stop(root: Path, name: str, timeout: float = 120.0,
         strict_stat: bool = False) -> tuple[Footprint | None, list[str], float, Snapshot]:
    """Stops watching. Returns the footprint, or None and why the job cannot be remembered."""
    folder = state_dir(root, name)
    try:
        if not _mine(folder):
            raise OSError
        state = json.loads((folder / "state.json").read_text())
        style = state["style"]
        if style not in ("fentry", "kprobe"):
            raise ValueError
        seconds = time.time() - float(state["started"])
    except (OSError, ValueError, KeyError, TypeError):
        return None, ["it was not being watched"], 0.0, Snapshot.worktree(root)
    # The paths are made again here, not read back: what a file says never names what root stops.
    script, out, err = folder / f"{style}.bt", folder / f"{style}.out", folder / f"{style}.err"
    sudo = ebpf._root() or []
    # A watcher that ended before now saw only the beginning of the job. It must still be there,
    # and it must have seen one more file, made and read at this very moment.
    alive = _running(script)
    last = Path(_gitdir(root, folder)) / ("ichnos-canary-" + os.urandom(6).hex())
    try:
        last.write_text("ichnos")
        late_inode = last.stat().st_ino
        last.read_text()
    except OSError:
        late_inode = None
    # Stopped first: describing the repository again reads all of it.
    _signal(sudo, "INT", script)
    deadline = time.time() + timeout
    while _running(script) and time.time() < deadline:
        time.sleep(0.05)
    late = _running(script)
    if late:
        _signal(sudo, "KILL", script)
    try:
        last.unlink()
    except OSError:
        pass
    token = str(state.get("token", ""))
    if re.fullmatch(r"[0-9a-f]{12}", token):
        for name in ("", ".link"):
            try:
                os.unlink(os.path.join(_gitdir(root, folder), "ichnos-canary-" + token + name))
            except OSError:
                pass
    snapshot = Snapshot.worktree(root)
    tables: dict[str, set[int]] = {t: set() for t in "opsl"}
    try:
        with open(out, errors="replace") as lines:
            for line in lines:
                found = ENTRY.match(line)
                if found:
                    tables[found.group(1)].add(int(found.group(2)))
        errors = err.read_text(errors="replace")
    except OSError:
        return None, ["what the watcher wrote could not be read"], seconds, snapshot
    if not os.environ.get("ICHNOS_KEEP_TRACE"):
        shutil.rmtree(folder, ignore_errors=True)
    if late:
        return None, ["the watcher did not stop when asked"], seconds, snapshot
    if PROBLEM.search(errors):
        return None, ["the watcher reported a problem: " + " ".join(errors.split())[-200:]], seconds, snapshot
    if any(len(table) >= KEYS for table in tables.values()):
        return None, [f"more than {KEYS} files were touched: some were not counted"], seconds, snapshot
    if not alive or late_inode is None or late_inode not in tables["o"]:
        return None, ["the watcher ended before the job did"], seconds, snapshot
    if any(inode not in tables[table] for table, inode in state["canary"].items()):
        return None, ["the inode numbers the kernel reports do not match those of the files here"], seconds, snapshot
    # The job must leave the repository as it found it: a file it rewrote was read under an
    # inode that no longer exists, and a result that depends on its own output proves nothing.
    if snapshot.tree() != state["tree"]:
        return None, ["the job changed files of the repository"], seconds, snapshot
    now = _inodes(root, snapshot)
    if now != state["inodes"]:
        moved = next((p for p in state["inodes"] if now.get(p) != state["inodes"][p]), "a file")
        return None, [f"{moved} was replaced during the job"], seconds, snapshot
    footprint = Footprint()
    touched = tables["o"] | tables["p"] | tables["s"] | tables["l"]
    walked = tables["o"] | tables["p"]
    for path, inode in now.items():
        if inode not in touched:
            # A link is followed without a trace of its own: its folder being walked through is enough.
            if path in snapshot.links and now.get(path.rpartition("/")[0] + "/") in walked:
                footprint.files[path] = snapshot.files[path]
            continue
        if path.endswith("/"):
            path = path[:-1]
            if inode in tables["o"] or inode in tables["p"]:
                footprint.listings[path] = snapshot.listing(path)
            else:
                footprint.exists[path] = "dir"
        elif inode in tables["o"] or inode in tables["l"] or path in snapshot.gitlinks:
            footprint.files[path] = snapshot.files[path]
        elif path in snapshot.links:
            footprint.files[path] = snapshot.files[path]  # looked at: perhaps followed
        elif strict_stat or path.endswith(STANDS_IN):
            # Python only looks at a source whose bytecode it already has, and then runs the
            # bytecode: looking at it is depending on what it says.
            footprint.files[path] = snapshot.files[path]
        else:
            footprint.exists[path] = "file"
    if not footprint.files and not footprint.exists:
        # Seen on a real job: an action that reads the repository through GitHub's API, not from
        # the checkout. Remembered, it would have been skipped whatever changed.
        return None, ["it touched no file of the repository: what it depends on is somewhere Ichnos cannot see"], \
            seconds, snapshot
    return footprint, [], seconds, snapshot
