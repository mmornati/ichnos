# Findings

Measured on 29 November 2026 with Ichnos itself, in a Linux container on an arm64 Mac. On a
GitHub-hosted runner only Ichnos's own tests have run: tracing works there, low-overhead mode included.

## Does it work

| Check | Result |
|---|---|
| Unit and end-to-end tests | 36 pass on Linux, and on a GitHub-hosted runner |
| `ai-running-coach`, 1,118 `unittest` classes | 1,108 remembered, 10 fail in the container with or without tracing |
| `home-assistant-csnet-home`, 35 `pytest` files | 33 remembered, 2 fail in the container; second run skips all 33 |
| Tracing overhead, `ai-running-coach` | 1.6× elapsed (201 s to 327 s on 8 CPUs), 1.3× CPU time |
| Tracing overhead, `csnet-home` | 1.2× CPU time (61 s to 74 s) |
| Memory size, `ai-running-coach` | about 8 KB per unit, uncompressed |

The overhead is well under the 3.7× of the first spike, because `strace --seccomp-bpf` only stops
the process on the syscalls Ichnos needs.

## Is a skip ever wrong

**Jump of 12 merges (5 to 25 November), `ai-running-coach`.** Results remembered at the old commit,
then checked at the new one. 22 classes were skipped. Run anyway, all 22 passed and read exactly
the same files. The sample is small because three weeks of changes invalidated nearly everything.

**Merge by merge over the same 12 merges.** Ichnos runs at each merge with the memory built so
far, then every skipped class is run anyway and compared (`validation/walk.py`).

| | |
|---|---|
| Skips audited | 8,108, out of 13,525 class runs |
| Skipped classes that failed when run anyway | 1 |
| Skipped classes whose footprint differed when run anyway | 10 |
| Test time skipped | 44% (11,330 of 25,544 CPU seconds) |
| Classes skipped per merge | from 63 to 1,119 of about 1,130 |

Both kinds of discrepancy were real problems:

- **The wrong skip was a flaky test.** `test_llm_subscriptions.ReviewFixTests` fails in the
  container at 12 of the 13 revisions. It passed once, the pass was remembered, and the next merge
  skipped it. Ichnos does not handle this yet: see the known gaps in [the design](design.md).
- **The differing footprints were a parsing bug.** `strace` pads the result of a short line with
  spaces, and those lines were dropped: about one call in a thousand, usually the second half of a
  call that another process interrupted. A read lost that way left the file out of the footprint,
  so a wrong skip was possible, although none was observed. Fixed; the same test now gives an
  identical footprint on six runs in a row.

These figures come from the run before the parsing fix. The audit is being repeated with it.

An earlier audit found a precision bug: copying a `.pyc` counted as reading its source, which
inflated the footprint of some tests from about 15 files to about 100.

Not yet repeated with the real tool: the mutation test of the feasibility study.

## How much it saves

`ichnos estimate` replays the last 100 commits of the main line against today's footprints.
These figures predate the two fixes above and have not been measured again.

| Repository | Units | Work still run, mean | Median commit | Commits running nothing | Commits running 90% or more |
|---|---|---|---|---|---|
| `ai-running-coach` | 1,129 classes | 66% | 91% | 3 | 54 |
| `home-assistant-csnet-home` | 33 files | 54% | 29% | 16 | 46 |

`ai-running-coach` gains little per commit. A handful of modules are read by more than 800 of its
1,129 classes (`coach_config.py`, `arc_contract.py`, `arc_metrics.py`), and 18 of the last 100
commits touch one of them. Dropping folder listings from the footprints would only move the mean
from 66% to 60%, so coupling in the code, not the tracing rules, sets the limit.

## The other repositories

Share of merged pull requests whose merge commit has exactly the files of the pull request's last
commit. For those, the run on `main` repeats a run that already passed, and Ichnos would skip all
of it if the pull request's results are in the shared memory.

| Repository | Main workflow, median | Identical merges | Worth it |
|---|---|---|---|
| `graft` | CI, 6.0 min | 30 of 38 | Yes |
| `ai-nutrition-coach` | ci, 5.9 min | 27 of 39 | Yes |
| `leanproxy-mcp` | Test 3.9 min + Lint 2.5 min | 34 of 40 | Yes |
| `proton-faces` | Test 2.9 min, publish 5.1 min | 15 of 37 | Partly: a third of Test runs are scheduled |
| `ai-finance-coach` | CI, 2.9 min | 14 of 38 | Modest |
| `home-assistant-csnet-home` | Replay samples 18.4 min (pull requests only), others under 2 min | 26 of 40 | For the replay job |
| `paeon` | CI, 1.3 min | 39 of 40 | Little to gain: already fast |
| `mornati-blog` | build 1.5 min, deploy 2.5 min | 26 of 40 | Little to gain |
| `pinakas`, `system-one-router`, `ai-email-assistant`, `home-assistant-mel-garbage-collection` | under 1 min | most | No |

Durations are whole workflow runs, setup included. All these repositories are public, so the gain
is waiting time, not money.

Only the two repositories in the previous section were traced. For the others the per-commit
saving is unknown: `graft` needs Postgres and Vitest, `leanproxy-mcp` and `pinakas` are Go.
