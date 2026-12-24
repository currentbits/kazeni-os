"""Import a GitHub Actions job container, and run what the import writes for one in real shells."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from kazeni import workflow
from kazeni.actions_import import convert

JOB = """on: push
jobs:
  test:
    runs-on: ubuntu-latest
    container: %s
    steps:
      %s
"""


def imported(container, steps="- run: x", *, more=""):
    text = (JOB % (container, steps)).replace("    steps:", more + "    steps:")
    return convert(text.encode(), partial=True)


def native(*args, **options):
    result = imported(*args, **options)
    if not result["complete"]:
        raise AssertionError([row for row in result["report"] if row["required"]])
    return workflow.parse(result["yaml"].encode())["jobs"]


def required(result):
    return [note for row in result["report"] if row["required"] for note in row["notes"]]


class Translation(unittest.TestCase):
    def test_both_forms_and_the_options_that_have_an_equivalent(self):
        self.assertEqual(native("node:22")["test"]["container"], dict(image="docker.io/library/node:22"))
        found = native("{image: 'node:22', env: {A: b, EMPTY: ''}, options: '--init -u 1000:1000', ports: [80], volumes: [], "
                       "credentials: }")["test"]["container"]
        self.assertEqual(found, dict(image="docker.io/library/node:22", env=dict(A="b"), user="1000:1000"))
        self.assertIn("kazeni ci containers pull docker.io/library/node:22", str(imported("node:22")["report"]))

    def test_every_other_option_is_reported_on_its_own(self):
        result = imported("{image: a, options: '--cpus 2 --privileged --network=host', volumes: ['/a:/b'], "
                          "credentials: {username: a, password: b}}")
        text = " ".join(required(result))
        for expected in ("--cpus", "--privileged", "--network", "`volumes`", "`credentials`"):
            self.assertIn(expected, text)
        self.assertNotIn("container:", result["yaml"].replace("in a container:", ""))
        for container in ("${{ fromJSON('{}') }}", "docker://a", "{image: a, options: --user}", "{image: a, x: y}"):
            with self.subTest(container):
                self.assertFalse(imported(container)["complete"])

    def test_an_empty_image_means_no_container(self):
        for container in ("''", "{image: ''}"):
            self.assertNotIn("container", native(container, "- run: make")["test"])

    def test_a_matrix_keeps_its_references(self):
        more = "    strategy: {matrix: {node: ['20', '22']}}\n"
        result = imported("node:${{ matrix.node }}", more=more)
        self.assertIn("image: node:${{ matrix.node }}", result["yaml"])
        jobs = native("node:${{ matrix.node }}", more=more)
        self.assertEqual([job["container"]["image"].rpartition(":")[2] for job in jobs.values()], ["20", "22"])

    def test_warnings_about_the_guest_are_left_out(self):
        self.assertIn("missing_tool", str(convert((JOB % ("''", "- run: make")).encode(), partial=True)["report"]))
        self.assertNotIn("missing_tool", str(imported("gcc:14", "- run: make")["report"]))

    def test_services_need_no_ports(self):
        jobs = native("a", more="    services: {db: {image: postgres, ports: [5432]}, web: {image: b, ports: ['80:80']}}\n")
        self.assertEqual([service["ports"] for service in jobs["test"]["services"].values()], [[], []])


@unittest.skipUnless(shutil.which("dash") and shutil.which("bash"), "Needs Dash and Bash")
class Commands(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for tool in ("sed", "cat", "mktemp", "sleep"):
            (self.path / tool).symlink_to(shutil.which(tool))

    def tool(self, name, output):
        (self.path / name).write_text(f"#!/bin/sh\necho '{output}'\n")
        (self.path / name).chmod(0o755)

    def run_steps(self, steps, *, bash):
        """Run the commands as the runner does in an image with or without Bash."""
        for name, target in (("sh", "dash"), *([("bash", "bash")] if bash else [])):
            if not (self.path / name).exists():
                (self.path / name).symlink_to(shutil.which(target))
        shell = ["bash", "-eo", "pipefail"] if bash else ["sh", "-e"]
        return [subprocess.run([str(self.path / shell[0]), *shell[1:], "-c", step["run"]], capture_output=True, text=True,
                               env=dict(PATH=str(self.path), KAZENI_COMMIT="c0ffee", TMPDIR=str(self.path)))
                for step in native("a", steps)["test"]["steps"]]

    def test_shells_and_the_commit(self):
        steps = """- run: "false | cat; echo ${BASH_VERSION:+bash}"
      - run: "echo ${{ github.sha }} $GITHUB_SHA"
      - {run: "echo ${{ github.sha }} ${BASH_VERSION:+bash}", shell: sh}"""
        for bash in (True, False):
            with self.subTest(bash=bash):
                found = self.run_steps(steps, bash=bash)
                self.assertEqual([(result.returncode, result.stdout.strip()) for result in found],
                                 [(0, ""), (0, "c0ffee c0ffee"), (0, "c0ffee")], found)
        with self.subTest("needs Bash"):
            (self.path / "bash").unlink()
            result, = self.run_steps("- {run: 'echo $((1+1))', shell: bash}", bash=False)
            self.assertEqual((result.returncode, result.stdout), (1, ""))
            self.assertIn("needs Bash", result.stderr)
        result, = self.run_steps("- {run: 'echo $((1+1))', shell: bash}", bash=True)
        self.assertEqual((result.returncode, result.stdout), (0, "2\n"))

    def test_setup_actions_check_the_version_in_the_container(self):
        for action, option, tool, output, good, bad in (
                ("node", "node-version", "node", "v22.11.0", "22", "2"), ("node", "node-version", "node", "v22.11.0", "lts/*", "22.1"),
                ("python", "python-version", "python", "Python 3.12.1", "3.12.x", "3.1"),
                ("go", "go-version", "go", "go version go1.22.3 linux/amd64", "1.22", "1.2"),
                ("dotnet", "dotnet-version", "dotnet", "8.0.100 [/usr/share]\n9.0.1 [/usr/share]", "9.0.x", "0.1")):
            self.tool(tool, output)
            for version, code in ((good, 0), (bad, 1)):
                with self.subTest(tool=tool, version=version):
                    result, = self.run_steps(f"- {{uses: actions/setup-{action}@v5, with: {{{option}: '{version}'}}}}", bash=False)
                    self.assertEqual(result.returncode, code, result)
                    self.assertEqual("The container has" in result.stderr, bool(code))
            (self.path / tool).unlink()
            result, = self.run_steps(f"- {{uses: actions/setup-{action}@v5, with: {{{option}: '{good}'}}}}", bash=False)
            self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
