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


def _running(script: str) -> bool:
    return subprocess.run(["pgrep", "-f", script], capture_output=True).returncode == 0


def start(root: Path, name: str, timeout: float = 30.0) -> tuple[bool, str]:
    """Starts watching. Returns whether it did, and why not."""
    sudo = ebpf._root()
    if sudo is None or not shutil.which("bpftrace"):
        return False, "bpftrace as root is not available here"
    folder = state_dir(root, name)
    stop_quietly(folder)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    # Before the watching starts: reading the repository to describe it must not count as the job's.
    snapshot = Snapshot.worktree(root)
    state = {"root": str(root), "name": name, "tree": snapshot.tree(), "inodes": _inodes(root, snapshot)}
    gitdir = subprocess.run(["git", "-C", str(root), "rev-parse", "--absolute-git-dir"], capture_output=True,
                            text=True).stdout.strip() or str(folder)
    canary = Path(gitdir) / ("ichnos-canary-" + os.urandom(6).hex())
    if not os.path.exists("/sys/kernel/tracing/available_filter_functions"):
        # In some containers the list of functions that can be watched is not mounted: bpftrace needs it.
        subprocess.run([*sudo, "mount", "-t", "tracefs", "nodev", "/sys/kernel/tracing"], capture_output=True)
    why = "bpftrace did not start"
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
            state.update(script=str(script), out=str(out), err=str(err), canary=seen, started=time.time(),
                         files=[str(canary), str(link)])
            (folder / "state.json").write_text(json.dumps(state))
            return True, style
        why = " ".join(err.read_text(errors="replace").split())[-300:] or why
        subprocess.run([*sudo, "pkill", "-KILL", "-f", str(script)], capture_output=True)
    shutil.rmtree(folder, ignore_errors=True)
    return False, why


def stop_quietly(folder: Path) -> None:
    """Ends a watcher left behind by an earlier start of the same job."""
    sudo = ebpf._root()
    if sudo is not None and folder.is_dir():
        for script in folder.glob("*.bt"):
            subprocess.run([*sudo, "pkill", "-KILL", "-f", str(script)], capture_output=True)


def stop(root: Path, name: str, timeout: float = 120.0) -> tuple[Footprint | None, list[str], float, Snapshot]:
    """Stops watching. Returns the footprint, or None and why the job cannot be remembered."""
    folder = state_dir(root, name)
    try:
        state = json.loads((folder / "state.json").read_text())
    except (OSError, ValueError):
        return None, ["it was not being watched"], 0.0, Snapshot.worktree(root)
    seconds = time.time() - state["started"]
    sudo = ebpf._root() or []
    # Stopped first: describing the repository again reads all of it.
    subprocess.run([*sudo, "pkill", "-INT", "-f", state["script"]], capture_output=True)
    deadline = time.time() + timeout
    while _running(state["script"]) and time.time() < deadline:
        time.sleep(0.05)
    late = _running(state["script"])
    if late:
        subprocess.run([*sudo, "pkill", "-KILL", "-f", state["script"]], capture_output=True)
    for path in state.get("files", []):
        try:
            os.unlink(path)
        except OSError:
            pass
    snapshot = Snapshot.worktree(root)
    tables: dict[str, set[int]] = {t: set() for t in "opsl"}
    try:
        with open(state["out"], errors="replace") as lines:
            for line in lines:
                found = ENTRY.match(line)
                if found:
                    tables[found.group(1)].add(int(found.group(2)))
        errors = Path(state["err"]).read_text(errors="replace")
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
        else:
            footprint.exists[path] = "file"
    return footprint, [], seconds, snapshot
