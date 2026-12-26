"""Artifacts passed between jobs, step options in a Linux guest and retries of failed jobs."""
import argparse
import contextlib
import hashlib
import io
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import guest_iso
from kazeni import ci, ci_cli, ci_guest, ci_retention, job_inputs, worker
from kazeni.controller import read, record
from test_ci import Project

FLOW = """version: 1
name: Package
triggers: [manual]
env:
  LEVEL: workflow
  SHARED: workflow
jobs:
  build:
    runs_on: linux-x64
    steps:
      - run: make
    artifacts:
      - name: app.bin
        path: out/app
  test:
    needs: [build]
    runs_on: linux-x64
    env:
      LEVEL: job
    inputs:
      - job: build
        name: app.bin
        path: dist/app
    steps:
      - run: make test
  lint:
    runs_on: linux-x64
    steps:
      - run: make lint
"""
APP = bytes(range(256)) * 9


def entry(content, path, **fields):
    return dict(job="build", name="app.bin", path=path, size=len(content),
                sha256=hashlib.sha256(content).hexdigest(), **fields)


class Runs(Project):
    def setUp(self):
        super().setUp()
        self.workflow.write_text(FLOW)
        self.git("commit", "-qam", "Package")
        self.manifest = ci.plan(self.repo)
        self.commit = self.manifest["commit"]
        self.configs = []

    def execute(self, outcomes=None, tamper=None, **options):
        """Run with a fake worker that stages inputs as the real one does and records their contents."""
        outcomes, started = outcomes or {}, []

        def start(commit, slot, *, task_id, expires_at, ci):
            name = ci["job"]
            started.append(name)
            self.configs.append(ci)
            task = self.owner.tasks / task_id
            (task / "vm").mkdir(parents=True, mode=0o700)
            task.chmod(0o700)
            (task / "owner").touch()
            job_inputs.stage(task, ci.get("inputs"))
            self.staged = [path.read_bytes() for path in sorted(task.glob("vm/inputs/*"))]
            shutil.rmtree(task / "vm")
            outcome = outcomes.get(name, "success")
            (task / "step-0.log").write_text("output of " + name)
            data = dict(id=task_id, mode="ci", ci_run=ci["run"], ci_job=name, state="closed", commit=commit,
                        outcome=outcome, steps=[dict(name="Make", exit_code=0, finished_at=1)], cleanup="complete",
                        closed_at=time.time(), artifacts=[])
            if name == "build" and outcome == "success":
                (task / "artifact-0.bin").write_bytes(APP)
                data["artifacts"] = [dict(name="app.bin", size=len(APP), sha256=hashlib.sha256(APP).hexdigest())]
                if tamper:
                    tamper(task / "artifact-0.bin")
            record(task, data)

        with (patch.object(self.owner, "prepare", return_value=self.commit),
              patch.object(self.owner, "_start", side_effect=start), patch.object(ci.time, "sleep")):
            return started, self.engine.run(self.manifest, **options)

    def test_verified_artifact_and_merged_environment_reach_the_consumer(self):
        started, run = self.execute()
        self.assertEqual((started, run["state"]), (["build", "lint", "test"], "success"))
        config = self.configs[-1]
        self.assertEqual(config["inputs"], [entry(APP, "dist/app", file="artifact-0.bin",
                                                  task_id=run["jobs"]["build"]["task_id"])])
        self.assertEqual(self.staged, [APP])
        self.assertEqual(config["spec"]["env"], dict(LEVEL="job", SHARED="workflow"))
        self.assertEqual(self.configs[0]["spec"]["env"], dict(LEVEL="workflow", SHARED="workflow"))
        self.assertNotIn("inputs", self.configs[0])
        self.assertNotIn("env", run["workflow"]["jobs"]["build"])

    def test_changed_or_removed_artifact_fails_the_consumer_before_it_starts(self):
        for tamper, message in ((lambda path: path.write_bytes(APP[::-1]), "integrity"),
                                (lambda path: path.unlink(), "removed"),
                                (lambda path: (path.unlink(), path.symlink_to("step-0.log")), "unreadable")):
            with self.subTest(message=message):
                started, run = self.execute(tamper=tamper)
                self.assertEqual(started, ["build", "lint"])
                self.assertEqual((run["state"], run["jobs"]["test"]["state"]), ("failed", "failed"))
                self.assertIn("Input 1 (app.bin from build)", run["jobs"]["test"]["error"])
                self.assertIn(message, run["jobs"]["test"]["error"])

    def test_combined_inputs_are_bounded(self):
        with patch.object(job_inputs, "MAX_TOTAL", len(APP) - 1):
            _, run = self.execute()
        self.assertIn("Inputs exceed", run["jobs"]["test"]["error"])

    def test_worker_stage_detects_a_change_after_the_launch(self):
        task, source = (self.owner.tasks / (letter * 24) for letter in "ab")
        (task / "vm").mkdir(parents=True)
        source.mkdir()
        (source / "artifact-0.bin").write_bytes(APP + b"!")
        with self.assertRaisesRegex(ValueError, "changed or was removed before the job started"):
            job_inputs.stage(task, [entry(APP, "dist/app", task_id=source.name, file="artifact-0.bin")])

    def test_job_with_inputs_cannot_run_alone(self):
        with self.assertRaisesRegex(ValueError, "cannot run on its own"):
            ci.single_job(self.manifest, "test")
        self.assertEqual(list(ci.single_job(self.manifest, "build")["workflow"]["jobs"]), ["build"])

    def test_retry_reuses_successes_and_reruns_the_rest(self):
        _, first = self.execute({"lint": "failed", "test": "expired"})
        started, second = self.execute({"lint": "failed"}, retry_of=first["id"], failed_only=True)
        self.assertEqual(started, ["test", "lint"])
        self.assertEqual(self.staged, [])  # lint ran last
        self.assertEqual(second["jobs"]["build"]["reused_from"], first["id"])
        self.assertEqual(second["retry_of"], first["id"])
        self.assertNotIn("reused_from", second["jobs"]["test"])
        self.assertEqual(self.engine.artifact(second["id"], "build", "app.bin"), APP)
        logs = list(self.engine.logs(second["id"], "build"))
        self.assertIn("Reused from run " + first["id"], logs)
        self.assertIn("output of build", logs)
        started, third = self.execute(retry_of=second["id"], failed_only=True)
        self.assertEqual((started, third["state"]), (["lint"], "success"))
        # The record names the run that executed each job, not the retry in between.
        self.assertEqual({name: job.get("reused_from") for name, job in third["jobs"].items()},
                         dict(build=first["id"], test=second["id"], lint=None))
        with self.assertRaisesRegex(ValueError, "nothing to retry"):
            self.execute(retry_of=third["id"], failed_only=True)

    def test_retry_reruns_skipped_and_cancelled_jobs(self):
        _, first = self.execute({"build": "cancelled"})
        self.assertEqual(first["jobs"]["test"]["state"], "skipped")
        started, second = self.execute(retry_of=first["id"], failed_only=True)
        self.assertEqual((started, second["state"]), (["build", "test"], "success"))
        self.assertEqual(second["jobs"]["lint"]["reused_from"], first["id"])

    def test_retry_refuses_anything_that_differs(self):
        _, first = self.execute({"lint": "failed"})
        runs = len(self.engine.list())
        original = self.manifest
        for field, value in (("commit", "f" * 40), ("workflow_sha256", "0" * 64)):
            self.manifest = dict(original, **{field: value})
            with patch.object(self, "commit", self.manifest["commit"]), \
                    self.assertRaisesRegex(ValueError, "commit or workflow differs"):
                self.execute(retry_of=first["id"], failed_only=True)
        self.manifest = original
        with (patch.object(ci.ci_deps, "prepare", return_value={"tool": "a" * 64}),
              self.assertRaisesRegex(ValueError, "Dependency pins changed")):
            self.execute(retry_of=first["id"], failed_only=True)
        guest_iso.write(self.image, date="2026122500000000")
        with self.assertRaisesRegex(ValueError, "runner image changed"):
            self.execute(retry_of=first["id"], failed_only=True)
        guest_iso.write(self.image)
        with self.assertRaisesRegex(ValueError, "Choose a run"):
            self.execute(failed_only=True)
        self.assertEqual(len(self.engine.list()), runs)

    def test_retry_needs_no_image_for_a_platform_that_is_reused(self):
        _, first = self.execute({"lint": "failed"})
        path = self.engine.directory(first["id"])
        saved = read(path)
        saved["images"]["windows-x64"] = "b" * 64
        saved["workflow"]["jobs"]["build"]["runs_on"] = "windows-x64"
        record(path, saved)
        self.manifest = dict(self.manifest, workflow=saved["workflow"])
        with patch("kazeni.windows_images.select", side_effect=AssertionError("No Windows guest would start")):
            started, second = self.execute(retry_of=first["id"], failed_only=True)
        self.assertEqual((started, second["state"]), (["lint"], "success"))
        self.assertEqual(second["images"], saved["images"])

    def test_retry_failed_from_the_command_line(self):
        _, first = self.execute({"lint": "failed"})
        parser = argparse.ArgumentParser()
        ci_cli.configure(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["ci", "retry", first["id"], "--failed", "--image", str(self.image)])
        args.repo, args.state_dir = self.repo, self.engine.owner.tasks.parent
        with patch.object(ci.CI, "run", return_value=dict(first, state="success")) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ci_cli.main(args), 0)
        self.assertEqual((run.call_args.kwargs["retry_of"], run.call_args.kwargs["failed_only"]), (first["id"], True))
        _, second = self.execute(retry_of=first["id"], failed_only=True)
        self.assertEqual(ci_cli.summary(second)["reused"], dict(build=first["id"], test=first["id"]))
        self.assertNotIn("reused", ci_cli.summary(first))

    def age(self, run, days):
        path = self.engine.directory(run["id"])
        data = read(path)
        record(path, data, created_at=data["created_at"] - days * 86400, closed_at=data["closed_at"] - days * 86400)
        for job in run["jobs"].values():
            task = self.owner.path(job["task_id"])
            if read(task)["ci_run"] == run["id"]:
                record(task, read(task), closed_at=time.time() - days * 86400 - 60)

    def test_retention_keeps_reused_outputs_until_the_retry_expires(self):
        _, first = self.execute({"lint": "failed"})
        _, second = self.execute(retry_of=first["id"], failed_only=True)
        self.age(first, 90)
        policy = ci_retention.Policy(enabled=True, days=30, keep=1)
        ci_retention.save_settings(self.engine, policy, previous=ci_retention.Policy())
        report = ci_retention.enforce(self.engine)
        self.assertEqual([item.run_id for item in report.runs], [first["id"]])
        self.assertEqual(report.files, 1)  # only the log of the job that ran again
        self.assertEqual(self.engine.artifact(second["id"], "build", "app.bin"), APP)
        self.age(second, 60)
        self.execute()
        self.assertGreaterEqual(ci_retention.enforce(self.engine).files, 3)
        with self.assertRaisesRegex(ValueError, "hash and size remain"):
            self.engine.artifact(second["id"], "build", "app.bin")

    def test_retry_says_that_retention_removed_an_artifact(self):
        _, first = self.execute({"lint": "failed"})
        (self.owner.path(first["jobs"]["build"]["task_id"]) / "artifact-0.bin").unlink()
        with self.assertRaisesRegex(ValueError, "Cannot reuse job build, artifact app.bin: .*Retention"):
            self.execute(retry_of=first["id"], failed_only=True)
        started, _ = self.execute(retry_of=first["id"])
        self.assertEqual(started, ["build", "lint", "test"])


