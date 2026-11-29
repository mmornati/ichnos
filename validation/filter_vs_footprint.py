"""A hand-written path filter against a traced footprint, on the pushes of real pull requests.

For each commit of each pull request, as one push:

* the path filter runs the job if a file the pull request changed so far matches it, which is
  how GitHub applies `paths:` to a pull request;
* Ichnos runs it if what the footprint looks at is in a state not seen before in that pull
  request, its base included.

    gh pr list --state merged --limit 60 --json number,headRefOid,baseRefOid > pulls.json
    git fetch origin 'refs/pull/*/head:refs/pulls/*'
    python3 validation/filter_vs_footprint.py --store .ichnos/memo --unit replay --pulls pulls.json \\
        --path 'src/**' --path '!**/*.md'

A pattern that starts with `!` excludes, and the last one that matches wins, as on GitHub.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ichnos.estimate import newest_records, state  # noqa: E402
from ichnos.footprint import Footprint  # noqa: E402
from ichnos.snapshot import Snapshot  # noqa: E402


def pattern(glob: str) -> re.Pattern:
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + "$")


def filtered(files: list[str], rules: list[tuple[bool, re.Pattern]]) -> bool:
    """Whether a `paths:` filter made of these rules lets the workflow run for these files."""
    for name in files:
        keep = False
        for include, rule in rules:
            if rule.match(name):
                keep = include
        if keep:
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", default=".")
    parser.add_argument("--store", required=True)
    parser.add_argument("--unit", required=True)
    parser.add_argument("--pulls", required=True)
    parser.add_argument("--path", action="append", required=True)
    args = parser.parse_args()
    root = Path(args.root)

    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True).stdout

    records = [r for r in newest_records(Path(args.store)) if r["unit"] == args.unit]
    if not records:
        sys.exit(f"no passing record of {args.unit} in {args.store}")
    footprint = Footprint.from_json(records[0]["footprint"])
    rules = [(not p.startswith("!"), pattern(p.lstrip("!"))) for p in args.path]
    counts = {"both": 0, "filter only": 0, "ichnos only": 0, "neither": 0}
    for pull in json.loads(Path(args.pulls).read_text()):
        base = git("merge-base", pull["headRefOid"], pull["baseRefOid"]).strip()
        if not base:
            continue
        seen = {state(footprint, Snapshot.commit(root, base))}
        for sha in reversed(git("rev-list", "--first-parent", f"{base}..{pull['headRefOid']}").split()):
            by_filter = filtered([f for f in git("diff", "--name-only", base, sha).split("\n") if f], rules)
            now = state(footprint, Snapshot.commit(root, sha))
            by_ichnos = now not in seen
            seen.add(now)
            counts["both" if by_filter and by_ichnos else "filter only" if by_filter else
                   "ichnos only" if by_ichnos else "neither"] += 1
    total = sum(counts.values())
    print(f"{total} pushes. The job runs for: both {counts['both']}, the filter only {counts['filter only']}, "
          f"Ichnos only {counts['ichnos only']}, neither {counts['neither']}.")
    print(f"The filter starts it {counts['both'] + counts['filter only']} times, Ichnos "
          f"{counts['both'] + counts['ichnos only']} times.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
