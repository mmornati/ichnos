import subprocess
import tempfile
import unittest
from pathlib import Path

from ichnos.checks import covered, passed_in_pull_request


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class TestCovered(unittest.TestCase):
    JOBS = [{"name": "Unit tests", "conclusion": "success"}, {"name": "e2e (chromium)", "conclusion": "success"},
            {"name": "e2e (webkit)", "conclusion": "success"}, {"name": "Build", "conclusion": "skipped"}]

    def test_a_name_stands_for_every_job_of_its_matrix(self):
        self.assertEqual(covered(["Unit tests", "e2e"], self.JOBS), [])

    def test_a_skipped_a_failed_or_an_unknown_job_is_not_covered(self):
        self.assertEqual(covered(["Build", "Lint", "Unit"], self.JOBS), ["Build", "Lint", "Unit"])
        jobs = self.JOBS[:2] + [{"name": "e2e (webkit)", "conclusion": "failure"}]
        self.assertEqual(covered(["e2e"], jobs), ["e2e"])


class TestPullRequest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        git(self.root, "init", "-q")
        (self.root / "a.txt").write_text("a")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "one")
        self.sha = git(self.root, "rev-parse", "HEAD")
        self.tree = git(self.root, "rev-parse", "HEAD^{tree}")
        self.jobs = [{"name": "Unit tests", "conclusion": "success"}]
        self.head_tree = self.tree
        self.run = {"id": 7, "path": ".github/workflows/ci.yml", "head_sha": "h" * 40, "html_url": "url"}

    def tearDown(self):
        self.tmp.cleanup()

    def get(self, _api, path, _token):
        if path.endswith("/pulls"):
            return [{"number": 5, "merge_commit_sha": self.sha, "merged_at": "now", "head": {"sha": "h" * 40}}]
        if "/git/commits/" in path:
            return {"tree": {"sha": self.head_tree}}
        if path.endswith("/jobs?filter=latest&per_page=100"):
            return {"total_count": len(self.jobs), "jobs": self.jobs}
        self.assertIn("event=pull_request", path)
        self.assertIn("status=success", path)
        return {"workflow_runs": [self.run]}

    def ask(self, get=None):
        return passed_in_pull_request(self.root, ["Unit tests"], repo="o/r", sha=self.sha,
                                      workflow=".github/workflows/ci.yml", token="", get=get or self.get)[0]

    def test_seen_when_the_pull_request_passed_on_the_same_files(self):
        self.assertTrue(self.ask())

    def test_not_seen_when_the_pull_request_had_other_files(self):
        self.head_tree = "0" * 40
        self.assertFalse(self.ask())

    def test_not_seen_when_the_job_was_skipped_there(self):
        self.jobs = [{"name": "Unit tests", "conclusion": "skipped"}]
        self.assertFalse(self.ask())

    def test_not_seen_when_the_run_is_of_another_workflow(self):
        self.run["path"] = ".github/workflows/other.yml"
        self.assertFalse(self.ask())

    def test_not_seen_when_github_cannot_be_asked(self):
        def broken(*_):
            raise OSError("no network")
        self.assertFalse(self.ask(broken))

    def test_not_seen_for_a_commit_pushed_without_a_pull_request(self):
        self.assertFalse(self.ask(lambda _a, path, _t: [] if path.endswith("/pulls") else self.get(_a, path, _t)))
