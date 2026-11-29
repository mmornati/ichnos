# Ichnos

*ἴχνος: a track, a footprint.*

Ichnos skips CI work whose inputs did not change. Nobody writes or maintains a path filter: it
looks at what your commands actually read.

> A command that passed is not run again while everything it read is unchanged.

It is an early prototype. Start with the part that is in service today, then read what was
measured before trusting the rest.

| If you want to... | Read |
|---|---|
| Stop repeating on `main` what a pull request just passed | [Getting started](getting-started.md) |
| See it explained in a minute and a half | [The video](video.md) |
| Understand footprints, the tracers and the trust model | [How it works](design.md) |
| Know what was measured, and how | [What was measured](findings.md) |

## Three ways to use it, safest first

1. **Ask GitHub what the pull request passed.** Nothing is stored and no write access is needed.
   In service on four repositories.
2. **Remember that these exact files passed a job**, for docker builds and browser tests that
   cannot be followed file by file.
3. **Trace every command** and skip it while nothing it read has changed. Experimental: shown to
   be correct on a real project, not yet a time saver everywhere.

## What it is not

- Not a build system. It wraps the commands you already run.
- Not a cache of outputs. It remembers that something passed, not what it produced.
- Not for macOS or Windows runners: commands run there and are never skipped.