class Guest:
    """Execute the fixed guest commands in a local directory. Stands in for the VM and its user services."""

    def __init__(self, checkout, *, real=False):
        self.checkout, self.real, self.units, self.commands = checkout, real, {}, []
        self.stop = lambda: None

    def check(self):
        self.stop()

    def send(self, op, *, command):
        self.check()
        self.commands.append(command)
        args = shlex.split(command) if not command.startswith("systemctl") else ["systemctl"]
        if args[0] == "/usr/bin/systemd-run" and not self.real:
            unit = next(arg for arg in args if arg.startswith("--unit=")).partition("=")[2]
            self.units[unit] = subprocess.Popen(args[args.index("/usr/bin/python3"):], cwd=self.checkout,
                                                start_new_session=True)
            return dict(ok=True, exit_code=0, output="")
        if args[0] == "systemctl" and not self.real:
            process, = (self.units[unit] for unit in self.units if unit in command)
            subprocess.run(["pkill", "-KILL", "-s", str(process.pid)])
            process.wait()
            return dict(ok=True, exit_code=0, output="")
        result = subprocess.run(["bash", "-c", command], cwd=self.checkout, capture_output=True, text=True, timeout=20)
        return dict(ok=True, exit_code=result.returncode, output=result.stdout)


def user_services():
    try:
        return subprocess.run(["systemd-run", "--user", "--quiet", "--collect", "true"],
                              capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class LinuxGuest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout, self.task = self.root / "checkout", self.root / "task"
        (self.checkout / "sub dir").mkdir(parents=True)
        self.task.mkdir()
        self.guest = Guest(self.checkout)
        self.addCleanup(self.clean)

    def clean(self):
        for process in self.guest.units.values():
            process.wait()
        for command in self.guest.commands:
            if match := re.fullmatch(r"mkdir -m 700 -- (/tmp/kazeni-ci-[0-9a-f]{32})", command):
                shutil.rmtree(match[1], ignore_errors=True)

    def fast(self):
        return patch.object(ci_guest, "MINUTE", 1.5)

    def run_steps(self, *steps, artifacts=(), **job):
        steps = [dict(name=f"S{index}", **step) for index, step in enumerate(steps)]
        ci_guest.run_steps(self.guest, self.task, {}, dict(job, steps=steps, artifacts=list(artifacts)))
        return read(self.task)["steps"]

    def log(self, index):
        return (self.task / f"step-{index}.log").read_text()

    def test_environment_and_directory_reach_the_step_as_data(self):
        value = "a'b\"; $(exit 9) `exit 9` é\n--"
        self.run_steps(dict(run='printf %s "$VALUE"; printf %s "$LEVEL" >&2; pwd', working_directory="sub dir",
                            env=dict(VALUE=value, LEVEL="step")),
                       dict(run='printf %s "$LEVEL-${VALUE-unset}-$EMPTY-"; pwd'), env=dict(LEVEL="job", EMPTY=""))
        self.assertEqual(self.log(0), f"{value}step{self.checkout}/sub dir\n")
        self.assertEqual(self.log(1), f"job-unset--{self.checkout}\n")
        self.assertFalse(any("exit 9" in command or "sub dir" in command for command in self.guest.commands))

    def test_large_environment_fits(self):
        env = {f"NAME_{index}": "x" * 4096 for index in range(64)}
        self.run_steps(dict(run='printf %s "${#NAME_63}"', env=env))
        self.assertEqual(self.log(0), "4096")

    def test_working_directory_never_follows_a_link(self):
        (self.root / "outside").mkdir()
        (self.checkout / "link").symlink_to(self.root / "outside")
        (self.checkout / "file").touch()
        for path in ("link", "link/x", "file", "missing", "sub dir/missing"):
            with self.subTest(path=path), self.assertRaisesRegex(RuntimeError, "Step 1 exited with code 1"):
                self.run_steps(dict(run="touch escaped", working_directory=path))
            self.assertIn("Check its working directory", self.log(0))
        self.assertEqual(list((self.root / "outside").iterdir()), [])

    def test_conditions_and_tolerated_failures(self):
        with self.assertRaisesRegex(RuntimeError, "Step 4 exited with code 8"):
            self.run_steps(dict(run="exit 5", continue_on_error=True), dict(run="true"),
                           {"run": "true", "if": "failure"}, dict(run="exit 8"), dict(run="touch never"),
                           {"run": "echo cleanup", "if": "failure"}, {"run": "exit 3", "if": "always"},
                           artifacts=[dict(name="x", path="file")])
        status = read(self.task)
        self.assertEqual([step.get("exit_code", "skipped") for step in status["steps"]],
                         [5, 0, "skipped", 8, "skipped", 0, 3])
        self.assertTrue(status["steps"][0]["continued"])
        self.assertEqual(self.log(5), "cleanup\n")
        self.assertFalse((self.checkout / "never").exists())
        self.assertEqual(status["artifacts"], [])

    def test_background_processes_outlive_their_step(self):
        started = time.monotonic()
        self.run_steps(dict(run="(sleep 6; echo late; touch survived) & echo started"),
                       dict(run="test ! -e survived; echo next"))
        self.assertLess(time.monotonic() - started, 5.5)
        self.assertEqual((self.log(0), self.log(1)), ("started\n", "next\n"))
        end = time.monotonic() + 10
        while not (self.checkout / "survived").exists() and time.monotonic() < end:
            time.sleep(.1)
        self.assertEqual(self.log(0), "started\n")

    @unittest.skipUnless(user_services(), "No systemd user services")
    def test_background_processes_outlive_their_unit_step(self):
        self.guest.real = True
        self.run_steps(dict(run="(sleep 4; touch survived) >/dev/null 2>&1 &"), dict(run="test ! -e survived; sleep 6"))
        self.assertTrue((self.checkout / "survived").exists())

    def test_a_step_that_ends_just_before_its_limit_succeeds(self):
        with self.fast():
            steps = self.run_steps(dict(run="(sleep 4; touch survived) & sleep .7", timeout_minutes=1))
        self.assertEqual(steps[0]["exit_code"], 0)
        time.sleep(3)
        self.assertTrue((self.checkout / "survived").exists())

    def test_killing_the_process_group_ends_only_the_step(self):
        # Bash may finish its exit before it acts on the signal.
        steps = self.run_steps(dict(run="trap 'kill 0' EXIT; sleep 60 & echo started", continue_on_error=True))
        self.assertIn(steps[0]["exit_code"], (0, 143))
        self.assertEqual(self.log(0), "started\n")

    def test_step_limit_stops_the_step_and_keeps_its_output(self):
        with self.fast(), self.assertRaisesRegex(RuntimeError, "Step 1 reached its 1-minute limit"):
            self.run_steps(dict(run="echo begun; sleep 60; touch late", timeout_minutes=1),
                           {"run": "echo after", "if": "always"})
        step = read(self.task)["steps"][0]
        self.assertEqual((step["exit_code"], step["timed_out"]), (124, True))
        self.assertEqual(self.log(0), "begun\n\n[Kazeni stopped this step at its 1-minute limit]\n")
        self.assertEqual(self.log(1), "after\n")
        self.assertFalse((self.checkout / "late").exists())
        # A tolerated timeout does not fail the job.
        with self.fast():
            steps = self.run_steps(dict(run="sleep 60", timeout_minutes=1, continue_on_error=True))
        self.assertTrue(steps[0]["timed_out"] and steps[0]["continued"])

    def test_cancellation_and_deadline_skip_always_steps(self):
        for reason in ("cancelled", "expired"):
            started = time.monotonic()

            def stop():
                if time.monotonic() > started + .5:
                    raise worker.Stopped(reason)
            self.guest.stop = stop
            with self.subTest(reason=reason), self.assertRaisesRegex(worker.Stopped, reason):
                self.run_steps(dict(run="sleep 2"), {"run": "touch always", "if": "always"})
            self.assertLess(time.monotonic() - started, 2)
        self.assertFalse((self.checkout / "always").exists())

    @unittest.skipUnless(user_services(), "No user service manager")
    def test_step_limit_stops_detached_processes(self):
        self.guest.real = True
        late = self.checkout / "late"
        with self.fast(), self.assertRaisesRegex(RuntimeError, "limit"):
            self.run_steps(dict(run="(setsid bash -c 'sleep 3; touch late' &) ; sleep 60", timeout_minutes=1))
        time.sleep(3)
        self.assertFalse(late.exists())

    def place(self, *files):
        directory = self.task / "vm/inputs"
        directory.mkdir(parents=True, exist_ok=True)
        entries = []
        for index, (path, content) in enumerate(files):
            (directory / str(index)).write_bytes(content)
            entries.append(entry(content, path))
        ci_guest.install_artifacts(self.guest, self.task, entries)

    def test_inputs_are_placed_as_new_files(self):
        large = os.urandom(ci_guest.UPLOAD * 2 + 7)
        self.place(("dist/new dir/app.exe", large), ("sub dir/empty", b""))
        self.assertEqual((self.checkout / "dist/new dir/app.exe").read_bytes(), large)
        self.assertEqual((self.checkout / "sub dir/empty").read_bytes(), b"")

    def test_inputs_never_overwrite_or_follow_links(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret").write_text("keep")
        (self.checkout / "tracked").write_text("committed")
        (self.checkout / "link").symlink_to(outside)
        (self.checkout / "alias").symlink_to(outside / "secret")
        (self.checkout / "dangling").symlink_to(outside / "created")
        for path, message in (("tracked", "already exists"), ("sub dir", "already exists"),
                              ("alias", "already exists"), ("dangling", "already exists"),
                              ("link/new", "follows a link"), ("tracked/new", "follows a link or a file")):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                self.place((path, b"replacement"))
        self.assertEqual((self.checkout / "tracked").read_text(), "committed")
        self.assertEqual({path.name: path.read_text() for path in outside.iterdir()}, {"secret": "keep"})

    def test_guest_checks_the_bytes_it_received(self):
        directory = self.task / "vm/inputs"
        directory.mkdir(parents=True)
        (directory / "0").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "integrity check in the guest"):
            ci_guest.install_artifacts(self.guest, self.task, [entry(b"built", "app")])
        self.assertFalse((self.checkout / "app").exists())
