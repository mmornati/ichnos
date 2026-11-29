# Findings

The first part was measured on 29 November 2026 for version 0.1. [On pull requests](#on-pull-requests),
at the end, was measured the same day and the next for version 0.2.

Measured on 29 November 2026 with Ichnos itself, in a Linux container on an arm64 Mac. On a
GitHub-hosted runner only Ichnos's own tests and its action have run: tracing works there, low-overhead mode included,
and a second run on unchanged files is skipped through the shared memory.

## Does it work

| Check | Result |
|---|---|
| Unit and end-to-end tests | 67 pass on Linux under each tracer, and on a GitHub-hosted runner |
| `ai-running-coach`, 1,119 `unittest` classes | 1,111 remembered, 8 fail in the container |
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
far, then every skipped class is run anyway and compared (`validation/walk.py`). Final run:

| | |
|---|---|
| Skips audited | 8,126, out of 13,537 class runs |
| Skipped classes that failed when run anyway | 0 |
| Skipped classes whose footprint differed when run anyway | 0 |
| Test time skipped | 43% (12,745 of 29,351 CPU seconds) |
| Classes skipped per merge | from 63 to 1,122 of about 1,130 |

The audit was run three times, and each of the first two found a bug that is now fixed:

1. **Copying a `.pyc` counted as reading its source.** Footprints of some tests went from about
   15 files to about 100. An error on the safe side: needless runs, no wrong skip.
2. **Padded `strace` lines were dropped.** `strace` pads the result of a short line with spaces,
   and those lines were ignored: about one call in a thousand. A read lost that way left the file
   out of the footprint, so a wrong skip was possible. It showed as 10 footprints that differed
   between two runs of the same test.

The second run also had **one wrong skip, caused by a flaky test**:
`test_llm_subscriptions.ReviewFixTests` fails in the container at 12 of 13 revisions, passed once,
and was skipped at the next merge. Ichnos now remembers failures and puts a pass that follows a
failure on probation ([design](design.md#flaky-tests)), which would have caught it. That rule was
added after the final run, where the test happened never to pass, so the audit does not show it
at work.

Not yet repeated with the real tool: the mutation test of the feasibility study.

## What it costs in waiting time

Skipping 43% of the test time did not make `ai-running-coach` faster. Elapsed time of the suite on
8 CPUs, second audit run:

| | Seconds |
|---|---|
| Without Ichnos (measured at one revision) | 201 |
| With Ichnos, mean of the 12 merges | 198 |
| With Ichnos, median merge | 185 |
| Best three merges, nearly everything skipped | 33 to 34 |
| Worst five, nearly everything run again | 269 to 399 |

Tracing costs 1.6× here. A merge that touches a module read by most tests runs everything, traced,
and those merges cancel the gain of the others. The elapsed times of the final run are not used:
other work was running on the machine.

### Where the tracing time goes

60 classes of `ai-running-coach` taken at random, one at a time:

| | Seconds | Relative |
|---|---|---|
| Plain | 59.5 | 1× |
| Under `strace`, as Ichnos runs it | 125.1 | 2.1× |
| Under `strace` without `--seccomp-bpf` | 179.7 | 3.0× |
| Ichnos reading the traces afterwards | 14.6 | +0.25× |

`strace` itself is four fifths of the cost. A class makes about 24,000 traced calls, and in the
trace examined 71% of them are `newfstatat`: Python probing for modules.

### The eBPF tracer

The whole suite of `ai-running-coach` (1,140 classes, 8 at a time), each tracer twice:

| | Result |
|---|---|
| Remembered by `strace` / by eBPF | 1,132 / 1,132 (the other 8 fail) |
| Classes eBPF would not vouch for | 0 |
| Same footprint under both tracers | 1,131 of 1,132 |
| Same footprint on two runs, eBPF | 1,132 of 1,132 |
| Same footprint on two runs, `strace` | 1,132 of 1,132 |

The one difference is eBPF being right. `TestMacReleaseSigning` writes its own
`scripts/fetch-sparkle.sh` in a temporary folder and runs it by that relative name. The `strace`
reader did not know the working directory of that new process and took it for the repository's
file of the same name. A needless dependency there, but the same confusion could hide a real one:
a known weakness of the `strace` reader, not fixed.

Elapsed time, first round (the second was disturbed by other work on the machine):

| | Seconds | Relative |
|---|---|---|
| Plain | 158 | 1× |
| eBPF | 225 | 1.4× |
| `strace` | 327 | 2.1× |

Reading the trace was then made faster (a path without escapes is not decoded, what a path stands
for is remembered, a path looked at many times is recorded once), with identical footprints for
all 1,132 classes under both tracers. Where the time of an eBPF run goes now, two runs:

| | Seconds |
|---|---|
| Running the tests | 192 and 209, against 148 and 179 plain |
| Waiting for `bpftrace` to finish writing | 10 and 7 |
| Reading the trace | 24 and 24 (about 44 before) |
| Remembering the results | 1 |
| Whole run | 226 and 242: 1.4× plain, as before |

So the faster reading did not shorten the whole run. Run one at a time, the tests are not slowed
by eBPF (60 classes: 55 s against 51 to 56 s plain). Eight at a time they are, by 30 to 40 s,
and `bpftrace` is still several seconds behind when they end: it writes 1.5 GB of text from a
single thread. Plain runs on this machine also vary by 30 s from one to the next, so these
figures are rough. The next gain is in producing fewer events, not in reading them faster.

Fewer events were then reported: looks at paths under system folders (23% of the events of a
sample of 240 classes, Python looking for its modules), the end of folder listings and `fcntl`
commands that change nothing. 28% fewer events on that sample, and the same footprints for all
1,132 classes of the whole suite. Leaving out every look already seen in the same unit would
remove 43% of the events, but `bpftrace` can only do that with a table of several hundred
megabytes in the kernel.

Elapsed time of the whole suite after that, in the order the runs were made:

| Run | Seconds |
|---|---|
| Plain | 194 |
| eBPF | 221 (tests 192, waiting for `bpftrace` 7, reading 21) |
| Plain | 269 |
| eBPF | 177 (tests 161, waiting for `bpftrace` 4, reading 11) |
| Plain | 151 |

Plain runs range from 151 to 269 s on this machine, more than the difference being measured.
Fastest against fastest, eBPF is at 1.2× plain. A quieter machine is needed to say more.

### On GitHub's runners

The whole suite of `ai-running-coach` (1,140 classes, 4 at a time) on three hosted runners
(4 processors, Linux 7.0, `bpftrace` 0.25), each running it plain, with eBPF and with `strace`,
in a different order:

| Runner | Plain | eBPF | `strace` | Second run, everything skipped |
|---|---|---|---|---|
| 1 | 461 s | 586 s, 1.27× | 823 s, 1.79× | 2 s |
| 2 | 631 s | 840 s, 1.33× | 1,237 s, 1.96× | 3 s |
| 3 | 445 s | 573 s, 1.29× | 853 s, 1.92× | 2 s |

- **eBPF costs 1.3×, `strace` 1.8× to 2×.** Under eBPF the tests take 13% to 20% longer, and
  reading the trace afterwards adds 48 to 75 s.
- **Deciding to skip 1,140 classes takes 2 to 3 seconds.**
- **Same footprints.** 1,136 of the 1,137 classes both tracers remembered have the same
  footprint; the other one is the class described above, where eBPF is right.
- **eBPF refused 3 classes** because they use io_uring, whose file accesses are not syscalls.
  `strace` remembered them without noticing: a blind spot of `strace` found on a real project.

On a GitHub-hosted runner (4 processors, Linux 7.0, `bpftrace` 0.25): a session starts in 0.8 s
and stops in 0.3 s, all four processors are seen, and the 67 tests of Ichnos pass under eBPF.


## How much it saves

`ichnos estimate` replays the last 100 commits of the main line against today's footprints.
The `ai-running-coach` line was measured after the two fixes, the other one before.

| Repository | Units | Work still run, mean | Median commit | Commits running nothing | Commits running 90% or more |
|---|---|---|---|---|---|
| `ai-running-coach` | 1,132 classes | 58% | 68% | 3 | 38 |
| `home-assistant-csnet-home` | 33 files | 54% | 29% | 16 | 46 |

`ai-running-coach` gains little per commit. A handful of modules are read by more than 800 of its
classes (`coach_config.py`, `arc_contract.py`, `arc_metrics.py`), and 18 of the last 100 commits
touch one of them. Coupling in the code, not the tracing rules, sets the limit.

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

### `ai-running-coach`, the run on `main`

The same question, asked to GitHub with `ichnos passed-in-pull-request` for the last 40 commits of
`main` and every job of the Tests workflow (3 to 11 minutes per run): 11 would not have repeated
them, 18 came from a pull request that was not up to date, and 11 from a pull request on which not
all of those jobs ran.

Only the two repositories in the previous section were traced with a passing result.

### `ai-nutrition-coach`

It is a Node and pnpm monorepo (Vitest, Playwright, docker), not Python.

- **Tracing follows Node.** One traced `pnpm test` gave a footprint of 898 of the 1,323 files,
  among them `docs/`, `infra/nginx` and the workflow files that the repository's hand-written
  path filter lists by hand as "read by the unit tests".
- **Tracing is expensive on Node.** On an idle machine, `pnpm test` takes 57 to 78 s plain. Traced,
  the command takes 115 to 187 s (2× to 2.4×) and Ichnos then needs about 50 s more to read the
  trace, so close to 3× in all.
- **Time limits break.** One test with a 5 s limit took 10 s under tracing and failed in one traced
  run out of two. Another test of the suite is flaky in the container even without tracing.
- **As a single unit the suite reads two thirds of the repository**, so tracing would add little
  over the existing path filter. Splitting it per test file was not tried.
- **The sure gain needs no tracing.** `ichnos passed-in-pull-request` asks GitHub whether the
  merged pull request passed the same jobs on the same git tree. Replayed on the last 40 commits
  of `main`: 15 would not have repeated their tests, 10 came from a pull request that was not up
  to date, and 15 from a pull request whose tests the path filter had skipped. The 27 of 39 in the
  table above counted identical files only, not whether the tests had run.
- **Seen working.** The change was merged in ai-nutrition-coach#80. Its own merge was the first
  case: on `main`, unit, unit-dst, build and both e2e jobs were skipped, `ci-ok` was green and
  the image was published. The whole run took 3.7 minutes, against a median of 5.9.

### The run on `main`, in four repositories

`ichnos passed-in-pull-request` is now merged in four repositories. In each, the merge of the
pull request that added it was the first case, and the run on `main` skipped as expected.

| Repository | Skippable, of the last 40 commits of `main` | Run on `main` after the merge | Before |
|---|---|---|---|
| `ai-nutrition-coach` | 15 | 3.7 min: unit, build and e2e skipped, image and publish run | 5.9 min median |
| `graft` | 11 | 17 s: everything skipped | 6.0 min median |
| `ai-running-coach` | 22 | 18 s: everything skipped | 3 to 11 min |
| `leanproxy-mcp` | about 30 | Lint 30 s instead of 2.5 min. Test unchanged, about 5 min: the `test` job still runs for the Codecov base report | |

"Skippable" was replayed against GitHub's records before the change, not observed over time.

## On pull requests

Version 0.2 decides before a job starts, and can watch a whole job. Both were tried on
`home-assistant-csnet-home`, a Python project with 297 merged pull requests, in a draft pull
request of nine pushes ([#298](https://github.com/mmornati/home-assistant-csnet-home/pull/298)),
and replayed on the 166 pushes of its last 60 merged pull requests. Everything below ran on
GitHub-hosted runners unless said otherwise.

### In short

| Question | Answer |
|---|---|
| Does it skip the right jobs? | Yes, on every push of the trial: see the table below |
| Does it need a path filter? | No. One job was found that it cannot follow, and it now refuses to remember such a job |
| What does a job cost when it runs? | Watched: 0 to 7% and about 10 s. Traced with eBPF: 9 to 13% on tests, 20 to 30% on a job that installs its tools |
| Is it worth it on short jobs? | **No.** On five jobs of 12 s to 105 s, 4% of runner time is saved and nobody waits less |
| Is it worth it on a long job? | **Yes.** A 16-minute job starts 110 times instead of 137 with the hand-written filter it replaces |

### What tracing and watching cost

The project's own tests, timed in turn in one job, three rounds
(`pytest tests/`, one process, about 1,200 tests):

| | Seconds | Relative |
|---|---|---|
| Plain | 31.7, 32.2, 32.5 | 1× |
| Watched as a job (`ichnos watch`) | 34.3, 34.4, 34.8 | 1.07× |
| Traced with eBPF (`ichnos run`) | 36.2, 36.4, 36.7 | 1.13× |
| Traced with `strace` | 77.8, 79.0, 78.2 | 2.44× |

The replay of recorded days, a longer job (`pytest tests/replay -n auto`, 35 tests on 4
processors), two rounds:

| | Seconds | Relative |
|---|---|---|
| Plain | 433.7, 428.2 | 1× |
| Watched as a job | 434.8, 410.3 | 0.98×: no cost that can be told from the noise |
| Traced with eBPF | 478.2, 462.5 | 1.09× |

Watching sends nothing out of the kernel until the end, which is why it costs less than
tracing. What it does cost is fixed: the watcher takes 3.7 to 8.6 s to be ready on a hosted
runner, and about 3 s to stop and be read.

### The trial, push by push

The `Validate` workflow has six jobs. Four became traced units (`style`, `lint`, `tests`,
`security`), Hassfest became a watched job, and the HACS validation was left alone (see below).
Before the trial, the median run of this workflow on a pull request took 115 s from start to end
(20 runs, 78 to 131 s).

| Push | Jobs started, of five | Start to end |
|---|---|---|
| The workflow file itself | all five | 150 s, 186 s |
| The file of units | `style`, `tests` | 143 s |
| A new, unrelated workflow file | `style` | 38 s |
| `README.md` | `style` | 50 s |
| One test file | `style`, `tests` | 132 s |
| One translation file | `style`, `tests`, Hassfest | 174 s |
| One source file | all five | 189 s |

- **Nothing was declared.** That a translation is read by Hassfest and by the tests, and not by
  the linter or the security scan, came from watching and tracing.
- **`style` always ran.** `black .` and `isort .` walk the whole repository and read
  `README.md`: a job that reads everything gains nothing.
- **When everything runs, the run is slower than before**: 150 to 189 s against 115 s. The plan
  comes first (6 to 12 s, plus the wait for a second runner), and the jobs are traced.
  `tests` is not comparable: in the trial it installs another test harness than on `main`.
- **A failure stays a failure.** A push that broke the formatting made `style` fail and the
  gathering job with it, while three other jobs were skipped.

Per job, when it ran (median, against the median before):

| Job | Before | In the trial | |
|---|---|---|---|
| `lint` (installs Home Assistant, then Pylint) | 105 s | 126 s (113 to 163) | traced |
| `security` (installs, then Bandit) | 103 s | 133 s (111 to 156) | traced |
| `style` | 12 s | 22 s (16 to 31) | traced |
| Hassfest (a container action) | 18 s | 30 s (28 to 34) | watched |
| The plan | | 8 s (6 to 12) | |
| The job that publishes the memory | | 9 s (6 to 15) | |

A `pip install` of a large package is the expensive thing to trace: thousands of files written,
each one an event.

### Replayed on 166 real pushes

The footprints made on GitHub during the trial, applied to every commit of the last 60 merged
pull requests, each taken as one push (`ichnos estimate --pulls`):

| Job | Not started, of 166 pushes |
|---|---|
| `lint` | 64 |
| `security` | 60 |
| Hassfest | 60 |
| `tests` | 32 |
| `style` | 19 |
| No job at all | 19 |
| All five | 101 |

With the durations measured above, and counting the plan, the memory job and the gathering job:

| | Runner seconds, 166 pushes | Longest job per push |
|---|---|---|
| Before | 47,559 | 106 s |
| With Ichnos | 45,781 (4% less) | 111 s |
| With Ichnos, if a job that runs cost what it did before | 35,698 (25% less) | |

So on this workflow a quarter of the work is avoided, and nearly all of that is spent again on
following the jobs that do run. `tests` is an estimate here (its plain time, times 1.13, plus
8 s): the trial's own `tests` job does different work.

On a private repository GitHub bills each job rounded up to the minute: the three extra jobs
would then cost more than they save. All of this was measured on a public one.

### A long job, against its hand-written filter

`Replay samples` takes 16 minutes (median of 30 runs, 7 to 35) and has a careful `paths:`
filter, with exclusions and a comment that justifies them. One traced run of it gave a footprint
of 35 files, 79 paths looked at, 7 folders and 217 absent paths (in a container, with `strace`).
On the same 166 pushes (`validation/filter_vs_footprint.py`):

| | Pushes that start the job |
|---|---|
| The hand-written filter | 137 |
| Ichnos | 110 |
| Both | 109 |
| The filter only | 28 |
| Ichnos only | 1 |

- **27 fewer starts of a 16-minute job**, a fifth of them. GitHub applies `paths:` to everything
  the pull request has changed so far, so once a matching file is touched, every later push
  runs the job, even a fix to a comment elsewhere. A footprint is compared push by push.
- The one push only Ichnos would start is an artefact of the replay: the branch had merged
  `main`, whose state the replay does not have in memory and a real run would.
- Watched, this job costs nothing measurable, so those 27 starts are a net gain: about 7 hours
  of runner time over 60 pull requests, and as many 16-minute waits.
- This job also reads samples fetched from another repository, which git does not see. Their
  version has to be given as a `key`.

### What went wrong, and what was changed

- **A job that reads the repository through the network.** The HACS validation asks GitHub's API
  for the files, and never opens the checkout. Watched, it depended on one file, the workflow,
  and would have been skipped whatever changed. A watched job that touched no file of the
  repository is now refused. A job that reads some files locally and the rest remotely would
  still be remembered wrongly: leave such jobs out.
- **Bytecode that was already there.** When a step before the watching had compiled the Python
  sources, the watched job only looked at them: 17 files read where 35 were. Looking at a Python
  source now counts as reading it, and the guide says to start watching right after the checkout.
- **Tests that copy files of the repository into a system folder.** One test file copies
  blueprints into the test harness's own folder; a traced unit that does so is not remembered,
  as designed. It was left out of the trial.
- **An Ichnos traced by another one** was never remembered, because of a path its eBPF session
  makes over-long on purpose. Fixed: this repository's own tests are now skipped when untouched.

### On this repository

Ichnos's own workflows use all of it since 0.2. The hand-written path filter of the
documentation workflow is gone: its build is a traced unit, skipped by the plan on the first
push that only touched the code. The test job grew from 1 min 36 s to about 2 min 20 s when it
runs: it is a tracer tracing itself. The plan takes 5 to 10 s.

### Not measured

- A second project, another language, a monorepo.
- The trial over weeks: nine pushes in one day say that it works, not how it ages.
- Pull requests from forks, which read the memory and publish nothing.
- A docker build under watch. A `docker run` that mounts the repository elsewhere is covered by
  a test that runs on GitHub.
