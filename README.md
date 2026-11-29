# Ichnos

*ἴχνος: a track, a footprint.*

Ichnos skips a CI command when nothing it read last time has changed. Nobody writes or maintains a
path filter: Ichnos watches which files a command opens, lists and looks for, and remembers that
set next to the passing result.

Status: early prototype, version 0.1.0. The safest mode is in service on four repositories; tracing is shown
to be correct on a real project, not yet a time saver everywhere.

**[Website](https://mmornati.github.io/ichnos/)** · **[Video, 80 seconds](https://mmornati.github.io/ichnos/videos/ichnos-explained/)** · **[Getting started](docs/getting-started.md)** · [How it works](docs/design.md) · [What was measured](docs/findings.md)

```bash
ichnos run --id unit-tests -- python -m unittest discover tests
```

The first run traces the command and records its footprint. Later runs execute it
again only if a file in that footprint changed, a folder it listed gained or lost an entry, or a
file it looked for and did not find now exists.

Tracing needs Linux, and one of two tracers:

- **eBPF**, through `bpftrace`, when Ichnos is root or `sudo` asks for no password. It adds almost
  nothing to the run time. GitHub's hosted runners have both.
- **`strace`** otherwise. It needs no privilege but roughly doubles the run time.

`ichnos doctor` says which one is used. `ICHNOS_TRACER=strace` or `ICHNOS_TRACER=ebpf` forces one.
Without either, and on macOS, the command simply runs and is never skipped.

## A whole test suite

```bash
ichnos units unittest tests > units.json
```

```bash
ichnos batch units.json
```

Only the classes whose footprint changed run again. `ichnos estimate` replays your git history to
predict the saving before you change any workflow, and `ichnos memo pull` / `push` share the
results between CI runs through a ref on your own git remote.

## In GitHub Actions

```yaml
permissions:
  contents: write   # to publish the shared memory, a ref outside your branches

steps:
  - uses: actions/checkout@v7
  - uses: mmornati/ichnos@v0
    with:
      signing-key: ${{ secrets.ICHNOS_SIGNING_KEY }}
      run: |
        ichnos run --id lint -- ruff check .
        ichnos run --id tests -- pytest
```

The action installs `strace` if it is missing, fetches what earlier runs remembered, runs the script and publishes
what this run learned. A run on `main` right after a merge then skips whatever the pull request
already ran on the same files.

Keep one scheduled workflow that passes `--no-skip`: it catches what tracing cannot see (the
network, tool versions) and flaky tests. Whoever can write the shared memory can make CI skip a
test: read [the trust section](docs/design.md#trust) before using this on a repository that takes
pull requests from people you do not know.

### Jobs that cannot be traced

A docker build, a browser test or a job made of several `uses:` steps cannot be wrapped in one
traced command. For those, Ichnos can still remember that *these exact files* already passed:

```yaml
- id: ichnos
  uses: mmornati/ichnos@v0
  with:
    seen: e2e
- if: steps.ichnos.outputs.seen != 'true'
  run: pnpm exec playwright test
```

and, in a job that runs once the others have passed:

```yaml
- uses: mmornati/ichnos@v0
  with:
    remember: e2e
```

This skips the run on `main` when a pull request already passed on the same files, and re-runs of
an unchanged commit. It needs no tracing, costs nothing at run time, and only the remembering job
needs write access. `ichnos run --whole-tree -- command` does the same for a single command.

### The run on `main` after a merge, without any shared memory

When a pull request was up to date with `main`, the push that follows its merge has exactly the
files the pull request was tested on. Ichnos can ask GitHub itself whether those jobs passed there:

```yaml
permissions:
  contents: read
  actions: read
  pull-requests: read

steps:
  - uses: actions/checkout@v7
  - id: ichnos
    if: github.event_name == 'push'
    uses: mmornati/ichnos@v0
    with:
      passed-in-pull-request: |
        Unit tests
        End-to-end
  - if: steps.ichnos.outputs.seen != 'true'
    run: pnpm test
```

Nothing is written anywhere, so there is no record to forge: this is the safest mode, and the one
to start with. A job that was skipped on the pull request does not count as passed.

## Versions

`mmornati/ichnos@v0` follows the latest 0.x release; `@v0.1.0` stays on one. Options and the
format of what is remembered may still change before 1.0. See [the changelog](CHANGELOG.md).
