import unittest

from ichnos.strace import calls, fd_path, split_args, string


class TestParsing(unittest.TestCase):
    def test_joins_a_call_printed_in_two_parts(self):
        lines = [
            '10 openat(AT_FDCWD</r>, "a.txt", O_RDONLY|O_CLOEXEC <unfinished ...>',
            '11 newfstatat(AT_FDCWD</r>, "b", 0xffff, 0) = -1 ENOENT (No such file or directory)',
            '10 <... openat resumed>) = 3</r/a.txt>',
            '10 --- SIGCHLD {si_signo=SIGCHLD} ---',
            '10 +++ exited with 0 +++',
        ]
        got = list(calls(lines))
        self.assertEqual([(c.pid, c.name) for c in got], [(11, "newfstatat"), (10, "openat")])
        self.assertTrue(got[0].missing)
        self.assertTrue(got[1].ok)
        self.assertEqual(string(got[1].args[1]), "a.txt")

    def test_reads_the_command_name_when_present(self):
        (call,) = calls(['147<cp> openat(AT_FDCWD</s>, "d/a.txt", O_RDONLY|O_NOFOLLOW) = 3</s/d/a.txt>'])
        self.assertEqual((call.pid, call.comm), (147, "cp"))

    def test_a_result_that_strace_padded_with_spaces(self):
        # Short lines are padded to a fixed column, which is common for the second half of a call.
        lines = [
            '114<python3> openat(AT_FDCWD</s>, "/s/VERSION", O_RDONLY|O_CLOEXEC <unfinished ...>',
            '114<python3> <... openat resumed>)      = 7</s/VERSION>',
            '9 chdir("/x")                     = 0',
        ]
        got = list(calls(lines))
        self.assertEqual([(c.name, c.result) for c in got], [("openat", "7</s/VERSION>"), ("chdir", "0")])
        self.assertEqual(got[0].args[2], "O_RDONLY|O_CLOEXEC")

    def test_a_resumed_call_whose_start_was_not_seen(self):
        (call,) = calls(["145 <... execve resumed>) = 0"])
        self.assertEqual((call.name, call.args), ("execve", []))

    def test_arguments_with_commas_inside_strings_and_structs(self):
        args = split_args('AT_FDCWD</r>, "a, b.txt", {st_mode=S_IFREG|0644, st_size=3, ...}, 0')
        self.assertEqual(len(args), 4)
        self.assertEqual(string(args[1]), "a, b.txt")

    def test_string_escapes(self):
        self.assertEqual(string(r'"caf\303\251 \"x\"\n"'), 'café "x"\n')
        self.assertIsNone(string('"cut short"...'))

    def test_fd_paths(self):
        self.assertEqual(fd_path("3</r/a.txt>"), "/r/a.txt")
        self.assertEqual(fd_path("AT_FDCWD</r>"), "/r")
        self.assertIsNone(fd_path("1<pipe:[123]>"))
        self.assertEqual(fd_path("4</tmp/x (deleted)>"), "/tmp/x")


if __name__ == "__main__":
    unittest.main()
