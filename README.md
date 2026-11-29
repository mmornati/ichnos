# Ichnos

*ἴχνος: a track, a footprint.*

Ichnos skips a CI command when nothing it read last time has changed. Nobody writes or maintains a
path filter: Ichnos watches which files a command opens, lists and looks for, and remembers that
set next to the passing result.

Status: early prototype. See [the design notes](docs/design.md).

```bash
ichnos run --id unit-tests -- python -m unittest discover tests
```

The first run executes the command under `strace` and records its footprint. Later runs execute it
again only if a file in that footprint changed, a folder it listed gained or lost an entry, or a
file it looked for and did not find now exists.

Tracing needs Linux with `strace`. Elsewhere the command simply runs.
