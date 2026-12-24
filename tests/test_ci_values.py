"""Files with step outputs, variables and PATH entries: parsing, limits and their use on both platforms."""
import json
import unittest
from unittest.mock import Mock

from kazeni import ci_values, windows
from kazeni.controller import read
import test_job_inputs
import test_windows


class Files(unittest.TestCase):
    def test_reads_github_format(self):
        text = "a=1\nB==x<<y\nc<<END\none\n\na=b\nEND\n\ne=\nd<<E O\nE O\na=2"
        self.assertEqual(ci_values.outputs_of(text), {"a": "2", "b": "=x<<y", "c": "one\n\na=b", "e": "", "d": ""})

    def test_accepts_what_windows_shells_write(self):
        self.assertEqual(ci_values.decode("é=ü\r\n".encode("utf-16"), "X"), "é=ü\n")
        self.assertEqual(ci_values.decode(b"\xef\xbb\xbfa=1\r\n", "X"), "a=1\n")
        with self.assertRaisesRegex(ValueError, "mixes two text encodings"):
            ci_values.decode("a=1\n".encode() + "b=2\n".encode("utf-16-le"), "X")

    def test_refuses_unusable_files(self):
        for data, message in ((b"\xff", "not UTF-8"), (b"a=\x1b[31m", "control character"), (b"a=\r", "control"),
                              (b"x" * (ci_values.MAX_FILE + 1), "more than 64 KiB")):
            with self.subTest(data=data[:9]), self.assertRaisesRegex(ValueError, message):
                ci_values.decode(data, "KAZENI_OUTPUT")
        for text, message in (("text", "neither"), ("a<<", "neither"), ("a<<E\nx", "no line 'E'"), ("=1", "invalid name"),
                              ("a b=1", "invalid name"), ("a.b=1", "invalid name"),
                              ("a=" + "x" * (ci_values.MAX_VALUE + 1), "more than 16 KiB"),
                              ("\n".join(f"n{i}=" for i in range(65)), "more than 64 names")):
            with self.subTest(text=text[:20]), self.assertRaisesRegex(ValueError, message):
                ci_values.outputs_of(text)

    def test_reserved_variables_cannot_be_set(self):
        for name in ("PATH", "Path", "BASH_ENV", "NODE_OPTIONS", "KAZENI_OUTPUT", "github_env", "RUNNER_TEMP", "ComSpec",
                     "SHELLOPTS", "PSModulePath"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "reserved"):
                ci_values.environment_of(f"{name}=x")
        for name in ("BASH_FUNC_ls%%", "a-b", "1a"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "invalid name"):
                ci_values.environment_of(f"{name}=x")

    def test_path_entries_are_absolute_directories(self):
        self.assertEqual(ci_values.paths_of("/a b/c\n\n/d\n", False), ["/a b/c", "/d"])
        self.assertEqual(ci_values.paths_of("C:\\tools\\bin\nD:/x", True), ["C:\\tools\\bin", "D:/x"])
        for text, on_windows in (("bin", False), ("/a:/b", False), ("C:\\a", False), ("/a", True), ("C:a", True),
                                 ("C:\\a;C:\\b", True), ("\\\\host\\share", True), ("/" + "x" * 1024, False), ("/a\tb", False)):
            with self.subTest(text=text[:20]), self.assertRaisesRegex(ValueError, "absolute directory"):
                ci_values.paths_of(text, on_windows)

    def test_a_guest_reply_is_checked(self):
        for output in ("", "1 YQ==\n", "x \n0 \n0 \n0 \n", "-1 \n0 \n0 \n0 \n", "9 " + "QUFB" * 9 + "\n0 \n0 \n0 \n"):
            with self.subTest(output=output), self.assertRaisesRegex(RuntimeError, "Invalid CI step values"):
                ci_values.read_linux(lambda _: (0, output), "/x", 8)
        self.assertIn("problem", ci_values.read_linux(lambda _: (1, "whatever"), "/x", 8))


