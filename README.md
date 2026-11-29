# Ichnos

*ἴχνος: a track, a footprint.*

Ichnos skips a CI command when nothing it read last time has changed. Nobody writes or maintains a
path filter: Ichnos watches which files a command opens, lists and looks for, and remembers that
set next to the passing result.

Status: early prototype, version 0.2.0. The safest mode is in service on four repositories. Tracing
is shown to be correct on a real project; whether it saves time depends on the repository, and
[what was measured](docs/findings.md) says how to tell.

**[Website](https://mmornati.github.io/ichnos/)** · **[Video, 105 seconds](https://mmornati.github.io/ichnos/videos/ichnos-explained/)** · **[Getting started](docs/getting-started.md)** · **[On pull requests](docs/pull-requests.md)** · [How it works](docs/design.md) · [What was measured](docs/findings.md)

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

### Whole jobs, on pull requests too

`ichnos run` skips a command once its job has started. To skip the job itself, a first job asks
which ones have nothing to do, and the others test its answer:

```yaml
jobs:
  plan:
    runs-on: ubuntu-latest
    outputs:
      skip: ${{ steps.ichnos.outputs.skip }}
    steps:
      - uses: actions/checkout@v7
      - id: ichnos
        uses: mmornati/ichnos@v0
        with:
          plan: .github/ichnos.json   # [{"id": "docs", "cmd": "pip install -r requirements-docs.txt && mkdocs build"}]
          plan-watched: lint

  docs:   # one command: traced
    needs: plan
    if: fromJSON(needs.plan.outputs.skip).docs != true
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: mmornati/ichnos@v0
        with:
          run: ichnos run --units .github/ichnos.json --id docs

  lint:   # several steps, other people's actions, containers: watched as a whole
    needs: plan
    if: fromJSON(needs.plan.outputs.skip).lint != true
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: mmornati/ichnos@v0
        with:
          watch-start: lint
      - run: npm ci
      - run: npm run lint
      - uses: mmornati/ichnos@v0
        with:
          watch-stop: lint
```

A pull request that edits a page of documentation then starts neither the tests nor the linter,
and one that edits the code does not build the documentation, without a path filter. Which jobs
Ichnos decides for is up to you: the others are left alone.
[The guide](docs/pull-requests.md) has the full workflow, with jobs that only need read access and
a single check to require.

### Jobs that cannot be followed at all

Where eBPF is not available, a docker build, a browser test or a job made of several `uses:`
steps can still be remembered as *these exact files* having passed:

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

`mmornati/ichnos@v0` follows the latest 0.x release; `@v0.2.0` stays on one. Options and the
format of what is remembered may still change before 1.0. See [the changelog](CHANGELOG.md).
