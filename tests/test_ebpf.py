import errno
import os
import tempfile
import unittest

from ichnos import ebpf
from ichnos.strace import fd_path, string

MARK = "/.ichnos-test"
RDONLY, DIRECTORY = os.O_RDONLY, getattr(os, "O_DIRECTORY", 0)


def event(ts, pid, tid, name, ret=0, a=0, b=0, comm="python3", text=""):
    return (ts, pid, tid, name, ret, a, b, comm, text)


def line(ts, pid, tid, name, ret=0, text=""):
    """A line as bpftrace writes it: the name is a word for what Ichnos adds, a number for a syscall."""
    return "\t".join(str(x) for x in (ts, pid, tid, name, ret, 0, 0, 0, 0, "python3", text)) + "\n"


class TestCalls(unittest.TestCase):
    def calls(self, events, cwd="/r"):
        return list(ebpf.calls(events, cwd))

    def test_a_relative_path_is_placed_from_the_working_directory(self):
        (call,) = self.calls([event(1, 10, 10, "openat", 3, ebpf.AT_FDCWD, RDONLY, text="data/a.txt")])
        self.assertEqual((call.name, string(call.args[1]), call.result), ("openat", "/r/data/a.txt", "3</r/data/a.txt>"))
        self.assertIn("O_RDONLY", call.args[2])

    def test_a_folder_is_listed_through_the_descriptor_that_opened_it(self):
        got = self.calls([event(1, 10, 10, "openat", 4, ebpf.AT_FDCWD, RDONLY | DIRECTORY, text="/r/data"),
                          event(2, 10, 10, "getdents64", 96, 4)])
        self.assertEqual(fd_path(got[1].args[0]), "/r/data")

    def test_a_closed_descriptor_is_forgotten(self):
        # Otherwise a socket that gets the same number would be taken for the file.
        got = self.calls([event(1, 10, 10, "openat", 4, ebpf.AT_FDCWD, RDONLY, text="/r/a"),
                          event(2, 10, 10, "close", 0, 4),
                          event(3, 10, 10, "sendfile", 5, 4, 7)])
        self.assertIsNone(fd_path(got[1].args[0]))

    def test_a_child_inherits_descriptors_and_working_directory(self):
        got = self.calls([event(1, 10, 10, "chdir", 0, text="/r/sub"),
                          event(2, 10, 10, "openat", 4, ebpf.AT_FDCWD, RDONLY | DIRECTORY, text="."),
                          event(3, 10, 10, "fork", 20),
                          event(4, 20, 20, "getdents64", 96, 4),
                          event(5, 20, 20, "newfstatat", -2, ebpf.AT_FDCWD, 0, text="x")])
        self.assertEqual(fd_path(got[2].args[0]), "/r/sub")
        self.assertEqual(string(got[3].args[1]), "/r/sub/x")
        self.assertTrue(got[3].missing)

    def test_a_path_relative_to_a_descriptor(self):
        got = self.calls([event(1, 10, 10, "openat", 4, ebpf.AT_FDCWD, RDONLY | DIRECTORY, text="/r/data"),
                          event(2, 10, 10, "openat", 5, 4, RDONLY, text="a.txt")])
        self.assertEqual(string(got[1].args[1]), "/r/data/a.txt")

    def test_a_started_program_is_named_by_the_kernel_and_a_failed_one_by_the_call(self):
        got = self.calls([event(1, 10, 10, "execve", -2, text="/r/missing.sh"),
                          event(2, 10, 10, "exec", text="tool.sh"), event(3, 10, 10, "execve", 0)])
        self.assertEqual([(c.name, string(c.args[0]), c.ok) for c in got],
                         [("execve", "/r/missing.sh", False), ("execve", "/r/tool.sh", True)])

    def test_what_cannot_be_followed_is_a_doubt(self):
        for name in ebpf.BLIND:
            (got,) = self.calls([event(1, 10, 10, name)])
            self.assertIsInstance(got, str)

    def test_doubt_is_reported_not_guessed(self):
        def doubt(*events):
            (got,) = self.calls(list(events))
            self.assertIsInstance(got, str)
        long = "/r/" + "x" * 300
        doubt(event(1, 10, 10, "newfstatat", 0, ebpf.AT_FDCWD, 0, text=long[:ebpf.OLD_STRLEN - 1]))  # cut short
        doubt(event(1, 10, 10, "openat", 5, 9, RDONLY, text="a.txt"))  # relative to an unknown folder
        doubt(event(1, 10, 10, "exec", text=""))  # a program whose name could not be read
        doubt(event(1, 10, 10, "getdents64", 96, 9))  # an unknown folder is listed

    def test_a_chdir_that_failed_is_not_a_doubt_however_long_its_path(self):
        # What an Ichnos traced by another does to see how long a path bpftrace carries.
        cut = ("/mark/ready/" + "." * 3000)[:ebpf.OLD_STRLEN - 1]
        self.assertEqual(self.calls([event(1, 10, 10, "chdir", -errno.ENOENT, text=cut)]), [])
        (got,) = self.calls([event(1, 10, 10, "chdir", 0, text=cut)])
        self.assertIsInstance(got, str)

    def test_an_execve_closes_only_what_was_marked_for_it(self):
        cloexec = ebpf.CLOEXEC
        got = self.calls([event(1, 10, 10, "openat", 4, ebpf.AT_FDCWD, RDONLY | DIRECTORY, text="/r/kept"),
                          event(2, 10, 10, "openat", 5, ebpf.AT_FDCWD, RDONLY | DIRECTORY | cloexec, text="/r/gone"),
                          event(3, 10, 10, "openat", 6, ebpf.AT_FDCWD, RDONLY | DIRECTORY | cloexec, text="/r/spared"),
                          event(4, 10, 10, "fcntl", 0, 6, ebpf.F_SETFD * 2 + 0),  # clears the mark
                          event(5, 10, 10, "exec", text="/bin/tool"),
                          event(7, 10, 10, "getdents64", 96, 4), event(8, 10, 10, "getdents64", 96, 6),
                          event(9, 10, 10, "getdents64", 96, 5)])
        self.assertEqual([fd_path(c.args[0]) for c in got[4:6]], ["/r/kept", "/r/spared"])
        self.assertIsInstance(got[6], str)
        self.assertEqual(got[3].name, "execve")

    def test_a_stat_of_an_open_descriptor_says_nothing_new(self):
        self.assertEqual(self.calls([event(1, 10, 10, "newfstatat", 0, 3, ebpf.AT_EMPTY_PATH, text="")]), [])

    def test_a_path_that_could_not_be_read_is_a_doubt(self):
        (got,) = self.calls([event(1, 10, 10, "newfstatat", 0, ebpf.AT_FDCWD, 0, text="")])
        self.assertIsInstance(got, str)


