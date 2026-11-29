# Design

Ichnos replaces hand-written path filters with one rule:

> A command that passed is not run again while everything it read is unchanged.

There is no separate "learn the dependency map" phase and no diff between commits. Every run that
executes is traced, and its footprint is stored next to its result. This supersedes the two-phase
design in [the feasibility study](feasibility-and-plan.md), whose map went stale within a week.

## Why a remembered result cannot go stale

A deterministic command can only start depending on a new file if something it already reads
changes: a new import comes from an edited source file, a new config key from an edited config.
That edit invalidates the footprint, the command runs again, and the new run records the new
footprint. So the check "nothing in the footprint changed" also guarantees the footprint itself is
still right. [The walk validation](findings.md) tests this on real history.

## What a footprint holds

| Entry | Recorded when the command... | Invalidated when... |
|---|---|---|
| `files` | reads or executes a file | its content changes or it disappears |
| `exists` | only looks at a path (`stat`, `access`) | the path disappears or changes type |
| `listings` | lists a folder | an entry is added to or removed from it |
| `absent` | looks for a path that is not there | the path appears |

Entries are checked against the files git can see: tracked files, and untracked files that are not
ignored. Ignored files are treated as build outputs, not inputs.

### Rules that keep footprints small and correct

- **Copies are followed.** If a run copies repository files to a sandbox and reads the copies, it
  depends on the originals it read, not on everything it copied. Copies are recognised from
  `sendfile` and `copy_file_range`, and from `cp`, `install` and `mv` by name. A copy Ichnos does
  not recognise counts as a read, which costs precision but never correctness.
- **Bytecode stands for its source.** Reading `__pycache__/x.cpython-312.pyc` is depending on `x.py`.
- **A run that modifies a file it read is not remembered.**
- **Symlinks and submodules** inside the repository become dependencies on the link itself.

### Two tracers, one set of rules

| | eBPF (`bpftrace`) | `strace` |
|---|---|---|
| Needs | root, or `sudo` without a password | nothing |
| How | the kernel reports each call as it returns; nothing is stopped | stops the process at every call |
| One tracer for | the whole run: units are told apart afterwards | each unit |
| Fixed cost | about one second per run, to start and stop | none |

Both end as the same list of calls, read by the same rules, and the test suite runs under each.
eBPF is used when it is available.

With eBPF, a unit asks to be watched by trying to enter a folder whose name only Ichnos knows,
because process ids are not the same inside a container and in the kernel. Anything doubtful makes
a unit run but not be remembered, and its outcome says why: events lost by `bpftrace`, a path
longer than `bpftrace` carries (about 200 bytes before version 0.21, 1,024 after), a line of the
trace that is not an event, a descriptor whose path is not known. A unit that uses io_uring,
`chroot` or a 32-bit program is not remembered either: under `strace` those go unnoticed.

Three things learnt the hard way, all on GitHub's runners (Linux 7.0, `bpftrace` 0.25):

- The per-syscall tracepoints report one processor out of four there, without a warning. Ichnos
  uses the raw tracepoint that covers every syscall, which reports them all.
- A path read when a call starts may not be in memory yet, and reads as empty. Everything is read
  when the call returns.
- `bpftrace` drops what is left in its buffers when told to stop. Ichnos first waits for an echo
  of its own to come back through the same buffers, twice.

### Without tracing: the whole tree

`ichnos run --whole-tree`, `ichnos seen` and `ichnos remember` tie a result to one hash of every
visible file instead of a traced footprint. Such a result is reused only on identical files:
the merge commit of a pull request that `main` did not move under, or a re-run. It is the
fallback for what `strace` cannot follow (a docker build happens in the daemon) or slows too much.

`ichnos passed-in-pull-request` answers the same question from GitHub's own run results
instead of the shared memory: the commit must be the merge of a pull request whose last commit
has the same git tree, and the named jobs must have succeeded, not been skipped, in a successful
run of the same workflow on that commit. It needs no write access and trusts nothing a pull
request could write.

