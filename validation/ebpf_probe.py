#!/usr/bin/env python3
"""Starts an eBPF session around one small command per processor and says what was seen. For debugging."""
import os
import subprocess
import time

from ichnos import ebpf

t = time.time()
session = ebpf.Session()
started = time.time() - t
cpus = sorted(os.sched_getaffinity(0))
for cpu in cpus:
    subprocess.run(["taskset", "-c", str(cpu), *session.wrap(cpu, ["cat", "/etc/hostname"])], stdout=subprocess.DEVNULL)
t = time.time()
session.stop()
seen = {}
for line in open(session.trace, errors="surrogateescape"):
    event = ebpf._fields(line)
    if event:
        seen.setdefault(event[3], 0)
        seen[event[3]] += 1
owner = ebpf.owners(session.trace, session.mark) or {}
print(f"bpftrace {ebpf.version()} start {started:.2f}s stop {time.time() - t:.2f}s sound={session.sound} strlen={session.strlen}")
print(f"units seen: {sorted(set(owner.values()))} of {cpus}")
print("events:", seen)
session.close()