class TestOwners(unittest.TestCase):
    def owners(self, *lines):
        with tempfile.NamedTemporaryFile("w", suffix=".trace") as f:
            f.writelines(lines)
            f.flush()
            return ebpf.owners(f.name, MARK)

    def test_children_belong_to_the_unit_of_their_parent_even_when_lines_are_out_of_order(self):
        owner = self.owners(line(5, 20, 20, "fork", 30),  # written before the fork that made 20
                            line(1, 10, 10, "mark", text=MARK + "/unit/7"),
                            line(2, 10, 10, "fork", 20),
                            line(3, 50, 50, "mark", text=MARK + "/unit/8"),
                            line(4, 99, 99, "fork", 100))  # not ours
        self.assertEqual(owner, {10: 7, 20: 7, 30: 7, 50: 8})

    def test_a_thread_id_used_by_two_units_cannot_be_sorted_out(self):
        self.assertIsNone(self.owners(line(1, 10, 10, "mark", text=MARK + "/unit/1"), line(2, 10, 10, "fork", 20),
                                      line(3, 50, 50, "mark", text=MARK + "/unit/2"), line(4, 50, 50, "fork", 20)))


class TestProgram(unittest.TestCase):
    def test_every_path_is_read_when_the_call_returns(self):
        for machine in ebpf.ARCH.values():
            text = ebpf.program(MARK, machine)
            lines = text.splitlines()
            self.assertIn("READY-A", lines[0])  # the same probe first and last: see `program`
            self.assertIn("READY-B", lines[-2])
            self.assertIn(MARK + "/exit", text)
            self.assertNotIn("sys_enter", text)
            self.assertNotIn("tracepoint:syscalls", text)

    def test_looks_under_system_folders_are_left_out_unless_the_repository_is_there(self):
        self.assertIn("/usr/", ebpf.quiet("/home/me/project"))
        self.assertNotIn("/opt/", ebpf.quiet("/opt/project"))
        self.assertEqual(ebpf.quiet(None), ())
        text = ebpf.program(MARK, ebpf.ARCH["x86_64"], ebpf.quiet("/home/me/project"))
        usr = "($w & %d) != %d" % ((1 << 40) - 1, int.from_bytes(b"/usr/", "little"))
        looks = [l for l in text.splitlines() if usr in l]
        self.assertEqual(len(looks), 2)  # stat and friends, with the path first or second
        opens = [l for l in text.splitlines() if "== 257" in l]  # openat is always reported
        self.assertTrue(opens and all("$w" not in l for l in opens))

    def test_a_line_is_named_after_its_syscall_and_keeps_the_arguments_that_matter(self):
        calls = (ebpf.arch() or ebpf.ARCH["x86_64"])["calls"]
        ebpf._by_number.clear()
        ebpf._by_number.update({number: name for name, number in calls.items()})
        row = "\t".join(str(x) for x in (5, 10, 11, calls["newfstatat"], -2, -100, 0, 0, 4096, "sh", "a b")) + "\n"
        self.assertEqual(ebpf._fields(row), (5, 10, 11, "newfstatat", -2, -100, 4096, "sh", "a b"))
        row = "\t".join(str(x) for x in (5, 10, 11, calls["fcntl"], 0, 7, ebpf.F_SETFD, 1, 0, "sh", "")) + "\n"
        self.assertEqual(ebpf._fields(row)[3:7], ("fcntl", 0, 7, ebpf.F_SETFD * 2 + 1))
        self.assertIsNone(ebpf._fields("not an event\n"))


class TestDistrust(unittest.TestCase):
    def test_a_line_that_is_not_an_event_spoils_the_whole_trace(self):
        from ichnos.snapshot import Snapshot
        with tempfile.NamedTemporaryFile("w", suffix=".trace") as f:
            f.writelines([line(1, 10, 10, "mark", text=MARK + "/unit/0"),
                          line(2, 10, 10, "mark", text=MARK + "/unit/0"),
                          "b.txt\n"])  # the second half of a path with a line break in it
            f.flush()
            self.assertIsInstance(ebpf.footprints(f.name, MARK, {0: "/r"}, "/r", Snapshot({"a": "1"}), jobs=1)[0], str)

    def test_lost_events_are_recognised(self):
        self.assertTrue(ebpf.LOST.search("WARNING: Lost 12 events"))
        self.assertFalse(ebpf.LOST.search("WARNING: Return value discarded."))