### Deciding before a job starts

`ichnos run` skips a command, but by then the runner has started, the code is checked out and the
tools are installed. `ichnos plan` moves the decision to a job of its own. It reads a file of
units, each a name and a command, and for each unit looks for a passing record whose footprint
still holds. Nothing is run. Its answer, job by job, is what the other jobs test in their `if`.

The same file is read by `ichnos run --units FILE --id NAME` in the job that runs the unit, so
the two cannot disagree about what the unit is.

GitHub counts a skipped job as passed, whoever skipped it. `ichnos verdict` is for the job that
gathers the others: given GitHub's own `toJSON(needs)`, it fails unless each job passed, or was
skipped and the plan, having itself passed, had said it could be.

### A whole job, watched by inode

A job made of several steps, of other people's actions or of containers cannot be wrapped in one
command. `ichnos watch start` and `ichnos watch stop` follow it from the outside. Between the two,
four eBPF probes on the kernel's own file hooks keep the inode numbers of what any process opened,
checked access to or walked through, read the attributes of, or read as a link. At the end those
numbers are matched with the files of the repository.

| | A traced command | A watched job |
|---|---|---|
| Follows | the command and its children | every process of the machine |
| Tells a file by | its path, resolved call by call | its inode |
| A container that mounts the repository elsewhere | not seen with `strace`, seen with eBPF if the path can be resolved | seen: same inode |
| io_uring | not remembered | seen: the hooks are below it |
| A path looked for and absent | recorded, path by path | covered by the folder: see below |
| What the kernel sends | every call, as text | nothing until the end: four tables |

The inode approach cannot name a file that does not exist. Instead, **a folder that was walked
through is depended on for its list of entries**: looking for `conftest.py` in `tests/` walks
through `tests/`, and creating that file changes the list. So does creating any other file there,
which is a needless run, never a wrong skip. A link counts as followed once its folder was walked
through, because not every kernel lets following be watched.

A watched job is not remembered when:

- it changed a file git can see, or replaced one (the read happened on an inode that is gone);
- a table of the kernel filled up (a million inodes each);
- the watcher was no longer running at the end, or did not see a file made and read at that very
  moment;
- two files touched on purpose at the start do not come back, which would mean that this kernel
  and this filesystem do not give the inode numbers `stat` gives.

### Known gaps

| Not tracked | What to do |
|---|---|
| Tool versions, runner image, environment variables | Pass them with `--key`. In GitHub Actions the workflow file is always part of the footprint |
| Dependencies installed in an earlier step | Install them inside the unit, so the file that lists them is read |
| The network, the clock, randomness | Keep a periodic full run with `--no-skip` |
| Tests with a time limit: tracing slows them (1.2× to 3×) and one may time out | Raise the limit when `ICHNOS=1` is set, or use `--whole-tree` |
| Files git ignores (local config, `node_modules`) | Declare a lockfile with `--input` |
| The `.git` folder itself (`git describe`) | `--key "$(git describe)"` |
| A decision made from a file's size or date alone | `--strict-stat` |
| Flaky tests | Partly handled: see below |
| io_uring, `chroot`, 32-bit programs | Detected with eBPF: the unit is not remembered. Not seen with `strace` |
| macOS and Windows | Commands run untraced and are never skipped |

## Flaky tests

A test that sometimes passes is dangerous here: one lucky pass would be remembered and the test
skipped from then on. On `ai-running-coach` this caused the only wrong skip of
[the audit](findings.md). Three rules limit it:

- **Failures are remembered too**, with their footprint. They never allow a skip.
- **Two results on the same files mean flaky.** A pass where a failure still holds, or a failure
  where a pass still holds, marks the unit. A marked unit always runs for 14 days.
- **A pass right after a failure is on probation.** It has to pass once more before it can be
  skipped, so a real fix costs one extra run. Probation stays on the branch where the failure
  happened: a pull request that breaks a test does not make it pass twice on `main` and on every
  other pull request. A flaky mark is shared by all.

