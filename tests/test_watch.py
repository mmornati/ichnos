"""`ichnos watch`: a whole job, watched by inode from a first step to a last one. Needs eBPF."""

import json
import os
import shutil
import subprocess
import sys
import unittest

from ichnos import ebpf

from test_integration import SRC, Case, git


def docker() -> bool:
    try:
        return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True,
                                                               timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(ebpf.available(), "bpftrace as root is not available here")
class TestWatch(Case):
    def setUp(self):
        super().setUp()
        self.write("docs/guide.md", "guide")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "two")
        self.env = dict(os.environ, PYTHONPATH=SRC, ICHNOS_WATCH_DIR=str(self.root.parent / "watch"))
        for name in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_ACTIONS", "GITHUB_WORKFLOW_REF"):
            self.env.pop(name, None)

    def ichnos(self, *args, **env):
        return subprocess.run([sys.executable, "-m", "ichnos", *args], cwd=self.root, env=dict(self.env, **env),
                              capture_output=True, text=True)

    def job(self, script, name="job"):
        """Watches a job made of one shell script. Returns what Ichnos said at the end."""
        self.assertIn("watching", self.ichnos("watch", "start", "--id", name).stderr)
        subprocess.run(["bash", "-ec", script], cwd=self.root, check=True, capture_output=True)
        return self.ichnos("watch", "stop", "--id", name).stderr

    def skipped(self, name="job"):
        return json.loads(self.ichnos("plan", "--watched", name, "--json").stdout)["skip"][name]

    def test_a_job_is_skipped_until_something_it_touched_changes(self):
        self.assertFalse(self.skipped())
        said = self.job("cat data/a.txt; stat other/c.txt; test -e lib/missing || true; cd docs && cat guide.md")
        self.assertIn("passed and remembered", said)
        self.assertTrue(self.skipped())
        for path, text, skip in (("data/b.txt", "edited", True),        # in a folder it walked, not read
                                 ("README.md", "new", False),            # the root lists one more entry
                                 ("data/a.txt", "edited", False),        # read
                                 ("other/c.txt", "edited", True),        # only looked at
                                 ("lib/missing", "now here", False),     # looked for and absent
                                 ("docs/guide.md", "edited", False)):    # read by a relative name
            before = (self.root / path).read_text() if (self.root / path).exists() else None
            self.write(path, text)
            self.assertEqual(self.skipped(), skip, path)
            if before is None:
                (self.root / path).unlink()
            else:
                self.write(path, before)
        self.assertTrue(self.skipped())

    def test_a_folder_nobody_went_into_can_change_freely(self):
        self.job("cat data/a.txt")
        self.write("docs/new.md", "a new page")
        self.write("docs/guide.md", "edited")
        self.assertTrue(self.skipped())

    def test_a_python_source_whose_bytecode_was_already_there_is_still_depended_on(self):
        run = f"cd lib && {sys.executable} -c 'import mod'"
        subprocess.run(["bash", "-ec", run], cwd=self.root, check=True)  # before the watching: compiles
        self.job(run)
        self.assertTrue(self.skipped())
        self.write("lib/mod.py", "VALUE = 2\n")
        self.assertFalse(self.skipped())

    def test_looking_can_be_made_to_count_as_reading(self):
        self.assertIn("watching", self.ichnos("watch", "start", "--id", "job").stderr)
        subprocess.run(["stat", "other/c.txt"], cwd=self.root, check=True, capture_output=True)
        self.ichnos("watch", "stop", "--id", "job", "--strict-stat")
        self.write("other/c.txt", "edited")
        self.assertFalse(self.skipped())

    def test_a_job_that_changes_the_repository_is_not_remembered(self):
        self.assertIn("the job changed files of the repository", self.job("echo more >> data/a.txt"))
        git(self.root, "checkout", "-q", ".")
        self.assertIn("was replaced during the job", self.job("cp data/a.txt t && mv t data/a.txt"))
        self.assertFalse(self.skipped())

    def test_a_job_that_touched_no_file_of_the_repository_is_not_remembered(self):
        self.assertIn("it touched no file of the repository", self.job("cat /etc/hostname > /dev/null"))
        self.assertFalse(self.skipped())

    def test_a_job_that_was_not_watched_is_not_remembered(self):
        said = self.ichnos("watch", "stop", "--id", "job").stderr
        self.assertIn("it was not being watched", said)
        self.assertFalse(self.skipped())

    def test_a_watcher_that_ended_early_saw_too_little(self):
        sudo = ebpf._root() or []
        stop = " ".join([*sudo, "pkill", "-INT", "-f", "'^bpftrace .*ichnos-watch-'"])
        said = self.job(f"cat data/a.txt; {stop}; sleep 1; cat data/b.txt")
        self.assertIn("the watcher ended before the job did", said)
        self.assertFalse(self.skipped())

    def test_a_table_that_fills_up_is_a_doubt(self):
        self.env["ICHNOS_WATCH_KEYS"] = "20"
        said = self.job("ls -R /usr/lib > /dev/null; cat data/a.txt")
        # An old bpftrace says nothing and the table is found full; a newer one complains.
        self.assertRegex(said, "some were not counted|the watcher reported a problem")
        self.assertFalse(self.skipped())

    def test_a_planned_file_can_name_watched_jobs(self):
        self.job("cat data/a.txt", "lint")
        git(self.root, "status")
        (self.root.parent / "units.json").write_text(json.dumps([{"id": "lint"}, {"id": "t", "cmd": "true"}]))
        plan = json.loads(self.ichnos("plan", str(self.root.parent / "units.json"), "--json").stdout)
        self.assertEqual(plan["skip"], {"lint": True, "t": False})

    @unittest.skipUnless(docker(), "docker is not available here")
    def test_a_container_that_mounts_the_repository_elsewhere_is_seen(self):
        image = "busybox"
        subprocess.run(["docker", "pull", "-q", image], check=True, capture_output=True)
        said = self.job(f'docker run --rm -v "$PWD":/elsewhere:ro {image} cat /elsewhere/data/b.txt')
        self.assertIn("passed and remembered", said)
        self.write("data/a.txt", "edited")
        self.assertTrue(self.skipped())
        self.write("data/b.txt", "edited")
        self.assertFalse(self.skipped())


if __name__ == "__main__":
    unittest.main()
