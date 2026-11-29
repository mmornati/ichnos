import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from ichnos.footprint import Footprint
from ichnos.snapshot import Snapshot


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                   check=True, capture_output=True)


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        git(self.root, "init", "-q")
        (self.root / "a").mkdir()
        (self.root / "a/x.txt").write_text("x")
        (self.root / "top.txt").write_text("top")
        (self.root / ".gitignore").write_text("out/\n")
        os.symlink("a", self.root / "link")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "one")

    def tearDown(self):
        self.tmp.cleanup()

    def test_worktree_and_commit_agree_when_clean(self):
        work, commit = Snapshot.worktree(self.root), Snapshot.commit(self.root, "HEAD")
        self.assertEqual(work.files, commit.files)
        self.assertEqual(work.links, commit.links)
        self.assertEqual(work.listing(""), commit.listing(""))

    def test_sees_uncommitted_changes_but_not_ignored_files(self):
        before = Snapshot.worktree(self.root)
        (self.root / "a/x.txt").write_text("changed")
        (self.root / "a/new.txt").write_text("new")
        (self.root / "out").mkdir()
        (self.root / "out/built.txt").write_text("b")
        (self.root / "top.txt").unlink()
        after = Snapshot.worktree(self.root)
        self.assertNotEqual(before.files["a/x.txt"], after.files["a/x.txt"])
        self.assertIn("a/new.txt", after.files)
        self.assertNotIn("top.txt", after.files)
        self.assertIsNone(after.kind("out"))
        self.assertNotEqual(before.listing("a"), after.listing("a"))

    def test_resolves_paths_through_a_symlink(self):
        snap = Snapshot.worktree(self.root)
        self.assertEqual(snap.resolve("link/x.txt"), ("a/x.txt", ["link"]))

    def test_footprint_reports_what_changed(self):
        snap = Snapshot.worktree(self.root)
        fp = Footprint(files={"a/x.txt": snap.files["a/x.txt"]}, exists={"a": "dir"},
                       listings={"a": snap.listing("a")}, absent=["a/later.txt"])
        self.assertEqual(fp.changes(snap), [])
        (self.root / "a/later.txt").write_text("now")
        changes = fp.changes(Snapshot.worktree(self.root))
        self.assertEqual(len(changes), 2)  # the listing of a/, and the path that had to stay absent


if __name__ == "__main__":
    unittest.main()
