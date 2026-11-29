# Ichnos

*ἴχνος: a track, a footprint.*

Ichnos skips a CI command when nothing it read last time has changed. Nobody writes or maintains a
path filter: Ichnos watches which files a command opens, lists and looks for, and remembers that
set next to the passing result.

Status: early prototype, validated on two repositories in a container, not yet on a hosted runner.
See [the design](docs/design.md) and [what was measured](docs/findings.md).

```bash
ichnos run --id unit-tests -- python -m unittest discover tests
```

The first run executes the command under `strace` and records its footprint. Later runs execute it
again only if a file in that footprint changed, a folder it listed gained or lost an entry, or a
file it looked for and did not find now exists.

Tracing needs Linux with `strace`. Elsewhere the command simply runs.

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