class Scopes(unittest.TestCase):
    def job(self, **fields):
        return ci_values.Values(dict(dict(runs_on="linux-x64", steps=[], env={"A": "job"}), **fields))

    def test_order_of_variables(self):
        values = self.job()
        values.collect({}, 0, dict(env=b"A=file\nB=file\n"))
        self.assertEqual(values.prepare({"env": {"A": "${{ env.B }}+${{ env.A }}"}})["env"], {"A": "file+file", "B": "file"})
        self.assertEqual(values.prepare({})["env"], {"A": "file", "B": "file"})
        self.assertTrue(values.wanted({"if": "env.A == 'step'", "env": {"A": "step"}}, "success"))

    def test_windows_names_ignore_case(self):
        values = self.job(runs_on="windows-x64")
        values.collect({}, 0, dict(env=b"Name=1\n"))
        values.collect({}, 0, dict(env=b"NAME=2\n"))
        self.assertEqual((values.changed, values.lookup()("env", "name")), ({"NAME": "2"}, "2"))
        self.assertEqual(values.prepare({"env": {"name": "own", "a": "own"}})["env"], {"name": "own", "a": "own"})

    def test_last_added_directory_comes_first(self):
        values = self.job()
        values.collect({}, 0, dict(path=b"/a\n/b\n"))
        values.collect({}, 0, dict(path=b"/c\n/a\n"))
        self.assertEqual(values.prepare({})["path"], ["/a", "/c", "/b"])

    def test_a_bad_file_fails_the_step_and_changes_nothing(self):
        values = self.job()
        for step, conclusion in (({"id": "x"}, "failure"), ({"id": "x", "continue_on_error": True}, "success")):
            code, note = values.collect(step, 0, dict(output=b"a=1\n", env=b"B=1\nPATH=/x\n", path=b"/a\n"))
            self.assertEqual(code, 1)
            self.assertIn("reserved name 'PATH'. Write to KAZENI_PATH instead", note)
            self.assertEqual((values.changed, values.path), ({}, []))
            self.assertEqual(values.steps["x"], dict(outputs={}, outcome="failure", conclusion=conclusion))

    def test_values_of_a_whole_job_are_bounded(self):
        values = self.job()
        half = b"=" + b"x" * (ci_values.MAX_VALUE - 9) + b"\n"
        self.assertEqual(values.collect({}, 0, dict(env=b"A" + half + b"B" + half)), (0, ""))
        self.assertEqual(values.collect({}, 0, dict(env=b"C" + half))[0], 1)
        for index in range(ci_values.MAX_PATHS):
            self.assertEqual(values.collect({}, 0, dict(path=b"/%d\n" % index))[0], 0)
        self.assertEqual(values.collect({}, 0, dict(path=b"/more\n"))[0], 1)
        values.collect({"id": "s"}, 0, dict(output=b"a" + half))
        with self.assertRaisesRegex(ValueError, "32 KiB in total"):
            values.outputs(dict(outputs={name: "${{ steps.s.outputs.a }}" for name in "abc"}))
        with self.assertRaisesRegex(ValueError, "The value of the output a is longer than 16 KiB"):
            values.outputs(dict(outputs={"a": "${{ steps.s.outputs.a }}" * 2}))


