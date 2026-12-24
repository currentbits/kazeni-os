"""Registered Windows images: private records, descriptions, expiry and untrusted guest answers."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import (ci, ci_api, ci_cli, ci_dispatch, controller, objective_ci, objective_queue, objective_resume,
                    objectives, repair_verify, vm, windows, windows_images as images, worker)
from kazeni.controller import read, record
from tests import test_objective_automation, test_objective_resume, test_repair_verify
from tests.test_windows import Harness

NOW = 1_800_000_000
DAY = 86400
CHECKS = {"git": dict(label="Git", check="git --version"), "dotnet": dict(label=".NET", check="dotnet --version"),
          "cpp": dict(label="Visual C++", check="vswhere && cmake --version")}
REPORT = dict(edition="Microsoft Windows Server 2022 Standard Evaluation", build="10.0.20348", evaluation=True,
              minutes=100 * 1440, tools=[dict(name="cpp", output="18.13.2 cmake version 4.1.0"),
                                         dict(name="git", output="git version 2.56.1.windows.2")])


def answer(**changes):
    return b"KAZENI-IMAGE " + json.dumps(dict(REPORT, **changes)).encode() + b"\r\n"


def describe(path, **changes):
    info = path.stat()
    images.write_description(path, dict(dict(
        version=1, edition="Windows Server 2022", build="10.0.20348", tools=[dict(name="Git", version="2.56.1")],
        built_at=NOW, evaluation=True, expires_at=NOW + 100 * DAY, size=info.st_size, mtime_ns=info.st_mtime_ns,
        sha256=ci.digest(path)), **changes))


class Images(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.base = self.root / "state"
        self.base.mkdir(mode=0o700)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.image = self.make("windows.qcow2")
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(images.VARIABLE, None)
        self.enterContext(patch.object(images.time, "time", return_value=NOW))

    def make(self, name, size="1M"):
        path = self.root / name
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", path, size], check=True)
        return path


class Registry(Images):
    def test_add_list_default_and_remove_keep_the_file(self):
        self.assertEqual(images.listing(self.base), [])
        with self.assertRaisesRegex(images.Unavailable, "ci images add"):
            images.select(self.base, self.repo)
        describe(self.image)
        row = images.add(self.base, "main", self.image)
        self.assertEqual((row["state"], row["days_left"], row["default"], row["active"]), ("ready", 100, True, True))
        self.assertEqual(row["tools"], [dict(name="Git", version="2.56.1")])
        other = self.make("other.qcow2")
        self.assertEqual(images.add(self.base, "other", other)["state"], "undescribed")
        self.assertEqual(images.select(self.base, self.repo), self.image)
        images.set_default(self.base, "other")
        self.assertEqual(images.select(self.base, self.repo), other)
        self.assertEqual((self.base / images.REGISTRY).stat().st_mode & 0o777, 0o600)
        images.remove(self.base, "other")
        self.assertTrue(other.exists())
        self.assertTrue(images.description_path(self.image).exists())
        with self.assertRaisesRegex(images.Unavailable, "ci images default"):
            images.select(self.base, self.repo)
        for call in (images.show, images.set_default, images.remove):
            with self.assertRaisesRegex(ValueError, "No Windows image"):
                call(self.base, "other")

    def test_refuses_bad_names_files_and_a_reused_name(self):
        for name in ("", "../x", "a b", ".x", "x" * 65, images.VARIABLE):
            with self.subTest(name=name), self.assertRaises(ValueError):
                images.add(self.base, name, self.image)
        text = self.root / "text"
        text.write_text("not an image")
        for path in (text, self.root / "missing", self.root):
            with self.subTest(path=path), self.assertRaises(ValueError):
                images.add(self.base, "bad", path)
        images.add(self.base, "main", self.image)
        with self.assertRaisesRegex(ValueError, "another file"):
            images.add(self.base, "main", self.make("other.qcow2"))
        with patch.object(images, "MAX_IMAGES", 1), self.assertRaisesRegex(ValueError, "At most 1"):
            images.add(self.base, "more", self.image)

    def test_refuses_public_state_links_and_damaged_records(self):
        images.add(self.base, "main", self.image)
        registry = self.base / images.REGISTRY
        good = registry.read_bytes()
        for data in (b"[]", b"{", b'{"version":1,"default":"x","images":{}}',
                     good.replace(str(self.image).encode(), b"relative")):
            registry.write_bytes(data)
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "registry is damaged"):
                images.listing(self.base)
        registry.write_bytes(good)
        registry.chmod(0o644)
        with self.assertRaises(PermissionError):
            images.listing(self.base)
        registry.unlink()
        registry.symlink_to(self.root / "elsewhere")
        with self.assertRaises(OSError):
            images.listing(self.base)
        registry.unlink()
        self.base.chmod(0o755)
        with self.assertRaises(PermissionError):
            images.add(self.base, "main", self.image)

    def test_environment_variable_wins_and_needs_no_description(self):
        images.add(self.base, "main", self.image)
        other = self.make("other.qcow2")
        os.environ[images.VARIABLE] = str(other)
        self.assertEqual(images.select(self.base, self.repo), other)
        self.assertEqual([(row["name"], row["active"]) for row in images.listing(self.base)],
                         [(images.VARIABLE, True), ("main", False)])
        for value in ("relative.qcow2", str(self.root / "missing")):
            os.environ[images.VARIABLE] = value
            with self.subTest(value=value), self.assertRaisesRegex(images.Unavailable, images.VARIABLE):
                images.select(self.base, self.repo)
        os.environ[images.VARIABLE] = ""
        self.assertEqual(images.select(self.base, self.repo), self.image)

    def test_image_inside_the_repository_is_refused(self):
        inside = self.repo / "windows.qcow2"
        self.image.rename(inside)
        images.add(self.base, "main", inside)
        with self.assertRaisesRegex(images.Unavailable, "outside the repository"):
            images.select(self.base, self.repo)

    def test_warns_before_expiry_and_refuses_after_it(self):
        images.add(self.base, "main", self.image)
        for left, state, days, message in ((15 * DAY, "ready", 15, None), (14 * DAY, "expiring", 14, "in 14 days"),
                                           (DAY, "expiring", 1, "in 1 day,"), (60, "expiring", 0, "less than a day"),
                                           (0, "expired", 0, "would shut down"), (-DAY, "expired", 0, "expired on")):
            with self.subTest(left=left):
                describe(self.image, expires_at=NOW + left)
                row = images.show(self.base, "main")
                self.assertEqual((row["state"], row["days_left"]), (state, days))
                self.assertIn(message, row["message"]) if message else self.assertIsNone(row["message"])
                if state == "expired":
                    for call in (lambda: images.select(self.base, self.repo),
                                 lambda: images.recheck(self.base, self.image)):
                        with self.assertRaisesRegex(images.Unavailable, "expired on"):
                            call()
                else:
                    images.select(self.base, self.repo)
                    images.recheck(self.base, self.image)
        describe(self.image, evaluation=False, expires_at=None)
        self.assertEqual(images.show(self.base, "main")["state"], "ready")
        self.assertIsNone(images.show(self.base, "main")["days_left"])

    def test_an_unreadable_image_does_not_reveal_its_path(self):
        jobs = {"a": {"runs_on": "windows-x64"}}
        failure = PermissionError(13, "Permission denied", "/srv/private-name.qcow2")
        with patch.object(images, "select", return_value=self.image), \
                patch.object(images.windows, "check_image", side_effect=failure):
            with self.assertRaises(images.Unavailable) as caught:
                images.require(self.base, self.repo, jobs)
        self.assertEqual(str(caught.exception), "The Windows image cannot be used: Permission denied")

    def test_recheck_accepts_whatever_selection_accepted(self):
        images.add(self.base, "old", self.image)
        os.utime(self.image, ns=(1, 1))
        with self.assertRaisesRegex(images.Unavailable, "changed after it was registered"):
            images.recheck(self.base, self.image)
        with patch.dict(os.environ, {images.VARIABLE: str(self.image)}):
            images.recheck(self.base, images.select(self.base, self.repo))
        images.add(self.base, "new", self.image)
        images.set_default(self.base, "new")
        images.recheck(self.base, images.select(self.base, self.repo))

    def test_reports_changed_and_missing_images_without_reading_them(self):
        describe(self.image)
        images.add(self.base, "main", self.image)
        with patch.object(images.ci, "digest") as digest:
            self.assertEqual(images.show(self.base, "main")["state"], "ready")
            os.utime(self.image, ns=(1, 1))
            self.assertEqual(images.show(self.base, "main")["state"], "changed")
            with self.assertRaisesRegex(images.Unavailable, "changed after it was registered"):
                images.select(self.base, self.repo)
            digest.assert_not_called()
        # The same contents with a new time are recognised once, when the owner adds the image again.
        self.assertEqual(images.add(self.base, "main", self.image)["state"], "ready")
        with self.image.open("r+b") as stream:
            stream.seek(-1, os.SEEK_END)
            stream.write(b"x")
        with self.assertRaisesRegex(ValueError, "belongs to another file"):
            images.add(self.base, "main", self.image)
        self.image.unlink()
        self.assertEqual(images.show(self.base, "main")["state"], "missing")
        with self.assertRaisesRegex(images.Unavailable, "missing"):
            images.select(self.base, self.repo)

    def test_untrusted_descriptions_are_ignored_and_reported(self):
        images.add(self.base, "main", self.image)
        path = images.description_path(self.image)
        describe(self.image)
        good = json.loads(path.read_bytes())
        for change in (dict(edition="x" * 129), dict(edition="a\x1b[31m"), dict(build="ten"), dict(tools={}),
                       dict(tools=[dict(name="Git", version="<b>")]), dict(tools=[dict(name="Git")]),
                       dict(tools=good["tools"] * 33), dict(expires_at="never"), dict(expires_at=10 ** 15),
                       dict(built_at=True), dict(version=2), dict(extra=1), dict(sha256="0")):
            path.write_text(json.dumps(dict(good, **change)))
            with self.subTest(change=change):
                row = images.show(self.base, "main")
                self.assertEqual((row["state"], row["edition"]), ("undescribed", None))
                self.assertIn("Invalid", row["message"])
        path.write_text("[" * 20000)
        self.assertIn("too large", images.show(self.base, "main")["message"])
        path.write_text(json.dumps(good))
        path.chmod(0o666)
        self.assertIn("only you can change", images.show(self.base, "main")["message"])
        path.unlink()
        path.symlink_to(self.root / "secret")
        self.assertEqual(images.show(self.base, "main")["state"], "undescribed")
        path.unlink()
        os.mkfifo(path)
        self.assertEqual(images.show(self.base, "main")["state"], "undescribed")

    def test_digest_is_read_again_only_after_a_change(self):
        os.utime(self.image, (time.time() + 3600,) * 2)  # A time in the future does not matter.
        images.digest(self.base, self.image)
        if (self.base / images.DIGESTS).exists():  # A file that has just changed is not remembered.
            self.assertNotIn(str(self.image), json.loads((self.base / images.DIGESTS).read_text()))
        time.sleep(.1)
        with patch.object(images.ci, "digest", side_effect=ci.digest) as digest:
            first = images.digest(self.base, self.image)
            self.assertEqual(images.digest(self.base, self.image), first)
            self.assertEqual(digest.call_count, 1)
            before = self.image.stat()
            time.sleep(.02)  # Linux records the change time in ticks of a few milliseconds.
            with self.image.open("r+b") as stream:
                stream.seek(-1, os.SEEK_END)
                stream.write(b"x")
            os.utime(self.image, ns=(before.st_atime_ns, before.st_mtime_ns))  # A restored time does not hide it.
            self.assertNotEqual(images.digest(self.base, self.image), first)
            (self.base / images.DIGESTS).write_text("damaged")
            images.digest(self.base, self.image)
            self.assertEqual(digest.call_count, 3)

        def change(path):
            os.utime(path, ns=(5, 5))
            return "0" * 64
        (self.base / images.DIGESTS).unlink()
        with patch.object(images.ci, "digest", side_effect=change), self.assertRaisesRegex(ValueError, "while it was read"):
            images.digest(self.base, self.image)


class Interfaces(Images):
    def setUp(self):
        super().setUp()
        self.engine = ci.CI(self.repo, image=self.root / "iso", state_dir=self.base)
        describe(self.image, expires_at=NOW + 5 * DAY)

    def cli(self, *arguments):
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--repo", type=Path, default=self.repo)
        ci_cli.configure(parser.add_subparsers())
        output = io.StringIO()
        with redirect_stdout(output):
            code = ci_cli.main(parser.parse_args(["ci", "--state-dir", str(self.base), "images", *arguments]))
        self.assertEqual(code, 0)
        return json.loads(output.getvalue())

    def test_command_line(self):
        self.assertEqual(self.cli("list"), [])
        self.assertEqual(self.cli("add", "main", str(self.image))["days_left"], 5)
        self.assertEqual(self.cli("show", "main")["path"], str(self.image))
        self.assertEqual(self.cli("default", "main")["state"], "expiring")
        self.assertEqual(len(self.cli("list")), 1)
        self.assertTrue(self.cli("remove", "main")["removed"])
        self.assertTrue(self.image.exists())

    def test_run_warns_after_its_first_line(self):
        images.add(self.base, "main", self.image)
        for platform, expected in (("windows-x64", "expires in 5 days"), ("linux-x64", "")):
            errors = io.StringIO()
            with redirect_stderr(errors):
                ci_cli.warn(self.engine, dict(workflow=dict(jobs=dict(a=dict(runs_on=platform)))))
            self.assertIn(expected, errors.getvalue())
            self.assertEqual(bool(expected), bool(errors.getvalue()))

    def test_http_and_mcp_read_without_paths(self):
        images.add(self.base, "main", self.image)
        with ci_api.Service(self.engine) as service:
            result = service.call("images", {})
            row, = result["images"]
            self.assertEqual((row["name"], row["days_left"], row["state"]), ("main", 5, "expiring"))
            self.assertNotIn(str(self.root), json.dumps(result))
            with self.assertRaises(ValueError):
                service.call("images", {"path": "/tmp"})
            self.assertTrue(ci_api.MCPServer(service).tools["ci_images"]["annotations"]["readOnlyHint"])
        self.assertIn(("GET", r"/images", "images"), ci_api.ROUTES)

    def test_worker_platforms_leave_out_an_expired_image(self):
        images.add(self.base, "main", self.image)
        self.assertIn("windows-x64", ci_dispatch.platforms(self.engine))
        describe(self.image, expires_at=NOW)
        self.assertNotIn("windows-x64", ci_dispatch.platforms(self.engine))

    def test_panel_shows_the_active_image_and_its_warning(self):
        try:
            from kazeni.ci_panel import describe_images
        except ModuleNotFoundError:
            self.skipTest("PySide6 is not installed")
        self.assertEqual(describe_images([]), ("", ""))
        images.add(self.base, "main", self.image)
        text, details = describe_images(images.listing(self.base))
        self.assertIn("main  ·  Windows Server 2022  ·  5 days left  ·  Git 2.56.1", text)
        self.assertIn("Build a new image before then", text)
        self.assertIn(str(self.image), details)
        self.image.unlink()
        self.assertIn("main  ·  Missing", describe_images(images.listing(self.base))[0])
        images.add(self.base, "other", self.make("other.qcow2"))
        images.remove(self.base, "main")
        self.assertIn("None selected", describe_images(images.listing(self.base))[0])

    def test_queued_job_is_refused_when_the_image_expires_before_launch(self):
        task = self.engine.owner.tasks / ("e" * 24)
        task.mkdir()
        describe(self.image, expires_at=NOW)
        record(task, {}, mode="ci", platform="windows-x64", commit="a" * 40, created_at=NOW, expires_at=NOW + 90,
               image_identity=ci.image_identity(self.image))
        with (patch.object(worker.scheduler, "reserve", return_value=(Mock(), None)),
              patch.object(worker.signal, "signal"), patch.object(worker, "snapshot"),
              patch.object(windows, "launch") as launch):
            worker.run(task, self.repo, self.image, False, 0)
            self.assertIn("evaluation expired", read(task)["error"])
            self.image.unlink()
            task = self.engine.owner.tasks / ("f" * 24)
            task.mkdir()
            record(task, {}, mode="ci", platform="windows-x64", commit="a" * 40, created_at=NOW, expires_at=NOW + 90,
                   image_identity=[1, 2, 3, 4])
            worker.run(task, self.repo, self.image, False, 0)
        launch.assert_not_called()
        self.assertEqual(read(task)["error"], "The runner image cannot be used: No such file or directory")


class Describe(Harness):
    def setUp(self):
        super().setUp()
        self.image = self.task / "windows.qcow2"
        self.image.write_bytes(b"image")

    def run_describe(self, code=0, output=None, **options):
        self.guest_agent = self.fake(report=(code, answer() if output is None else output), **options)
        with (patch.object(windows, "launch", return_value=self.guest) as launch, patch.object(vm, "stop") as stop,
              patch.object(images.time, "time", return_value=NOW)):
            try:
                return images.describe(self.image, CHECKS, self.work)
            finally:
                launch.assert_called_once_with(self.work, self.image)
                stop.assert_called_once_with(self.guest)

    def test_asks_the_guest_and_writes_bounded_facts(self):
        before = self.image.read_bytes(), self.image.stat().st_mtime_ns
        value = self.run_describe()
        self.assertEqual(value["tools"], [dict(name="Git", version="2.56.1"), dict(name="Visual C++", version="18.13.2")])
        self.assertEqual(value["expires_at"], NOW + 100 * DAY)
        self.assertEqual(images.read_description(self.image), value)
        self.assertEqual(images._view(self.image, now=NOW)["state"], "ready")
        self.assertEqual((self.image.read_bytes(), self.image.stat().st_mtime_ns), before)
        self.assertEqual(images.description_path(self.image).stat().st_mode & 0o777, 0o600)
        # The checks travel in a file, never on a command line.
        self.assertEqual(self.guest_agent.execs, [["-File", images.GUEST_SCRIPT]])
        self.assertEqual(json.loads(self.guest_agent.files[images.GUEST_CHECKS])[0], dict(name="git", check="git --version"))

    def test_other_licences_do_not_expire(self):
        self.assertIsNone(self.run_describe(output=answer(evaluation=False, minutes=43200))["expires_at"])

    def test_failures_leave_no_description(self):
        for options, message in ((dict(code=3, output=b"KAZENI-ERROR no WMI\x1b[31m\r\n"), "no WMI"),
                                 (dict(output=b"hello"), "Invalid description"),
                                 (dict(osinfo={"id": "debian", "machine": "x86_64"}), "not Windows x64")):
            with self.subTest(message=message):
                (self.work / "qga").unlink(missing_ok=True)
                with self.assertRaisesRegex((RuntimeError, ValueError), message) as caught:
                    self.run_describe(**options)
                self.assertNotIn("\x1b", str(caught.exception))
                self.assertFalse(images.description_path(self.image).exists())

    def test_guest_answers_are_untrusted(self):
        many = [dict(name=f"t{n}", output="1.0") for n in range(4)]
        for output in (b"", answer() * 2, answer(edition=""), answer(edition=5), answer(build="1; rm"),
                       answer(evaluation="yes"), answer(minutes=-1), answer(minutes=10 ** 9), answer(minutes=True),
                       answer(tools=many), answer(tools=None), answer(tools=["git"]), answer(tools=[dict(name=[])]),
                       answer(tools=[dict(name="other", output="1.0")]), answer(tools=REPORT["tools"][:1] * 2),
                       answer(edition="x" * 20000), b"KAZENI-IMAGE " + b"[" * 9000):
            with self.subTest(output=output[:80]), self.assertRaisesRegex(ValueError, "from the Windows guest"):
                images.parse_report(output, CHECKS)
        facts = images.parse_report(answer(edition="Windows \x1b[31m\u202e", tools=[
            dict(name="git", output="1" * 400), dict(name="cpp", output=None)]), CHECKS)
        self.assertEqual((facts["edition"], facts["tools"]), ("Windows [31m", []))

    def test_silent_or_stopped_guest_is_bounded(self):
        with self.assertRaisesRegex(TimeoutError, "in time"):
            images.ask(self.work, self.guest, CHECKS, 0)
        self.guest.poll.return_value = self.guest.returncode = 1
        with self.assertRaisesRegex(RuntimeError, "exited early"):
            images.ask(self.work, self.guest, CHECKS, float("inf"))


def windows_only(text):
    return text.replace("linux-x64", "windows-x64")


class Verification(Images):
    """Objective checks and repair verification refuse an unusable image before any agent works."""

    def fixture(self, case, name):
        test = case(name)
        test.setUp()
        self.addCleanup(test.doCleanups)
        return test

    def test_objective_plan_needs_a_usable_image_only_for_windows_jobs(self):
        from tests.test_objective_ci import ObjectiveCI, WORKFLOW
        test = self.fixture(ObjectiveCI, "test_runs_pinned_workflow_and_exact_export")
        base = test.mission._owner.tasks.parent
        objective_ci.plan(test.mission, test.commit, "verify.yml")
        for text in (windows_only(WORKFLOW), WORKFLOW.replace("linux-x64", "windows-x64", 1)):
            commit = test.commit_workflow(text)
            with self.assertRaisesRegex(images.Unavailable, "ci images add"):
                objective_ci.plan(test.mission, commit, "verify.yml")
            describe(self.image)
            images.add(base, "main", self.image)
            manifest = objective_ci.plan(test.mission, commit, "verify.yml")
            self.assertIn("windows-x64", {job["runs_on"] for job in manifest["workflow"]["jobs"].values()})
            describe(self.image, expires_at=NOW)
            with self.assertRaisesRegex(images.Unavailable, "expired"):
                objective_ci.approved_plan(test.mission, manifest)
            self.assertEqual(objective_ci.plan(test.mission, commit, "verify.yml", ready=False), manifest)
            images.remove(base, "main")
        self.image.write_bytes(b"QFI\xfbdamaged")
        images.description_path(self.image).unlink()
        os.environ[images.VARIABLE] = str(self.image)
        with self.assertRaisesRegex(images.Unavailable, "cannot be used"):
            objective_ci.plan(test.mission, commit, "verify.yml")

    def test_repair_verification_accepts_a_windows_job_with_a_usable_image(self):
        with patch.object(test_repair_verify, "WORKFLOW", windows_only(test_repair_verify.WORKFLOW)):
            test = self.fixture(test_repair_verify.RepairVerification, "test_records_interrupted_coordinator")
        with self.assertRaisesRegex(images.Unavailable, "prepared Windows image"):
            test.launch()
        images.add(test.owner.tasks.parent, "main", self.image)
        task = test.launch()
        directory = test.complete(task)
        started = []

        def start(owner, commit, slot, *, task_id, expires_at, ci, restore):
            started.append((ci["spec"]["runs_on"], ci["image"], restore))
            path = owner.tasks / task_id
            path.mkdir(mode=0o700)
            record(path, {}, id=task_id, mode="ci", state="closed", outcome="success", cleanup="complete",
                   commit=commit, ci_run=ci["run"], ci_job=ci["job"])

        with (patch.object(controller.Controller, "prepare", return_value=test.commit),
              patch.object(controller.Controller, "_start", start), patch("kazeni.ci.time.sleep")):
            repair_verify.run(directory, test.repo, test.image, cancelled=lambda: False)
        self.assertEqual(started, [("windows-x64", self.image, test_repair_verify.PATCH)])
        self.assertEqual(repair_verify.status(test.owner, task["id"])["state"], "success")

    def test_queue_reports_an_image_that_expired_while_waiting(self):
        with patch.object(test_objective_automation, "WORKFLOW", windows_only(test_objective_automation.WORKFLOW)):
            test = self.fixture(test_objective_automation.Automation, "test_dispatch_once_and_never_repeat_interrupted_launch")
        describe(self.image)
        images.add(test.base.parent, "main", self.image)
        session = test.enqueue()
        describe(self.image, expires_at=NOW)
        with patch.object(objectives.objective_plan, "launch") as launch:
            objective_queue.tick(test.queue)
        launch.assert_not_called()
        row = objectives.detail(test.mission, session)
        self.assertEqual(row["state"], "failed")
        self.assertIn("evaluation expired", row["error"])

    def test_recovery_needs_the_image_only_for_a_check_that_has_not_finished(self):
        with patch.object(test_objective_resume, "WORKFLOW", windows_only(test_objective_resume.WORKFLOW)):
            test = self.fixture(test_objective_resume.ObjectiveResume, "test_live_existing_team_reattaches_once")
            images.add(test.mission._owner.tasks.parent, "main", self.image)
            test.make_objective(workflow=True)
        test.plan()
        self.image.unlink()
        self.assertFalse(objective_resume.recoverable(test.mission, test.session))
        with self.assertRaisesRegex(images.Unavailable, "missing"):
            test.plan()
        with patch.object(objective_resume, "_completed_ci", return_value=dict(run_id="d" * 24, state="success", jobs=[])):
            record(test.directory, read(test.directory), state="verifying", ci=dict(run_id="d" * 24, state="running", jobs=[]))
            self.assertIn("completed CI run", test.plan()["review"])

    def test_coordinator_keeps_finished_work_when_the_image_is_lost(self):
        with patch.object(test_objective_resume, "WORKFLOW", windows_only(test_objective_resume.WORKFLOW)):
            test = self.fixture(test_objective_resume.ObjectiveResume, "test_live_existing_team_reattaches_once")
            images.add(test.mission._owner.tasks.parent, "main", self.image)
            test.make_objective(workflow=True)
        moved = self.image.rename(self.root / "moved")
        lock = os.open(test.directory / "owner", os.O_WRONLY)
        with (patch.object(objectives.sys, "argv", ["x", str(test.repo), str(test.mission.image), str(lock)]),
              patch.object(objectives.Path, "cwd", return_value=test.directory),
              self.assertRaises(images.Unavailable)):
            objectives.main()
        self.assertIn("finished work is kept", read(test.directory)["error"])
        moved.rename(self.image)
        self.assertTrue(objective_resume.recoverable(test.mission, test.session))

    def test_detached_coordinators_receive_the_image_variable(self):
        os.environ[images.VARIABLE] = str(self.image)
        os.environ["UNRELATED_SECRET"] = "x"
        mission = SimpleNamespace(repo=self.repo, image=self.root / "iso", _owner=SimpleNamespace(tasks=self.root))
        owner = controller.Controller(self.repo, state_dir=self.base)
        task = self.root / "task"
        task.mkdir()
        lock = Mock(fileno=lambda: 3)
        for module, call in ((objectives, lambda: objectives._spawn(mission, self.root, lock)),
                             (objective_queue, lambda: objective_queue.kick(mission)),
                             (controller, lambda: owner._spawn(task, lock, lock, self.image))):
            with self.subTest(module=module.__name__), patch.object(module.subprocess, "Popen") as popen:
                call()
                environment = popen.call_args.kwargs["env"]
                self.assertEqual(environment[images.VARIABLE], str(self.image))
                self.assertNotIn("UNRELATED_SECRET", environment)


if __name__ == "__main__":
    unittest.main()
