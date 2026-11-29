# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Static HTML and CSS for the landing page in `website/`, MkDocs Material for the documentation
under `/docs/`, a canvas video in `website/videos/`, published on GitHub Pages. Chosen by the
author on 2026-11-29: the same structure as his project Graft.

## Users

Open-source maintainers who run their own GitHub Actions CI, often alone, on several
repositories. They wrote their path filters by hand, know they go stale, and wait for a run on
`main` that repeats what the pull request just passed. They read code and measurements, not
enterprise copy. Confirmed by the author as the primary audience.

## Product Purpose

Ichnos stops CI from repeating work whose inputs did not change, without anyone maintaining a list
of paths. Success is a maintainer adding a few lines to a workflow and seeing jobs skipped that
would have repeated a passing run, with no test ever skipped wrongly.

## Positioning

Ichnos decides from what a command actually read, not from a hand-written filter or a diff: a
command that passed is not run again while everything it read is unchanged. It says what it has
measured and what it has not. The proven gain comes first; tracing every test is presented as
experimental. Confirmed by the author.

## Operating Context

GitHub Actions workflows on Linux runners, a terminal, a pull request and the run on `main` that
follows its merge. Three ways to use it, from safest to most ambitious:

1. Ask GitHub whether the merged pull request already passed the same jobs on the same files.
   Nothing is stored, no write access.
2. Remember that these exact files passed a job, for what cannot be traced (docker builds,
   browser tests).
3. Trace each command and skip it while nothing it read has changed. Two tracers: eBPF through
   `bpftrace`, and `strace`.

## Capabilities and Constraints

- Linux only for tracing. On macOS and Windows commands run and are never skipped.
- Python standard library only, MIT licence, distributed as `ichnos-ci`, used as a GitHub Action.
- Early prototype. The first mode is in service on four repositories of the author. Tracing is
  validated for correctness, not yet for saving waiting time.
- Vocabulary: footprint (what a command read), unit (one thing that can be skipped), memory
  (the remembered results), tracer.
- Versions: `v0.1.0` is the first release. The tag `v0` follows the latest 0.x and is what the
  examples use. The interface is not stable before 1.0.

## Brand Commitments

- Name: Ichnos, from the Greek ἴχνος, a track or footprint. The author's projects carry Greek
  names.
- Voice: plain, direct, measured. Every figure comes with how it was obtained. Limits are stated
  as plainly as results.
- English only.

## Evidence on Hand

All in `docs/findings.md`, measured on 2026-11-29:

- 8,126 skipped tests of `ai-running-coach` run again over 12 merges: none would have failed,
  none read anything else.
- The run on `main` after a merge, in four repositories: 17 s instead of 6.0 min (`graft`), 18 s
  instead of 3 to 11 min (`ai-running-coach`), 3.7 min instead of 5.9 (`ai-nutrition-coach`).
- Replayed on the last 40 commits of `main`: 11 to 30 of them would not have repeated their tests,
  depending on the repository.
- eBPF and `strace` give the same footprint for 1,131 of 1,132 test classes; in the other one
  eBPF is the accurate one.
- Tracing costs: `strace` about 2.1× the run time, eBPF 1.2× to 1.4× on a noisy machine.

Not on hand, and not to be invented: users other than the author, testimonials, stars, a
benchmark on other people's projects, a logo.

## Product Principles

1. Never a wrong skip: when in doubt, run.
2. Say why: every skip and every refusal to skip gives its reason.
3. Nothing to maintain: no path list, no dependency map.
4. Measured before claimed: no figure without its conditions.
5. The safest mode first: the one that stores nothing and needs no write access.

## Accessibility & Inclusion

WCAG 2.2 AA for the site. The video has subtitles and its controls work from the keyboard.
