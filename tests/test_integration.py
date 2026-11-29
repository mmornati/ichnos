"""End to end, on a throwaway repository. Needs Linux with a usable strace."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ichnos import strace

SRC = str(Path(__file__).resolve().parents[1] / "src")


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                   check=True, capture_output=True)


@unittest.skipUnless(strace.capabilities()["available"], "strace cannot trace here")
class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q")
        self.write("data/a.txt", "a")
        self.write("data/b.txt", "b")
        self.write("other/c.txt", "c")
        self.write("lib/mod.py", "VALUE = 1\n")
        self.write(".gitignore", "__pycache__/\nout/\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "one")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_unit(self, *command, cwd=None, extra=()):
        """Returns "skipped", "ran", "failed", or what Ichnos said when it did not remember a pass."""
        env = dict(os.environ, PYTHONPATH=SRC)
        proc = subprocess.run([sys.executable, "-m", "ichnos", "run", "--id", "u", *extra, "--", *command],
                              cwd=cwd or self.root, env=env, capture_output=True, text=True)
        if proc.returncode:
            return "failed"
        self.assertIn("ichnos:", proc.stderr)
        for word in ("flaky", "not remembered yet"):
            if word in proc.stderr:
                return word
        return "skipped" if "skipped" in proc.stderr else "ran"

    def script(self, body):
        return [sys.executable, "-c", body]


class TestBasics(Case):
    def test_skips_until_a_file_it_read_changes(self):
        cmd = ["cat", "data/a.txt"]
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/b.txt", "edited")
        self.write("other/new.txt", "new")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/a.txt", "edited")
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.assertEqual(self.run_unit(*cmd), "skipped")

    def test_a_revert_is_skipped_again(self):
        cmd = ["cat", "data/a.txt"]
        self.run_unit(*cmd)
        self.write("data/a.txt", "edited")
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.write("data/a.txt", "a")
        self.assertEqual(self.run_unit(*cmd), "skipped")

    def test_a_failing_command_is_never_remembered(self):
        cmd = ["sh", "-c", "cat data/a.txt; exit 3"]
        self.assertEqual(self.run_unit(*cmd), "failed")
        self.assertEqual(self.run_unit(*cmd), "failed")

    def test_listing_a_folder_depends_on_its_entries(self):
        cmd = ["ls", "data"]
        self.run_unit(*cmd)
        self.write("data/a.txt", "content does not matter to ls")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/new.txt", "new")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_a_new_folder_reruns_whoever_listed_its_parent(self):
        cmd = self.script("import glob; print(glob.glob('data/*/x.txt'))")
        self.run_unit(*cmd)
        self.write("data/sub/x.txt", "x")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_a_file_looked_for_and_missing_must_stay_missing(self):
        cmd = ["sh", "-c", "test -e data/optional.txt || echo none"]
        self.run_unit(*cmd)
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/optional.txt", "now here")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_relative_paths_after_chdir_and_in_children(self):
        cmd = self.script("import os, subprocess; os.chdir('data'); subprocess.run(['cat', 'a.txt'], check=True)")
        self.run_unit(*cmd)
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/a.txt", "edited")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_python_imports_survive_bytecode_caching(self):
        cmd = self.script("import sys; sys.path.insert(0, 'lib'); import mod; assert mod.VALUE")
        self.assertEqual(self.run_unit(*cmd), "ran")  # writes lib/__pycache__
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("other/c.txt", "edited")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("lib/mod.py", "VALUE = 2\n")
        self.assertEqual(self.run_unit(*cmd), "ran")
        # A different length: Python trusts stale bytecode when size and second of change match.
        self.write("lib/mod.py", "VALUE = 0  # falsy\n")
        self.assertEqual(self.run_unit(*cmd), "failed")

    def test_a_run_that_edits_its_own_input_is_not_remembered(self):
        cmd = ["sh", "-c", "cat data/a.txt; echo more >> data/a.txt"]
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_a_declared_input_and_a_key_both_count(self):
        cmd = ["true"]
        self.run_unit(*cmd, extra=("--input", "other/c.txt", "--key", "v1"))
        self.assertEqual(self.run_unit(*cmd, extra=("--input", "other/c.txt", "--key", "v1")), "skipped")
        self.assertEqual(self.run_unit(*cmd, extra=("--input", "other/c.txt", "--key", "v2")), "ran")
        self.write("other/c.txt", "edited")
        self.assertEqual(self.run_unit(*cmd, extra=("--input", "other/c.txt", "--key", "v1")), "ran")

    def test_a_file_opened_for_reading_and_writing_is_an_input(self):
        cmd = self.script("print(open('data/a.txt', 'r+').read())")
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/a.txt", "edited")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_a_memory_committed_to_the_repository_is_refused(self):
        self.run_unit("cat", "data/a.txt")
        git(self.root, "add", "-f", ".ichnos")
        self.assertEqual(self.run_unit("cat", "data/a.txt"), "failed")

    def test_generated_files_are_not_inputs(self):
        cmd = ["sh", "-c", "mkdir -p out && cat data/a.txt > out/built.txt && cat out/built.txt"]
        self.run_unit(*cmd)
        self.assertEqual(self.run_unit(*cmd), "skipped")


class TestCopies(Case):
    """A sandbox copy of the repository must not make everything depend on everything."""

    PY = ("import shutil, tempfile, os\n"
          "d = tempfile.mkdtemp()\n"
          "shutil.copytree('data', d + '/data'); shutil.copytree('other', d + '/other')\n"
          "print(open(d + '/data/a.txt').read())\n")
    SH = "d=$(mktemp -d); cp -r data other \"$d\"; cat \"$d/data/a.txt\""

    def check(self, cmd, lists=False):
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/b.txt", "copied but never read")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("other/new.txt", "copied but its folder is never listed")
        self.assertEqual(self.run_unit(*cmd), "ran" if lists else "skipped")
        self.write("data/a.txt", "read through the copy")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_python_copytree(self):
        self.check(self.script(self.PY))

    def test_cp(self):
        self.check(["sh", "-c", self.SH])

    def test_copied_bytecode_is_not_a_read_of_its_source(self):
        self.write("lib/unused.py", "X = 1\n")
        subprocess.run([sys.executable, "-m", "compileall", "-q", "lib"], cwd=self.root, check=True)
        cmd = self.script("import shutil, tempfile\n"
                          "d = tempfile.mkdtemp()\n"
                          "shutil.copytree('lib', d + '/lib')\n"
                          "print(open(d + '/lib/mod.py').read())\n")
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.write("lib/unused.py", "X = 2\n")
        self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("lib/mod.py", "VALUE = 3\n")
        self.assertEqual(self.run_unit(*cmd), "ran")

    def test_listing_the_copy_depends_on_the_original_folder(self):
        self.check(self.script(self.PY + "print(os.listdir(d + '/other'))\n"), lists=True)

    def test_a_copy_of_a_copy(self):
        self.check(["sh", "-c", "d=$(mktemp -d); cp -r data other \"$d\"; cp -r \"$d/data\" \"$d/again\"; "
                                "cat \"$d/again/a.txt\""])


class TestSuites(Case):
    def test_a_suite_is_split_and_only_the_touched_class_runs_again(self):
        self.write("tests/__init__.py", "")
        self.write("tests/test_things.py",
                   "import unittest\n"
                   "class A(unittest.TestCase):\n"
                   "    def test_a(self): self.assertEqual(open('data/a.txt').read(), 'a')\n"
                   "class B(unittest.TestCase):\n"
                   "    def test_b(self): self.assertEqual(open('data/b.txt').read(), 'b')\n")
        env = dict(os.environ, PYTHONPATH=SRC)

        def ichnos(*args, stdin=None):
            return subprocess.run([sys.executable, "-m", "ichnos", *args], cwd=self.root, env=env, input=stdin,
                                  capture_output=True, text=True)

        units = ichnos("units", "unittest", "tests").stdout
        self.assertIn("tests.test_things.A", units)
        self.assertIn("2 passed", ichnos("batch", "-", stdin=units).stderr)
        self.assertIn("2 skipped", ichnos("batch", "-", stdin=units).stderr)
        self.write("data/b.txt", "broken")
        result = ichnos("batch", "-", stdin=units)
        self.assertEqual(result.returncode, 1)
        self.assertIn("1 skipped, 0 passed, 1 failed", result.stderr)


if __name__ == "__main__":
    unittest.main()


class TestFlaky(Case):
    COIN = "import os, sys; open('data/a.txt').read(); sys.exit(os.path.exists('/tmp/ichnos-coin-%d'))"

    def setUp(self):
        super().setUp()
        self.coin = Path("/tmp/ichnos-coin-%d" % os.getpid())  # outside the repository: Ichnos cannot see it
        self.cmd = self.script(self.COIN % os.getpid())
        self.addCleanup(lambda: self.coin.unlink(missing_ok=True))

    def test_a_pass_on_the_files_of_a_failure_is_flaky(self):
        self.coin.touch()
        self.assertEqual(self.run_unit(*self.cmd), "failed")
        self.coin.unlink()
        self.assertEqual(self.run_unit(*self.cmd), "flaky")
        self.assertEqual(self.run_unit(*self.cmd), "flaky")  # still not skipped

    def test_a_failure_on_the_files_of_a_pass_is_flaky(self):
        self.assertEqual(self.run_unit(*self.cmd), "ran")
        self.assertEqual(self.run_unit(*self.cmd), "skipped")
        self.coin.touch()
        self.assertEqual(self.run_unit(*self.cmd, extra=["--no-skip"]), "failed")  # the periodic full run
        self.coin.unlink()
        self.assertEqual(self.run_unit(*self.cmd), "flaky")

    def test_a_fix_must_pass_twice_before_it_is_skipped(self):
        cmd = self.script("import sys; sys.exit(open('data/a.txt').read() != 'good')")
        self.assertEqual(self.run_unit(*cmd), "failed")
        self.write("data/a.txt", "good")
        self.assertEqual(self.run_unit(*cmd), "not remembered yet")
        self.assertEqual(self.run_unit(*cmd), "ran")
        self.assertEqual(self.run_unit(*cmd), "skipped")


    def test_a_failure_on_another_branch_does_not_put_this_one_on_probation(self):
        from unittest import mock
        cmd = self.script("import sys; sys.exit(open('data/a.txt').read() != 'good')")
        with mock.patch.dict(os.environ, {"ICHNOS_REF": "broken-pull-request"}):
            self.assertEqual(self.run_unit(*cmd), "failed")
        self.write("data/a.txt", "good")
        with mock.patch.dict(os.environ, {"ICHNOS_REF": "main"}):
            self.assertEqual(self.run_unit(*cmd), "ran")
            self.assertEqual(self.run_unit(*cmd), "skipped")
        self.write("data/a.txt", "bad")
        self.write("data/a.txt", "good")
        with mock.patch.dict(os.environ, {"ICHNOS_REF": "broken-pull-request"}):
            self.assertEqual(self.run_unit(*cmd), "skipped")  # what passed on main holds here too


class TestWholeTree(Case):
    def ichnos(self, *args):
        env = dict(os.environ, PYTHONPATH=SRC)
        return subprocess.run([sys.executable, "-m", "ichnos", *args], cwd=self.root, env=env,
                              capture_output=True, text=True).returncode

    def test_an_untraced_command_is_skipped_only_on_identical_files(self):
        cmd = ["true"]
        self.assertEqual(self.run_unit(*cmd, extra=["--whole-tree"]), "ran")
        self.assertEqual(self.run_unit(*cmd, extra=["--whole-tree"]), "skipped")
        self.write("other/c.txt", "edited")  # never read, but the files are not the same
        self.assertEqual(self.run_unit(*cmd, extra=["--whole-tree"]), "ran")

    def test_a_job_is_seen_once_remembered_until_a_file_changes(self):
        self.assertEqual(self.ichnos("seen", "--id", "e2e"), 1)
        self.assertEqual(self.ichnos("remember", "--id", "e2e", "--id", "lint"), 0)
        self.assertEqual(self.ichnos("seen", "--id", "e2e", "--id", "lint"), 0)
        self.assertEqual(self.ichnos("seen", "--id", "e2e", "--id", "build"), 1)
        self.write("data/new.txt", "x")
        self.assertEqual(self.ichnos("seen", "--id", "e2e"), 1)

    def test_a_commit_and_its_checkout_are_the_same_files(self):
        from ichnos.snapshot import Snapshot
        self.assertEqual(Snapshot.worktree(self.root).tree(), Snapshot.commit(self.root, "HEAD").tree())
