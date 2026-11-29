"""`ichnos plan` and `ichnos verdict`: deciding before a job starts, and judging the jobs afterwards."""

import json
import os
import subprocess
import sys
import unittest

from ichnos.cli import verdict

from test_integration import SRC, Case, git


def needs(**jobs):
    return {name: {"result": result, "outputs": outputs} for name, (result, outputs) in jobs.items()}


class TestVerdict(unittest.TestCase):
    PLAN = ("success", {"skip": json.dumps({"docs": True, "tests": False})})

    def test_a_job_that_passed_and_one_skipped_as_planned(self):
        good, lines = verdict(needs(plan=self.PLAN, tests=("success", {}), docs=("skipped", {})))
        self.assertTrue(good, lines)

    def test_a_job_skipped_without_the_plan_saying_so(self):
        good, lines = verdict(needs(plan=self.PLAN, tests=("skipped", {}), docs=("skipped", {})))
        self.assertFalse(good)
        self.assertIn("tests: skipped, and nothing said it could be", lines)

    def test_a_failed_or_cancelled_job(self):
        for result in ("failure", "cancelled"):
            self.assertFalse(verdict(needs(plan=self.PLAN, tests=(result, {}), docs=("skipped", {})))[0])

    def test_a_plan_that_failed_allows_nothing(self):
        failed = ("failure", self.PLAN[1])
        self.assertFalse(verdict(needs(plan=failed, tests=("skipped", {}), docs=("skipped", {})))[0])

    def test_seen_allows_every_skip(self):
        self.assertTrue(verdict(needs(changes=("success", {"seen": "true"}), tests=("skipped", {})))[0])
        self.assertFalse(verdict(needs(changes=("success", {"seen": "false"}), tests=("skipped", {})))[0])

    def test_nothing_to_judge_is_not_a_pass(self):
        self.assertFalse(verdict({})[0])
        self.assertFalse(verdict(needs(plan=("success", {"skip": "not json"}), docs=("skipped", {})))[0])


