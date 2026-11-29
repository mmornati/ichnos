# Changelog

## 0.2.0 (2026-11-29)

Whole jobs can now be skipped before they start, on pull requests as on `main`, without a path
filter. Still an early prototype: read [what was measured](docs/findings.md#on-pull-requests)
to know when it pays.

### Deciding before a job starts

- **`ichnos plan`** and the action's `plan` input: a first job says, for each job, whether
  everything it depends on is unchanged. The others test its `skip` output in their `if`.
- **`ichnos run --units FILE --id NAME`** runs one unit of the file the plan reads.
- **`ichnos verdict`** and the `needs` input: one check to require, which accepts a skipped job
  only when the plan said so.
- In GitHub Actions, the workflow file is part of every footprint.

### Whole jobs, watched by inode

- **`ichnos watch start` / `stop`** and the `watch-start`, `watch-stop` and `plan-watched`
  inputs: a job made of several steps, of other people's actions or of containers is followed
  from the outside. eBPF probes on the kernel's file hooks record which inodes any process
  touched. Nothing is wrapped, and a container that mounts the repository elsewhere is seen.
- Coarser than a traced command: a folder that was walked through is depended on for its list of
  entries.

### Safer by default

- **`publish: artifact` and `collect: true`**: the jobs that run your code need read access
  only. One job that runs nothing else checks, signs and publishes what they remembered.
- **Probation is per branch**: a pull request that breaks a test no longer makes it pass twice
  everywhere else.
- An Ichnos traced by another one is remembered: a failed `chdir` is no longer a doubt.

### Measuring before adopting

- **`ichnos estimate --pulls`** replays every push of past pull requests; `--units` says how
  often each job would not have started; `--overhead` takes the cost of tracing off the saving.
- `validation/filter_vs_footprint.py` compares a hand-written `paths:` filter with a footprint.

### Changed

- This repository's documentation workflow has no path filter any more.

## 0.1.0 (2026-11-29)

The first release. An early prototype: read [what was measured](docs/findings.md) before
relying on it.

### Three ways to skip work

- **`passed-in-pull-request`**: asks GitHub whether the merged pull request already passed the
  named jobs on the same git tree. Stores nothing, needs no write access.
- **`seen` / `remember`** and `ichnos run --whole-tree`: remember that these exact files passed a
  job, for docker builds and browser tests.
- **`ichnos run` / `ichnos batch`**: trace a command, record what it read, and skip it while
  nothing it read has changed.

### Tracing

- Two tracers: eBPF through `bpftrace` (about 1.3× the run time), and `strace` (1.8× to 2×).
- Footprints hold files read, paths looked at, folders listed and paths looked for and absent.
  Copies to a sandbox are followed back to the originals.
- A run that changes a file it read is not remembered. A flaky test is caught and never skipped;
  a pass right after a failure has to be repeated.
- With eBPF, a unit that uses io_uring, `chroot` or a 32-bit program is not remembered.

### Around it

- `ichnos explain`, `ichnos estimate`, `ichnos units`, `ichnos doctor`.
- Shared memory in `refs/ichnos/memo` of the project's own repository, with optional signing.
- A GitHub Action, a website, a guide and an explainer video.

### Known limits

- Linux only for tracing. Tool versions, the network and the clock are not seen.
- Measured on the author's repositories only.
- On tightly coupled code most tests still run, with the cost of tracing on top.
