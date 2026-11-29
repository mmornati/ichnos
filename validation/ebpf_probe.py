#!/usr/bin/env python3
"""Starts a few eBPF sessions around a small command and prints what happened. For debugging."""
import subprocess
import sys
import time

from ichnos import ebpf

for i in range(int(sys.argv[1]) if len(sys.argv) > 1 else 6):
    t = time.time()
    session = ebpf.Session()
    started = time.time() - t
    subprocess.run(session.wrap(0, ["cat", "/etc/hostname"]), stdout=subprocess.DEVNULL)
    early = session.process.poll()
    t = time.time()
    session.stop()
    stopped = time.time() - t
    noise = ("WARNING", "~~", "tracepoint:")
    said = [line for line in session._stderr().splitlines() if line.strip() and not any(n in line for n in noise)]
    events = sum(1 for line in open(session.trace, errors="replace") if not line.startswith("READY-"))
    print(f"start {started:.2f}s stop {stopped:.2f}s sound={session.sound} exited-before-stop={early} "
          f"exit-code={session.process.returncode} strlen={session.strlen} events={events} stderr={said[-3:]}")
    if i == 0:
        last = None
        for line in open(session.trace, errors="replace"):
            short = line.rstrip()[:90]
            if short != last:
                print("   ", short)
            last = short
        print("    stderr:", [line for line in session._stderr().splitlines() if "discarded" not in line and "~~" not in line and not line.startswith("tracepoint")][:8])
        print("    wrap:", session.wrap(0, ["cat"])[:3])
    session.close()
