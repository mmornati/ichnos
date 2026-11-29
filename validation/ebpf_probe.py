#!/usr/bin/env python3
"""Starts an eBPF session around one small command and prints every line it wrote. For debugging."""
import subprocess

from ichnos import ebpf

session = ebpf.Session()
print("version", ebpf.version(), "strlen", session.strlen)
subprocess.run(["sh", "-c", f"cd {session.mark}/unit/6 2>/dev/null; cat /etc/hostname"], stdout=subprocess.DEVNULL)
subprocess.run(["bash", "-c", f"cd {session.mark}/unit/7 2>/dev/null; cat /etc/hostname"], stdout=subprocess.DEVNULL)
session.stop()
for line in open(session.trace, errors="replace"):
    if not line.startswith("READY-"):
        print("  |", repr(line.rstrip("\n"))[:170])
print("sound", session.sound)