class TestPlan(Case):
    def setUp(self):
        super().setUp()
        self.write("units.json", json.dumps([
            # -I -S: on some systems Python otherwise lists the current folder when it starts.
            {"id": "a", "cmd": [sys.executable, "-I", "-S", "-c", "open('data/a.txt').read()"], "job": "tests"},
            {"id": "b", "cmd": "cat data/b.txt > /dev/null", "job": "tests"},
            {"id": "docs", "cmd": "cat other/c.txt > /dev/null"},
        ]))
        self.env = dict(os.environ, PYTHONPATH=SRC)
        self.env.pop("GITHUB_OUTPUT", None)
        self.env.pop("GITHUB_STEP_SUMMARY", None)

    def ichnos(self, *args, **env):
        return subprocess.run([sys.executable, "-m", "ichnos", *args], cwd=self.root, env=dict(self.env, **env),
                              capture_output=True, text=True)

    def plan(self, *args, **env):
        return json.loads(self.ichnos("plan", "units.json", "--json", *args, **env).stdout)

    def run_all(self, **env):
        for name in ("a", "b", "docs"):
            self.assertEqual(self.ichnos("run", "--units", "units.json", "--id", name, **env).returncode, 0)

    def test_a_job_is_skipped_once_all_its_units_hold(self):
        self.assertEqual(self.plan(), {"skip": {"tests": False, "docs": False}, "run": ["a", "b", "docs"]})
        self.assertEqual(self.ichnos("run", "--units", "units.json", "--id", "a").returncode, 0)
        self.assertEqual(self.plan()["skip"], {"tests": False, "docs": False})  # b has not passed yet
        self.run_all()
        self.assertEqual(self.plan(), {"skip": {"tests": True, "docs": True}, "run": []})
        self.write("data/b.txt", "edited")
        self.assertEqual(self.plan(), {"skip": {"tests": False, "docs": True}, "run": ["b"]})
        self.write("README.md", "read by nothing")
        self.assertEqual(self.plan()["skip"], {"tests": False, "docs": True})
        self.assertEqual(self.plan("--no-skip")["skip"], {"tests": False, "docs": False})

    def test_a_key_given_to_the_plan_must_be_given_to_the_run(self):
        self.run_all()
        self.assertEqual(self.plan("--key", "deploy")["run"], ["a", "b", "docs"])
        self.assertEqual(self.ichnos("run", "--units", "units.json", "--id", "docs", "--key", "deploy").returncode, 0)
        self.assertEqual(self.plan("--key", "deploy")["run"], ["a", "b"])

    def test_the_outputs_for_github(self):
        out = self.root.parent / "output"
        self.ichnos("plan", "units.json", GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(self.root.parent / "s"))
        lines = dict(line.split("=", 1) for line in out.read_text().splitlines())
        self.assertEqual(json.loads(lines["skip"]), {"tests": False, "docs": False})
        self.assertEqual(lines["all"], "false")
        self.assertIn("| `docs` | `docs` | run", (self.root.parent / "s").read_text())

    def test_the_workflow_file_is_an_input_nobody_reads(self):
        self.write(".github/workflows/ci.yml", "on: push\n")
        ref = {"GITHUB_WORKFLOW_REF": "me/repo/.github/workflows/ci.yml@refs/heads/main"}
        self.run_all(**ref)
        self.assertEqual(self.plan(**ref)["run"], [])
        self.write(".github/workflows/ci.yml", "on: [push, pull_request]\n")
        self.assertEqual(self.plan(**ref)["run"], ["a", "b", "docs"])
        self.run_all(ICHNOS_WORKFLOW_INPUT="0", **ref)
        self.write(".github/workflows/ci.yml", "on: push\n")
        self.assertEqual(self.plan(**ref)["run"], [])

    def test_estimate_says_how_often_each_job_would_not_have_started(self):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "units")
        self.run_all()
        base = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
        for path in ("README.md", "data/b.txt", "NOTES.md"):  # a pull request of three pushes
            self.write(path, "changed")
            git(self.root, "add", "-A")
            git(self.root, "commit", "-qm", path)
        head = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
        main = json.loads(self.ichnos("estimate", "--json", "--units", "units.json", "--commits", "3").stdout)
        self.assertEqual(main["commits"], 3)
        self.assertEqual(main["jobs"]["docs"]["skipped"], 3)
        self.assertEqual(main["jobs"]["tests"]["skipped"], 2)  # only data/b.txt is read by a unit of it
        pulls = json.dumps([{"number": 1, "headRefOid": head, "baseRefOid": base},
                            {"number": 2, "headRefOid": "0" * 40, "baseRefOid": base}])
        self.write("pulls.json", pulls)
        got = json.loads(self.ichnos("estimate", "--json", "--units", "units.json", "--pulls", "pulls.json",
                                     "--overhead", "2").stdout)
        self.assertEqual((got["pushes"], got["pull_requests"], got["pull_requests_not_fetched"]), (3, 1, 1))
        self.assertEqual(got["jobs"]["tests"], {"started": 1, "skipped": 2, "seconds": got["jobs"]["tests"]["seconds"]})
        self.assertEqual(got["pushes_running_nothing"], 2)
        self.assertIn("job tests", self.ichnos("estimate", "--units", "units.json", "--pulls", "pulls.json").stdout)

    def test_verdict_from_the_command_line(self):
        good = json.dumps(needs(plan=TestVerdict.PLAN, tests=("success", {}), docs=("skipped", {})))
        self.assertEqual(self.ichnos("verdict", "--needs", good).returncode, 0)
        self.assertEqual(self.ichnos("verdict", ICHNOS_NEEDS=good.replace("success", "failure")).returncode, 1)
        self.assertEqual(self.ichnos("verdict", "--needs", "").returncode, 1)


if __name__ == "__main__":
    unittest.main()
