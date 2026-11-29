"""Command line: `ichnos run`, `ichnos batch`, `ichnos plan`, `ichnos explain`, `ichnos doctor`."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__, strace
from .footprint import Footprint
from .runner import Outcome, run_unit, run_units, tracer
from .snapshot import Snapshot, git_root
from .store import Store, Unit


WHOLE = ["whole tree"]  # part of the unit's key: a traced result is never mixed with these


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--root", help="repository root (default: the git root of the current directory)")
    p.add_argument("--store", help="where the memory is kept (default: $ICHNOS_STORE or <root>/.ichnos/memo)")
    p.add_argument("--strict-stat", action="store_true",
                   help="treat a file that was only looked at (stat) as if its content had been read")
    p.add_argument("--no-skip", action="store_true", help="always run, and still remember the result")


def _setup(args) -> tuple[Path, Store]:
    root = Path(args.root).resolve() if args.root else git_root(Path.cwd())
    store = Path(args.store or os.environ.get("ICHNOS_STORE") or root / ".ichnos" / "memo").resolve()
    # A memory committed to the repository could be written by the very change under test.
    if store == root or root in store.parents:
        refuse = None
        nearest = next(d for d in (store, *store.parents) if d.is_dir())
        try:
            inside = git_root(nearest).resolve() != root  # a submodule: its history is not ours to check
            tracked = subprocess.run(["git", "-C", str(root), "ls-files", "--", str(store)], capture_output=True,
                                     check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            refuse = "git could not say whether it is tracked"
        else:
            if inside:
                refuse = "it sits in another git repository"
            elif tracked:
                refuse = "it holds files tracked by git, so a pull request could forge a passing result"
        if refuse:
            sys.exit(f"ichnos: refusing the memory at {store}: {refuse}. Keep it out of the commits, "
                     "or point --store outside the repository.")
    return root, Store(store)


def _units(path: str, keys: list[str], portable: bool) -> list[tuple[Unit, str]]:
    """The units of a file, each with the CI job it belongs to (by default, a job of the same name).

    A unit is {"id", "cmd"}, and optionally "keys", "inputs" and "job". A command given as one
    string is a shell script. A unit without a command is a whole job, watched by `ichnos watch`.
    """
    specs = json.loads(Path(path).read_text() if path != "-" else sys.stdin.read()) if path else []
    out = []
    for spec in specs:
        cmd = spec.get("cmd")
        if cmd is None:
            # No command: a whole job, watched from a step of its own (`ichnos watch`).
            from .watch import WATCHED
            out.append((Unit(spec["id"], [], keys + WATCHED, spec.get("inputs", []), portable),
                        str(spec.get("job", spec["id"]))))
            continue
        if isinstance(cmd, str):
            cmd = ["bash", "-eo", "pipefail", "-c", cmd]
        unit = Unit(spec["id"], cmd, spec.get("keys", []) + keys, spec.get("inputs", []), portable)
        out.append((unit, str(spec.get("job", spec["id"]))))
    return out


def _output(**values: str) -> None:
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            for name, value in values.items():
                out.write(f"{name}={value}\n")


def _say(outcome: Outcome) -> str:
    if outcome.status == "hit":
        return f"ichnos: skipped {outcome.id}: nothing it read has changed (saves {outcome.saved:.1f}s)"
    text = {"pass": "passed and remembered", "fail": f"failed (exit {outcome.code})",
            "untraced": "passed, not remembered: what it read could not be told for sure",
            "impure": "passed, not remembered",
            "probation": "passed, not remembered yet",
            "flaky": "passed, not remembered: flaky"}[outcome.status]
    why = f" [{'; '.join(outcome.why[:3])}]" if outcome.why else ""
    return f"ichnos: {outcome.id} {text} in {outcome.seconds:.1f}s{why}"


def cmd_run(args) -> int:
    if args.units:
        if args.command or not args.id or args.input:
            print("ichnos run: with --units, give --id and neither a command nor --input", file=sys.stderr)
            return 2
        found = [u for u, _ in _units(args.units, args.key, args.portable) if u.id == args.id]
        if not found:
            print(f"ichnos run: no unit named {args.id} in {args.units}", file=sys.stderr)
            return 2
        unit = found[0]
        unit.keys = unit.keys + WHOLE * args.whole_tree
    elif not args.command:
        print("ichnos run: no command given after --", file=sys.stderr)
        return 2
    else:
        unit = Unit(args.id or " ".join(args.command), args.command, args.key + WHOLE * args.whole_tree, args.input,
                    args.portable)
    root, store = _setup(args)
    if args.whole_tree:
        outcome = run_unit(unit, root, store, Snapshot.worktree(root), skip=not args.no_skip, whole_tree=True)
    else:
        outcome = run_units([unit], root, store, Snapshot.worktree(root), skip=not args.no_skip,
                            strict_stat=args.strict_stat)[0]
    print(_say(outcome), file=sys.stderr)
    return outcome.code


def _job(args, name: str) -> Unit:
    return Unit(name, [], args.key + WHOLE, [], args.portable)


def cmd_plan(args) -> int:
    """Says, before anything is installed or run, which units and which jobs have nothing to do."""
    root, store = _setup(args)
    snapshot = Snapshot.worktree(root)
    jobs: dict[str, bool] = {}
    run: list[str] = []
    rows, saved = [], 0.0
    watched = [{"id": name} for name in args.watched]
    if not args.units and not watched:
        print("ichnos plan: give a file of units, or --watched NAME", file=sys.stderr)
        return 2
    units = _units(args.units, args.key, args.portable)
    if watched:
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json") as extra:
            json.dump(watched, extra)
            extra.flush()
            units += _units(extra.name, args.key, args.portable)
    for unit, job in units:
        record, why = (None, ["skipping is off"]) if args.no_skip else store.find(unit, snapshot)
        hit = record is not None
        jobs[job] = jobs.get(job, True) and hit
        if hit:
            saved += record.get("seconds", 0.0)
            text = f"skip, nothing it read has changed (saves {record.get('seconds', 0.0):.0f}s)"
        else:
            run.append(unit.id)
            text = "run: " + ("; ".join(why[:3]) if why else "no passing run is remembered")
        rows.append((unit.id, job, text))
        print(f"ichnos: {unit.id}: {text}", file=sys.stderr)
    print(f"ichnos: {len(rows) - len(run)} of {len(rows)} units have nothing to do; jobs to skip: "
          f"{', '.join(sorted(j for j, skip in jobs.items() if skip)) or 'none'}", file=sys.stderr)
    _output(skip=json.dumps(jobs, sort_keys=True), run=json.dumps(run), all="true" if not run else "false",
            saved=str(round(saved)))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            out.write("### Ichnos plan\n\n| Unit | Job | Decision |\n|---|---|---|\n")
            out.writelines(f"| `{u}` | `{j}` | {t.replace('|', '/')} |\n" for u, j, t in rows)
    if args.json:
        print(json.dumps({"skip": jobs, "run": run}, indent=1, sort_keys=True))
    return 0


def cmd_watch(args) -> int:
    """A whole job, watched from one step to another: nothing is wrapped."""
    from . import watch
    from .runner import conclude

    root, store = _setup(args)
    if args.action == "start":
        started, how = watch.start(root, args.id)
        print(f"ichnos: watching {args.id} ({how})" if started else
              f"ichnos: {args.id} is not watched, so it will not be remembered: {how}", file=sys.stderr)
        if not started and os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning::Ichnos cannot watch {args.id} on this runner: {how}")
        return 0
    footprint, why, seconds, snapshot = watch.stop(root, args.id, strict_stat=args.strict_stat)
    if args.pull:
        # Only now: fetching the memory while the job was still watched would have counted as its doing.
        from . import memo
        memo.pull(root, store.path, args.pull)
    unit = Unit(args.id, [], args.key + watch.WATCHED, [], args.portable)
    outcome = conclude(unit, root, store, snapshot, 0, seconds, footprint, why, args.source)
    print(_say(outcome), file=sys.stderr)
    if footprint is not None and outcome.status == "pass":
        print(f"ichnos: {args.id} depends on {len(footprint.files)} files read, {len(footprint.exists)} paths "
              f"looked at and {len(footprint.listings)} folders", file=sys.stderr)
    return 0


def verdict(needs: dict) -> tuple[bool, list[str]]:
    """Whether every job a gathering job waits for passed, or was skipped for a reason Ichnos gave.

    `needs` is GitHub's own `toJSON(needs)`. A skipped job is accepted when a job it comes after
    said so: an output `skip` naming it (`ichnos plan`), or an output `seen` that is `true`.
    """
    allowed: dict[str, bool] = {}
    seen = False
    for job in needs.values():
        outputs = job.get("outputs") or {}
        if job.get("result") != "success":
            continue  # what a failed job said counts for nothing
        seen = seen or str(outputs.get("seen", "")).lower() == "true"
        try:
            said = json.loads(outputs.get("skip") or "{}")
        except ValueError:
            said = {}
        if isinstance(said, dict):
            allowed.update({name: value is True for name, value in said.items()})
    lines, good = [], True
    for name, job in sorted(needs.items()):
        result = job.get("result")
        if result == "success":
            lines.append(f"{name}: passed")
        elif result == "skipped" and (allowed.get(name) or seen):
            lines.append(f"{name}: skipped, as planned")
        else:
            good = False
            lines.append(f"{name}: {result}" + (", and nothing said it could be" if result == "skipped" else ""))
    return good and bool(needs), lines


def cmd_verdict(args) -> int:
    try:
        needs = json.loads(args.needs or os.environ.get("ICHNOS_NEEDS") or "")
        good, lines = verdict(needs)
    except (ValueError, AttributeError, TypeError):
        good, lines = False, ["could not read the jobs this one waits for: pass toJSON(needs)"]
    for line in lines:
        print(f"ichnos: {line}", file=sys.stderr)
    return 0 if good else 1


def cmd_seen(args) -> int:
    """For work that cannot be wrapped in one command, such as a CI job made of several steps."""
    root, store = _setup(args)
    snapshot = Snapshot.worktree(root)
    missing = [name for name in args.id if store.find(_job(args, name), snapshot)[0] is None]
    seen = not missing
    print("ichnos: these exact files already passed " + ", ".join(args.id) if seen else
          "ichnos: not yet passed on these exact files: " + ", ".join(missing), file=sys.stderr)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"seen={'true' if seen else 'false'}\n")
    return 0 if seen or args.quiet else 1


def cmd_passed(args) -> int:
    """Asks GitHub, not the memory: did the merged pull request pass these jobs on these files."""
    from . import checks
    root = Path(args.root).resolve() if args.root else git_root(Path.cwd())
    seen, why = checks.from_environment(root, args.job)
    print(f"ichnos: {'not repeated' if seen else 'to run'}: {why}", file=sys.stderr)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"seen={'true' if seen else 'false'}\n")
    return 0 if seen or args.quiet else 1


def cmd_remember(args) -> int:
    root, store = _setup(args)
    snapshot = Snapshot.worktree(root)
    for name in args.id:
        store.put(_job(args, name), Footprint(tree=snapshot.tree()), 0.0, args.source)
    print(f"ichnos: remembered that these exact files passed {', '.join(args.id)}", file=sys.stderr)
    return 0


def cmd_batch(args) -> int:
    root, store = _setup(args)
    units = [unit for unit, _ in _units(args.units, args.key, args.portable)]
    snapshot = Snapshot.worktree(root)
    jobs = args.jobs or os.cpu_count() or 1

    def say(outcome: Outcome) -> None:
        if outcome.status != "hit" or args.verbose:
            print(_say(outcome), file=sys.stderr)

    outcomes = run_units(units, root, store, snapshot, skip=not args.no_skip, strict_stat=args.strict_stat,
                         quiet=not args.verbose, jobs=jobs, report=say)
    count = lambda s: sum(o.status == s for o in outcomes)
    saved = sum(o.saved for o in outcomes)
    print(f"ichnos: {len(outcomes)} units: {count('hit')} skipped, {count('pass')} passed, {count('fail')} failed, "
          f"{sum(count(s) for s in ('untraced', 'impure', 'probation', 'flaky'))} not remembered; about {saved:.0f}s of work skipped", file=sys.stderr)
    if args.report:
        Path(args.report).write_text(json.dumps([o.to_json() for o in outcomes], indent=1))
    return 1 if count("fail") else 0


def cmd_explain(args) -> int:
    root, store = _setup(args)
    unit = Unit(args.id or " ".join(args.command), args.command, args.key, args.input, args.portable)
    if store.flaky(unit):
        print(f"{unit.id}: flaky. It gave two different results on the same files, so it always runs.")
        return 1
    records = [r for r in store.trusted(unit) if r.get("status", "pass") == "pass"]
    if not records:
        print(f"{unit.id}: no passing run is remembered for this exact command and keys")
        return 1
    snapshot = Snapshot.worktree(root)
    footprint = Footprint.from_json(records[0]["footprint"])
    changes = footprint.changes(snapshot)
    print(f"{unit.id}: {len(records)} remembered run(s). The newest depends on {len(footprint.files)} files read, "
          f"{len(footprint.exists)} paths looked at, {len(footprint.listings)} folders listed, "
          f"{len(footprint.absent)} paths that must stay absent.")
    if args.show:
        for kind in ("files", "exists", "listings"):
            for path in sorted(getattr(footprint, kind)):
                print(f"  {kind[:-1] if kind != 'exists' else 'exists'}\t{path or '.'}")
    print("It would be skipped now." if not changes else "It would run now, because:")
    for change in changes[:50]:
        print(f"  {change}")
    return 0


def cmd_units(args) -> int:
    from . import units

    root = Path(args.root).resolve() if args.root else git_root(Path.cwd())
    make = units.unittest_classes if args.runner == "unittest" else units.pytest_files
    print(json.dumps(make(root, args.folders or ["tests"]), indent=1))
    return 0


def cmd_estimate(args) -> int:
    from .estimate import newest_records, replay, replay_pulls

    root, store = _setup(args)
    records = newest_records(store.path)
    if not records:
        print("ichnos: the memory is empty. Run the units once under ichnos first.", file=sys.stderr)
        return 1
    jobs = {unit.id: job for unit, job in _units(args.units, [], False)} if args.units else None
    if args.pulls:
        pulls = json.loads(Path(args.pulls).read_text() if args.pulls != "-" else sys.stdin.read())
        result, what = replay_pulls(root, records, pulls, jobs, args.overhead), "pushes"
    else:
        result, what = replay(root, records, args.commits, args.rev, jobs, args.overhead), "commits"
    if args.json:
        print(json.dumps(result, indent=1))
        return 0
    if not result[what]:
        print("ichnos: not enough history to replay")
        return 1
    if args.pulls:
        print(f"Replayed {result['pushes']} pushes of {result['pull_requests']} pull requests against "
              f"{result['units']} remembered units ({result['seconds_per_full_run']}s of work per full run).")
        if result["pull_requests_not_fetched"]:
            print(f"{result['pull_requests_not_fetched']} pull requests were left out: their commits are not in "
                  "this clone (git fetch origin 'refs/pull/*/head:refs/pulls/*').")
    else:
        print(f"Replayed the last {result['commits']} commits of the main line against {result['units']} "
              f"remembered units ({result['seconds_per_full_run']}s of work per full run).")
    one = "push" if args.pulls else "commit"
    print(f"Work still run per {one}: {result['mean_share_run']:.0%} on average, "
          f"{result['median_share_run']:.0%} for the median {one}, {result['p90_share_run']:.0%} at the 90th "
          "percentile.")
    print(f"{result[what + '_running_nothing']} {what} would run nothing, "
          f"{result[what + '_running_90_percent_or_more']} would run 90% or more.")
    if args.overhead != 1.0:
        print(f"With what runs costing {args.overhead:g} times its time, traced: {result['net_share_saved']:.0%} "
              "of the work is saved." if result["net_share_saved"] > 0 else
              f"With what runs costing {args.overhead:g} times its time, traced: nothing is saved "
              f"({-result['net_share_saved']:.0%} more work).")
    for job, numbers in result.get("jobs", {}).items():
        print(f"  job {job} ({numbers['seconds']}s): not started for {numbers['skipped']} of {result[what]} {what}")
    print("This is an estimate: today's footprints are applied to past commits.")
    return 0


def cmd_memo(args) -> int:
    from . import memo

    root, store = _setup(args)
    if args.action in ("take", "fresh") and not args.folder:
        sys.exit(f"ichnos memo {args.action}: which folder?")
    if args.action == "fresh":
        print(f"ichnos: {memo.fresh(root, store.path, Path(args.folder))} new remembered runs left in {args.folder}")
    elif args.action == "take":
        taken = memo.take(Path(args.folder), store.path, store.signing_key, Snapshot.worktree(root))
        print(f"ichnos: {taken} remembered runs taken from {args.folder}")
    elif args.action == "pull":
        print(f"ichnos: {memo.pull(root, store.path, args.remote)} remembered runs fetched from {args.remote}")
    else:
        print(f"ichnos: {memo.push(root, store.path, args.remote)} remembered runs published to {args.remote}")
    return 0


def cmd_doctor(_args) -> int:
    from . import ebpf

    caps = strace.capabilities()
    print(f"ichnos {__version__}")
    usable, why = ebpf.works()
    print(f"eBPF usable (bpftrace as root): {'yes' if usable else 'no: ' + why}")
    print(f"strace usable: {'yes' if caps['available'] else 'no'}")
    print(f"  low-overhead mode (seccomp): {'yes' if caps['seccomp'] else 'no'}")
    print(f"  process names (copy tools are recognised): {'yes' if caps['comm'] else 'no'}")
    chosen = tracer()
    print(f"tracer in use: {chosen if chosen != 'none' else 'NONE: commands will run but nothing will be remembered'}")
    return 0 if chosen != "none" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ichnos", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def unit_args(p):
        p.add_argument("--id", help="a stable name for this unit (default: the command line)")
        p.add_argument("--key", action="append", default=[], help="anything else the result depends on "
                       "(a tool version, the runner image); repeatable")
        p.add_argument("--input", action="append", default=[], help="a file or glob to depend on even if the "
                       "command is not seen reading it; repeatable")
        p.add_argument("--portable", action="store_true", help="share results across operating systems")

    run = sub.add_parser("run", help="run a command unless its last passing run still holds")
    _common(run); unit_args(run)
    run.add_argument("--whole-tree", action="store_true", help="do not trace: skip only when every file of "
                     "the repository is the same (for commands tracing cannot follow, such as a docker build)")
    run.add_argument("--units", help="take the unit named by --id from this JSON file, the one `ichnos plan` reads")
    run.add_argument("command", nargs=argparse.REMAINDER)
    run.set_defaults(func=cmd_run)

    plan = sub.add_parser("plan", help="say which units of a JSON file, and which CI jobs, have nothing to do")
    _common(plan)
    plan.add_argument("units", nargs="?", help="JSON file of {id, cmd, job}, or - for stdin")
    plan.add_argument("--watched", action="append", default=[], help="name of a job watched with "
                      "`ichnos watch`, which needs no file; repeatable")
    plan.add_argument("--key", action="append", default=[])
    plan.add_argument("--portable", action="store_true")
    plan.add_argument("--json", action="store_true", help="print the answer as JSON")
    plan.set_defaults(func=cmd_plan)

    watching = sub.add_parser("watch", help="remember what a whole job read, between a first step and a last "
                              "one, containers and other people's actions included (needs eBPF)")
    watching.add_argument("action", choices=["start", "stop"])
    watching.add_argument("--id", required=True, help="name of the job")
    watching.add_argument("--key", action="append", default=[])
    watching.add_argument("--portable", action="store_true")
    watching.add_argument("--root")
    watching.add_argument("--store")
    watching.add_argument("--source", default="", help="where the result comes from, for the record")
    watching.add_argument("--strict-stat", action="store_true", help="for stop: treat every file that was only "
                          "looked at as if its content had been read")
    watching.add_argument("--pull", metavar="REMOTE", help="for stop: fetch the shared memory from this remote "
                          "once the watching has ended")
    watching.set_defaults(func=cmd_watch)

    gather = sub.add_parser("verdict", help="in a job that gathers the others: fail unless each one passed, "
                            "or was skipped because `ichnos plan` said so")
    gather.add_argument("--needs", help="GitHub's toJSON(needs) (default: $ICHNOS_NEEDS)")
    gather.set_defaults(func=cmd_verdict)

    for name, func, text in (("seen", cmd_seen, "say whether these exact files already passed a named job"),
                             ("remember", cmd_remember, "record that these exact files passed a named job")):
        job = sub.add_parser(name, help=text)
        job.add_argument("--id", action="append", required=True, help="name of the job; repeatable")
        job.add_argument("--key", action="append", default=[])
        job.add_argument("--portable", action="store_true")
        job.add_argument("--root")
        job.add_argument("--store")
        job.add_argument("--quiet", action="store_true", help="always exit 0 (seen): read the answer from "
                         "$GITHUB_OUTPUT")
        job.add_argument("--source", default="", help="where the result comes from, for the record")
        job.set_defaults(func=func)

    passed = sub.add_parser("passed-in-pull-request", help="in GitHub Actions: say whether the merged pull "
                            "request already passed these jobs on exactly these files")
    passed.add_argument("--job", action="append", required=True, help="name of a job as GitHub shows it; "
                        "also stands for its matrix; repeatable")
    passed.add_argument("--root")
    passed.add_argument("--quiet", action="store_true", help="always exit 0: read the answer from $GITHUB_OUTPUT")
    passed.set_defaults(func=cmd_passed)

    batch = sub.add_parser("batch", help="run many units from a JSON list of {id, cmd}")
    _common(batch)
    batch.add_argument("units", help="JSON file, or - for stdin")
    batch.add_argument("--jobs", type=int, default=0)
    batch.add_argument("--key", action="append", default=[])
    batch.add_argument("--portable", action="store_true")
    batch.add_argument("--report", help="write the outcome of every unit to this JSON file")
    batch.add_argument("--verbose", action="store_true", help="show the output of the commands")
    batch.set_defaults(func=cmd_batch)

    explain = sub.add_parser("explain", help="say whether a unit would be skipped, and why not")
    _common(explain); unit_args(explain)
    explain.add_argument("--show", action="store_true", help="list everything it depends on")
    explain.add_argument("command", nargs=argparse.REMAINDER)
    explain.set_defaults(func=cmd_explain)

    units = sub.add_parser("units", help="split a test suite into units, as JSON for `ichnos batch`")
    units.add_argument("runner", choices=["unittest", "pytest"])
    units.add_argument("folders", nargs="*")
    units.add_argument("--root")
    units.set_defaults(func=cmd_units)

    estimate = sub.add_parser("estimate", help="replay git history to say how much would have been skipped")
    estimate.add_argument("--commits", type=int, default=100)
    estimate.add_argument("--rev", default="HEAD")
    estimate.add_argument("--json", action="store_true")
    estimate.add_argument("--units", help="the JSON file `ichnos plan` reads: also say how often each job "
                          "would not have started")
    estimate.add_argument("--pulls", help="replay the pushes of pull requests instead of the main line: a JSON "
                          "file from `gh pr list --state merged --json number,headRefOid,baseRefOid`, or -")
    estimate.add_argument("--overhead", type=float, default=1.0, help="how much longer a traced run takes "
                          "(1.3 with eBPF, 2 with strace), to say what is saved once that is paid")
    estimate.add_argument("--root")
    estimate.add_argument("--store")
    estimate.set_defaults(func=cmd_estimate)

    memo = sub.add_parser("memo", help="share the memory through the git remote (refs/ichnos/memo); take adds the records of a folder")
    memo.add_argument("action", choices=["pull", "push", "fresh", "take"])
    memo.add_argument("folder", nargs="?", help="for fresh: where to leave the records the remote does not have; for take: such a folder")
    memo.add_argument("--remote", default="origin")
    memo.add_argument("--root")
    memo.add_argument("--store")
    memo.set_defaults(func=cmd_memo)

    doctor = sub.add_parser("doctor", help="check that tracing works on this machine")
    doctor.set_defaults(func=cmd_doctor)

    args = parser.parse_args(argv)
    if getattr(args, "command", None) and args.command[0] == "--":
        args.command = args.command[1:]
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