class LinuxSteps(test_job_inputs.LinuxGuest):
    """Real Bash steps in a local directory."""

    def test_values_move_between_steps(self):
        steps = self.run_steps(
            dict(id="first", run='echo "v=1.2" >> "$KAZENI_OUTPUT"; echo "T=\'; exit 9" >> "$GITHUB_ENV"\n'
                                 'mkdir bin; printf "#!/bin/sh\\necho tool ran\\n" > bin/tool; chmod +x bin/tool\n'
                                 'echo "$PWD/bin" >> "$KAZENI_PATH"; echo "# Done" > "$GITHUB_STEP_SUMMARY"'),
            {"if": "steps.first.outputs.v == '1.2'", "run": 'tool; printf %s "$V|$T"',
             "env": {"V": "${{ steps.first.outputs.v }}$(exit 8)"}},
            {"if": "steps.first.outputs.v == '1.3'", "run": "touch never"},
            {"run": 'test ! -s "$KAZENI_OUTPUT" && test "$GITHUB_OUTPUT" = "$KAZENI_OUTPUT"', "env": {"GITHUB_OUTPUT": "/x"}},
            outputs={"version": "v${{ steps.first.outputs.v }}", "none": "${{ steps.first.outputs.other }}"})
        self.assertEqual([step.get("exit_code", "skipped") for step in steps], [0, 0, "skipped", 0])
        self.assertEqual(self.log(0), "--- Summary ---\n# Done\n")
        self.assertEqual(self.log(1), "tool ran\n1.2$(exit 8)|'; exit 9")
        self.assertEqual(read(self.task)["outputs"], {"version": "v1.2", "none": ""})

    def test_outcomes_and_outputs_after_a_failure(self):
        with self.assertRaisesRegex(RuntimeError, "Step 3 exited with code 4"):
            self.run_steps(dict(id="soft", run="exit 3", continue_on_error=True),
                           {"if": "steps.soft.outcome == 'failure' && steps.soft.conclusion == 'success'", "run": "echo yes"},
                           dict(id="hard", run='echo a=b >> "$KAZENI_OUTPUT"; exit 4'),
                           {"if": "failure() && steps.hard.outputs.a == 'b'", "run": "echo cleanup"},
                           {"if": "steps.hard.outputs.a == 'b'", "run": "touch never"},
                           outputs={"a": "${{ steps.hard.outputs.a }}"})
        status = read(self.task)
        self.assertEqual([step.get("exit_code", "skipped") for step in status["steps"]], [3, 0, 4, 0, "skipped"])
        self.assertEqual(status["outputs"], {"a": "b"})

    def test_unusable_files_fail_the_step(self):
        for command, reason in (('echo "KAZENI_ENV=x" >> "$KAZENI_ENV"', "reserved name"),
                                ('ln -sf /etc/passwd "$KAZENI_OUTPUT"', "not a regular file"),
                                ('rm "$KAZENI_ENV"; mkfifo "$KAZENI_ENV"', "not a regular file"),
                                ('rm -r "${KAZENI_OUTPUT%/*}"', "missing"),
                                ('head -c 70000 /dev/zero | tr "\\0" x > "$KAZENI_OUTPUT"', "more than 64 KiB")):
            with self.subTest(command=command), self.assertRaisesRegex(
                    RuntimeError, "Kazeni cannot use the values of step 1. Its log gives the reason"):
                self.run_steps(dict(run=command), dict(run="touch never"))
            self.assertIn(reason, self.log(0))
            self.assertFalse((self.checkout / "never").exists())
        self.run_steps(dict(run='rm "$KAZENI_OUTPUT"'))  # Without the file there are no outputs.

    def test_large_values_arrive_complete(self):
        self.run_steps(dict(id="s", run="for i in 1 2 3; do printf 'n%s=' $i; head -c 16000 /dev/zero | tr '\\0' x; echo; "
                                        'done > "$KAZENI_OUTPUT"'),
                       dict(run='printf %s "${#A}"', env={"A": "${{ steps.s.outputs.n3 }}"}))
        self.assertEqual(self.log(1), "16000")

    def test_a_secret_name_hides_the_value_in_logs(self):
        self.assertEqual(ci_values.describe({"api_token": "abcdef", "v": "a\nb"}),
                         ["Output api_token=[redacted]", "Output v=a b"])


for name in dir(test_job_inputs.LinuxGuest):  # Only the helpers are inherited, not the tests.
    if name.startswith("test_"):
        setattr(LinuxSteps, name, None)


class WindowsSteps(test_windows.Harness):
    def test_values_move_between_steps(self):
        self.job.update(runs_on="windows-x64", outputs={"v": "${{ steps.a.outputs.v }}"}, steps=[
            dict(name="A", id="a", run="x"),
            {"name": "B", "run": "y", "if": "steps.a.outputs.v == '1'", "env": {"V": "${{ steps.a.outputs.v }}"}},
            {"name": "C", "run": "z", "if": "steps.a.outputs.v == '2'"}])
        (self.task / "job.json").write_text(json.dumps(self.job))
        guest = self.fake(values={(0, "output"): "v=1\r\n".encode("utf-16"), (0, "path"): b"C:\\tools\r\n",
                                  (0, "env"): b"\xef\xbb\xbfE=a'b\r\n", (0, "summary"): b"done"})
        self.supervise()
        status = read(self.task)
        self.assertEqual(status["outputs"], {"v": "1"})
        self.assertEqual([step.get("exit_code", "skipped") for step in status["steps"]], [0, 0, "skipped"])
        self.assertTrue((self.task / "step-0.log").read_text().endswith("--- Summary ---\ndone\n"))
        text = guest.files[f"{windows.GUEST_IN}\\step-1.ps1"].decode("utf-8-sig")
        self.assertIn(windows.script("y", {"E": "a'b", "V": "1"}, path=["C:\\tools"], values=1).decode("utf-8-sig"), text)
        self.assertNotIn("a'b", text)

    def test_an_unreadable_file_is_a_problem_of_the_step(self):
        for failing in ("guest-file-open", "guest-file-read"):
            def call(name, **_):
                if name == failing:
                    raise windows.GuestError("locked")
                return 7
            self.assertIn("in use", windows.read_values(Mock(call=call), 0)["problem"])


if __name__ == "__main__":
    unittest.main()