The second rule needs a run that Ichnos would have skipped, so keep a periodic full run with
`--no-skip`: it is what catches a flaky test that was remembered. What is left uncovered is a test
that passes twice in a row by luck while its files keep changing.

## Where the memory lives

Records are small JSON files, one per run, named after their content. Locally they sit in
`.ichnos/memo/`, which ignores itself so it never enters a commit.

To share them, `ichnos memo push` and `ichnos memo pull` use a ref on the project's own remote,
`refs/ichnos/memo`:

- It is in the project's git repository, so there is no extra service, no 7-day eviction and no
  branch-scoping, unlike the Actions cache.
- It is outside the history. No branch or tag points to it, clones do not download it, and it is
  one commit without parents, so each push replaces the last and the repository does not grow
  without bound.
- Two jobs publishing at once merge their records. The loser of a race loses nothing but a re-run.

Committing the memory to a branch was rejected. Measured on `ai-running-coach`, it is about 8 KB
per unit (17 MB for 2,215 records, before git compression) and most of it changes weekly.

### Trust

Whoever can write the memory can make CI skip a test, so writing it is as sensitive as pushing to
`main`.

- A record is only ever used if its footprint matches the files at hand. A stale or foreign record
  can cause a re-run, not a wrong skip. A forged record with an empty footprint could cause one.
- Set `ICHNOS_SIGNING_KEY` from a CI secret. Records are then signed, and unsigned or wrongly signed
  ones are ignored. Pull requests from forks cannot read secrets, so they can neither forge nor
  publish.
- A memory folder that contains files tracked by git is refused, so a pull request cannot commit one.
- Pulling takes only plain record files from the shared ref, never links or other paths.
- The code under test runs with the rights of Ichnos itself. It can hide from either tracer, or
  write records directly. That is no more than editing the tests: Ichnos guards against stale
  results, not against the author of the change.
- **Jobs that run your code need read access only.** With `publish: artifact` a job leaves its
  records in an artifact of the run, and a job with `collect: true`, which runs nothing else,
  publishes them. That job only takes records that are about the files it has checked out itself,
  refuses a pass that depends on no file, and signs what it takes. It still cannot know that the
  job which ran the command reported everything it read: nothing short of running it again can.
- **Who can open a pull request from a branch of the repository can already push to it**, the
  shared ref included. GitHub's rulesets protect branches and tags, not other refs. What can be
  protected is the signing key: keep it in an environment that only `main` may use. Pull
  requests then remember for themselves and for each other, unsigned, and `main` believes only
  what `main` signed. A pull request can be fooled by another one; `main` cannot.
- A job without the key cannot check signatures either: it believes every record.

## Commands

| Command | Purpose |
|---|---|
| `ichnos run --id NAME -- cmd` | Run one command unless its last passing run still holds |
| `ichnos batch units.json` | The same for many units in parallel, with a JSON report |
| `ichnos plan units.json` | Say which units, and which CI jobs, have nothing to do |
| `ichnos run --units units.json --id NAME` | Run one unit of that file |
| `ichnos watch start` / `stop --id JOB` | Remember what a whole job touched, by inode |
| `ichnos verdict` | In a gathering job: fail unless each job passed or was skipped as planned |
| `ichnos explain --id NAME -- cmd` | Say whether it would be skipped, and what changed |
| `ichnos estimate --commits N` | Replay git history to predict the saving |
| `ichnos estimate --pulls pulls.json --units units.json` | The same push by push for pull requests, job by job |
| `ichnos memo pull` / `push` | Share the memory through the git remote |
| `ichnos memo fresh DIR` / `take DIR` | Hand records from a job that cannot write to one that can |
| `ichnos doctor` | Check that tracing works on this machine |

## Not built yet

- Running the affected tests first when nothing can be skipped.
- A plan that hands a job the list of its units that changed, as a matrix.
- Anything for macOS.
