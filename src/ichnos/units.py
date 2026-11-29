"""Splits a test suite into units Ichnos can skip one by one."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_UNITTEST = """
import sys, unittest, json
sys.path.insert(0, '.')
seen = {}
def walk(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            walk(item)
        elif type(item).__name__ == '_FailedTest':
            sys.exit('ichnos: cannot load ' + str(item))
        else:
            seen[type(item).__module__ + '.' + type(item).__name__] = 1
for folder in sys.argv[1:]:
    walk(unittest.defaultTestLoader.discover(folder, pattern='test_*.py', top_level_dir='.'))
print(json.dumps(sorted(seen)))
"""


def unittest_classes(root: Path, folders: list[str], python: str = sys.executable) -> list[dict]:
    """One unit per unittest class: fine enough to skip most of a suite, coarse enough to stay fast."""
    out = subprocess.run([python, "-c", _UNITTEST, *folders], cwd=root, capture_output=True, text=True)
    if out.returncode:
        raise SystemExit(out.stderr.strip() or "ichnos: test discovery failed")
    return [{"id": name, "cmd": [python, "-m", "unittest", name]} for name in json.loads(out.stdout)]


def pytest_files(root: Path, folders: list[str], python: str = sys.executable) -> list[dict]:
    """One unit per pytest file."""
    files = sorted({str(p.relative_to(root)) for f in folders for pattern in ("test_*.py", "*_test.py")
                    for p in (root / f).rglob(pattern)})
    return [{"id": f, "cmd": [python, "-m", "pytest", f, "-q", "-p", "no:cacheprovider"]} for f in files]
