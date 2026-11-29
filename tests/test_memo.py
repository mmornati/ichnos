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

    def test_a_job_without_write_access_hands_its_records_to_one_that_publishes(self):
        one, two = self.clones
        self.remember(one, "old")
        memo.push(one, one / ".ichnos/memo")
        memo.pull(two, two / ".ichnos/memo")
        unit = self.remember(two, "new")  # the job that ran the code: no key, no push
        handed = Path(self.tmp.name) / "handed"
        self.assertEqual(memo.fresh(two, two / ".ichnos/memo", handed), 1)
        (handed / "odd.json").write_text("{}")
        (handed / "ab").mkdir(exist_ok=True)
        (handed / "ab" / "link").symlink_to(one)
        self.assertEqual(memo.take(handed, one / ".ichnos/memo", signing_key="k"), 1)
        self.assertEqual(memo.take(handed, one / ".ichnos/memo", signing_key="k"), 0)
        record, _ = Store(one / ".ichnos/memo", signing_key="k").find(unit, Snapshot.worktree(one))
        self.assertIsNotNone(record)  # signed by the job that took it
        self.assertEqual(memo.take(Path(self.tmp.name) / "nothing", one / ".ichnos/memo"), 0)

    def test_what_is_handed_over_must_be_about_the_files_at_hand(self):
        one, two = self.clones
        snap = Snapshot.worktree(two)
        store = Store(two / ".ichnos/memo")
        store.put(Unit("empty", ["true"]), Footprint(), 1.0)  # a pass that would hold for ever
        store.put(Unit("other", ["true"]), Footprint(files={"a.txt": "0" * 40}), 1.0)  # about other files
        store.put(Unit("good", ["true"]), Footprint(files={"a.txt": snap.files["a.txt"]}), 1.0)
        store.put(Unit("flaky", ["true"]), Footprint(), 1.0, status="flaky")  # only ever prevents a skip
        handed = Path(self.tmp.name) / "handed"
        self.assertEqual(memo.fresh(two, two / ".ichnos/memo", handed), 4)
        self.assertEqual(memo.take(handed, one / ".ichnos/memo", "k", Snapshot.worktree(one)), 2)
        mine = Store(one / ".ichnos/memo", signing_key="k")
        self.assertIsNotNone(mine.find(Unit("good", ["true"]), Snapshot.worktree(one))[0])
        self.assertIsNone(mine.find(Unit("empty", ["true"]), Snapshot.worktree(one))[0])
        self.assertTrue(mine.flaky(Unit("flaky", ["true"])))

    def test_the_memory_stays_out_of_the_branches(self):
        one = self.clones[0]
        self.remember(one, "u1")
        memo.push(one, one / ".ichnos/memo")
        self.assertEqual(git(one, "status", "--porcelain").strip(), "")
        self.assertNotIn(".ichnos", git(self.remote, "ls-tree", "-r", "--name-only", "main"))
        self.assertIn("refs/ichnos/memo", git(self.remote, "for-each-ref"))
        self.assertEqual(git(self.remote, "rev-list", "--count", "refs/ichnos/memo").strip(), "1")

    def test_with_a_signing_key_only_signed_records_are_believed(self):
        one = self.clones[0]
        snap = Snapshot.worktree(one)
        unit, fp = Unit("u", ["true"]), Footprint(files={"a.txt": snap.files["a.txt"]})
        path = one / ".ichnos/memo"
        Store(path, signing_key="").put(unit, fp, 1.0)  # unsigned, as a forger without the key would
        self.assertIsNotNone(Store(path, signing_key="").find(unit, snap)[0])
        self.assertIsNone(Store(path, signing_key="secret").find(unit, snap)[0])
        Store(path, signing_key="secret").put(unit, fp, 1.0)
        self.assertIsNotNone(Store(path, signing_key="secret").find(unit, snap)[0])
        self.assertIsNone(Store(path, signing_key="other").find(unit, snap)[0])
        # A signature cannot be moved to another unit.
        self.assertIsNone(Store(path, signing_key="secret").find(Unit("u", ["false"]), snap)[0])

    def test_a_hostile_shared_memory_cannot_write_outside_the_store(self):
        import os
        one, two = self.clones
        self.remember(one, "u1")
        store = one / ".ichnos/memo"
        os.symlink("/tmp", store / "escape")
        (store / "notes.txt").write_text("not a record")
        memo.push(one, store)
        self.assertEqual(memo.pull(two, two / ".ichnos/memo"), 1)
        got = sorted(p.name for p in (two / ".ichnos/memo").iterdir())
        self.assertNotIn("escape", got)
        self.assertNotIn("notes.txt", got)

    def test_pulling_when_nothing_was_shared_is_not_an_error(self):
        two = self.clones[1]
        self.assertEqual(memo.pull(two, two / ".ichnos/memo"), 0)


if __name__ == "__main__":
    unittest.main()
