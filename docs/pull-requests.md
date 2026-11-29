# Skipping jobs on pull requests

A pull request that only edits a page of documentation does not need the tests, and one that only
touches the code does not need the documentation to be built again. Path filters say so by hand.
Here nothing is declared: each job is remembered with what it read, and a first job, the *plan*,
says which ones have nothing to do before any of them starts.

It works on every event, not only pull requests. This page is about them because that is where
the waiting is.

!!! warning "Experimental"
    Read [what was measured](findings.md#on-pull-requests) first. A job that runs is slower than
    before, because it is traced or watched: on a repository where most changes touch most jobs,
    this costs more than it saves. `ichnos estimate` says which case you are in.

## Two ways to say what a job is

| | A unit with a command | A watched job |
|---|---|---|
| For | a job that comes down to one command, installation included | any job: several steps, other people's actions, containers |
| You write | the command, once, in a JSON file | two steps, one at each end of the job |
| How it is followed | every file access of the command and its children | every file the kernel touches for anyone, by inode |
| What it depends on | files read, paths looked at, folders listed, paths found absent | files read, paths looked at, and every folder walked through, for its list of entries |
| Needs | eBPF or `strace` | eBPF: bpftrace as root, as on GitHub's hosted Linux runners |
| Cost when the job runs | 1.3× with eBPF, 2× with `strace` | see [the measurements](findings.md#on-pull-requests) |

Both can be used in one workflow, and a job can be left alone: Ichnos only decides for the jobs
you give it.

## The workflow

```yaml
permissions:
  contents: read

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
          plan: .github/ichnos.json   # the units with a command
          plan-watched: lint          # the watched jobs

  docs:                                # one command: a unit
    needs: plan
    if: fromJSON(needs.plan.outputs.skip).docs != true
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: mmornati/ichnos@v0
        with:
          publish: artifact
          run: ichnos run --units .github/ichnos.json --id docs

  lint:                                # several steps: watched
    needs: plan
    if: fromJSON(needs.plan.outputs.skip).lint != true
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: mmornati/ichnos@v0
        with:
          watch-start: lint
      - run: npm ci
      - run: npm run lint
      - uses: mmornati/ichnos@v0
        with:
          watch-stop: lint
          publish: artifact

  memory:                              # the only job that can write
    if: always()
    needs: [docs, lint]
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@v7
      - uses: mmornati/ichnos@v0
        with:
          collect: true
          signing-key: ${{ secrets.ICHNOS_SIGNING_KEY }}

  ci-ok:                               # the one check to require
    if: always()
    needs: [plan, docs, lint]
    runs-on: ubuntu-latest
    steps:
      - uses: mmornati/ichnos@v0
        with:
          needs: ${{ toJSON(needs) }}
```

and `.github/ichnos.json`:

```json
[
  {"id": "docs", "cmd": "pip install -r requirements-docs.txt && mkdocs build --strict"}
]
```

A unit belongs to the job of the same name, or to the one its `"job"` names. A job is skipped
when every one of its units has nothing to do.

## What each part is for

**The plan** fetches the shared memory and compares each remembered footprint with the files at
hand. It installs and runs nothing: five to nine seconds on a hosted runner, a job's start
included. Its log and the run's summary say, for each unit, why it runs:

```text
ichnos: lint: skip, nothing it read has changed (saves 93s)
ichnos: tests: run: custom_components/csnet_home/api.py changed
ichnos: 1 of 2 units have nothing to do; jobs to skip: lint
```

**Put the installation in the unit.** The file that lists the dependencies is then read while
Ichnos is looking, and editing it runs the unit again. Installed in an earlier step, the
dependencies could change without the unit noticing. A watched job has this for free.

**The workflow file is always an input.** No command reads it, yet it sets the tools and their
versions: in GitHub Actions it is added to every footprint.

**`publish: artifact` and the `memory` job** keep the write token away from your code. The jobs
that run it have read access; they leave their records in an artifact of the run, and the
`memory` job, which runs none of your code, checks them against its own checkout, signs them and
publishes them. Nothing is published for a pull request from a fork.

**`ci-ok`** is what to require in branch protection. GitHub counts a skipped job as passed,
whatever the reason. This job fails unless each job it waits for passed, or was skipped because
the plan said so.

## What you decide

- **Which jobs.** Start with the slow ones that most changes do not touch. A job that reads
  nearly every file gains nothing and pays for being followed.
- **A job that must also happen on `main`**, such as a deployment: give it another identity
  there, with `key: deploy` in the plan and `--key deploy` in the run. What passed on the pull
  request without deploying is then not taken for it.
- **What tracing cannot see**: a tool version, a remote service, today's date. Pass versions
  with `key`, and keep a scheduled run that skips nothing: add `github.event_name == 'schedule' ||`
  to each job's `if`, and `--no-skip` to `ichnos run`.
- **Who may write the memory.** With the signing key in an environment only `main` can use, pull
  requests remember for themselves and for each other, and `main` believes only what `main`
  signed. See [trust](design.md#trust).

## Before adopting it

Run the jobs once under Ichnos on your machine or in a branch, then replay your own history:

```bash
gh pr list --state merged --limit 50 --json number,headRefOid,baseRefOid > pulls.json
git fetch origin 'refs/pull/*/head:refs/pulls/*'
ichnos estimate --pulls pulls.json --units .github/ichnos.json --overhead 1.3
```

It replays every push of every pull request and says how often each job would not have started,
and what is left of the saving once the runs that remain cost 1.3 times their time.

## Limits of a watched job

- Linux with eBPF only. Elsewhere the job runs and is not remembered.
- Adding a file to a folder the job walked through runs it again, even if it would never have
  read that file. The root of the repository is such a folder for nearly every job.
- A job that changes or rewrites files git tracks is not remembered: formatters that fix in
  place, a second checkout.
- The steps before `watch-start` and after `watch-stop` are not seen, and neither is what an
  action does when the job ends.
- What other processes of the runner do in the meantime counts as the job's.
