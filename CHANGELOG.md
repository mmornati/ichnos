# Changelog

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
