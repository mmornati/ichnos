import subprocess
import tempfile
import unittest
from pathlib import Path

from ichnos import memo
from ichnos.footprint import Footprint
from ichnos.snapshot import Snapshot
from ichnos.store import Store, Unit


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                          check=True, capture_output=True, text=True).stdout


class TestSharedMemory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.remote = base / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        self.clones = []
        for name in ("one", "two"):
            clone = base / name
            clone.mkdir()
            git(clone, "init", "-q", "-b", "main")
            git(clone, "remote", "add", "origin", str(self.remote))
            self.clones.append(clone)
        one = self.clones[0]
        (one / "a.txt").write_text("a")
        git(one, "add", "-A")
        git(one, "commit", "-qm", "one")
        git(one, "push", "-q", "origin", "main")
        git(self.clones[1], "pull", "-q", "origin", "main")

    def tearDown(self):
        self.tmp.cleanup()

    def remember(self, clone, name):
        snap = Snapshot.worktree(clone)
        unit = Unit(name, ["true"])
        Store(clone / ".ichnos/memo").put(unit, Footprint(files={"a.txt": snap.files["a.txt"]}), 1.0)
        return unit

    def test_a_result_remembered_in_one_clone_is_found_in_another(self):
        one, two = self.clones
        unit = self.remember(one, "u1")
        self.assertEqual(memo.push(one, one / ".ichnos/memo"), 1)
        self.assertEqual(memo.pull(two, two / ".ichnos/memo"), 1)
        record, _ = Store(two / ".ichnos/memo").find(unit, Snapshot.worktree(two))
        self.assertIsNotNone(record)

    def test_two_publishers_do_not_erase_each_other(self):
        one, two = self.clones
        self.remember(one, "u1")
        memo.push(one, one / ".ichnos/memo")
        self.remember(two, "u2")
        self.assertEqual(memo.push(two, two / ".ichnos/memo"), 2)

    def test_the_memory_stays_out_of_the_branches(self):
        one = self.clones[0]
        self.remember(one, "u1")
        memo.push(one, one / ".ichnos/memo")
        self.assertEqual(git(one, "status", "--porcelain").strip(), "")
        self.assertNotIn(".ichnos", git(self.remote, "ls-tree", "-r", "--name-only", "main"))
        self.assertIn("refs/ichnos/memo", git(self.remote, "for-each-ref"))
        self.assertEqual(git(self.remote, "rev-list", "--count", "refs/ichnos/memo").strip(), "1")

    def test_pulling_when_nothing_was_shared_is_not_an_error(self):
        two = self.clones[1]
        self.assertEqual(memo.pull(two, two / ".ichnos/memo"), 0)


if __name__ == "__main__":
    unittest.main()
