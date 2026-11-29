#!/usr/bin/env python3
"""Starts an eBPF session and prints what it reports about a few ways of asking. For debugging."""
import os
import subprocess
import time

from ichnos import ebpf

session = ebpf.Session()
print("version", ebpf.version(), "strlen", session.strlen)
for line in open(os.path.join(session.dir, "program.bt")):
    if "sys_enter_chdir" in line:
        print("  probe:", line.strip()[:230])
subprocess.run(session.wrap(0, ["cat", "/etc/hostname"]), stdout=subprocess.DEVNULL)
try:
    os.chdir(session.mark + "/unit/5")
except OSError:
    pass
os.stat("/etc/hostname")
subprocess.run(["sh", "-c", f"cd {session.mark}/unit/6 2>/dev/null; cat /etc/hostname"], stdout=subprocess.DEVNULL)
subprocess.run(["sh", "-c", f"cd {session.mark}/unit/8"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
subprocess.run(["strace", "-f", "-e", "trace=chdir,stat,newfstatat", "-o", "/tmp/sh.strace", "sh", "-c",
                f"cd {session.mark}/unit/9 2>/dev/null; true"])
print("  strace of sh:", [l.strip()[:120] for l in open("/tmp/sh.strace")][:6])
time.sleep(2)
subprocess.run(session.wrap(7, ["cat", "/etc/hostname"]), stdout=subprocess.DEVNULL)
session.stop()
count = {}
for line in open(session.trace, errors="replace"):
    if not line.startswith("READY-") and line.strip():
        parts = line.split("\t")
        key = (parts[3], parts[7], parts[8].strip()[-12:] if parts[3] == "mark" else "")
        count[key] = count.get(key, 0) + 1
print("  events:", count)
print("  sound", session.sound, "sh is", os.path.realpath("/bin/sh"))
