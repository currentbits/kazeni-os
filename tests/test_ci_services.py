"""Service containers: start order, health, saved logs, hidden values and refusals. No VM or Podman."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import ci, ci_containers, ci_services
from kazeni.controller import record
from tests.test_ci_containers import Fake

IMAGE = "docker.io/library/demo:1"
# Stands in for Podman in the guest script. Each container's behaviour comes from its command.
PODMAN = """#!/usr/bin/python3
import json, os, pathlib, sys, time
home, (verb, *args) = pathlib.Path(os.environ['HOME']), sys.argv[1:]
with (home/'calls').open('a') as calls:
    calls.write(json.dumps(sys.argv[1:]) + '\\n')
if verb == 'pull':
    sys.exit(not pathlib.Path(args[-1].removeprefix('dir:'), 'manifest.json').is_file())
if verb == 'run':
    name = args[args.index('--name') + 1]
    if args[-1] == 'busy':
        sys.exit('address already in use')
    (home/name).write_text(args[-1])
if verb == 'inspect':
    print('exited 3' if (home/args[-1]).read_text() == 'exit' else 'running 0')
if verb == 'exec':
    mode, tries = (home/args[0]).read_text(), home/(args[0] + '.tries')
    count = int(tries.read_text()) if tries.exists() else 0
    tries.write_text(str(count + 1))
    if mode == 'hang':
        time.sleep(30)
    if mode == 'sick' or count < 2:
        sys.exit('not ready')
"""


def service(**changes):
    return dict(dict(image=IMAGE, ports=[]), **changes)


class Guest(unittest.TestCase):
    """The real guest script with a stand-in for Podman."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home, tools = self.root / "home", self.root / "bin"
        for path in (self.home, tools, self.root / "images/0", self.root / "unit"):
            path.mkdir(parents=True)
        (self.root / "images/0/manifest.json").write_text("{}")
        subprocess.run(["tar", "-cf", self.root / "images.tar", "-C", self.root / "images", "0"], check=True)
        (tools / "podman").write_text(PODMAN)
        (tools / "podman").chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home), PATH=f"{tools}:{os.environ['PATH']}")

    def start(self, services, *, disk="images.tar", settle=.05, hidden=()):
        spec = dict(services=services, images=1, hidden=hidden, disk=str(self.root / disk), settle=settle, probe=.01)
        (self.root / "unit/spec.json").write_text(json.dumps(spec))
        proc = subprocess.Popen([sys.executable, "-I", "-c", ci_services.GUEST, self.root / "unit"], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                state = json.loads((self.root / "unit/state.json").read_text())
            except FileNotFoundError:
                state = dict(done=False)
            if state["done"]:
                self.assertIsNone(proc.poll())  # It must outlive the start, or systemd would end the containers.
                proc.kill()
                self.assertEqual(proc.stdout.read(), b"")
                return state
            time.sleep(.01)
        self.fail("The guest script did not finish")

    def calls(self, verb):
        rows = map(json.loads, (self.home / "calls").read_text().splitlines())
        return [args for args in rows if args[0] == verb]

    @staticmethod
    def spec(mode, health=None, **changes):
        health = None if health is None else dict(dict(test=["CMD-SHELL", "ready"], interval_seconds=0, timeout_seconds=5,
                                      retries=3, start_seconds=0), **health)
        return dict(dict(id="f" * 64, env={}, ports=[], command=[mode], health=health), **changes)

    def test_waits_for_health_and_passes_the_settings_without_a_shell(self):
        state = self.start({
            "db": self.spec("fine", dict(retries=20), env={"PASSWORD": "a b;$(c)"}, ports=[[5433, 5432]]),
            "plain": self.spec("fine")})
        self.assertEqual((state["error"], state["services"]), (None, dict(db="healthy", plain="running")))
        started = self.calls("run")[0]
        for expected in ("--pull=never", "--no-healthcheck", "PASSWORD=a b;$(c)", "127.0.0.1:5433:5432"):
            self.assertIn(expected, started)
        self.assertEqual(self.calls("exec")[0], ["exec", "db", "/bin/sh", "-c", "ready"])
        self.assertEqual(len(self.calls("exec")), 3)
        self.assertFalse([path for path in self.home.glob("kazeni-images-*/*")])  # The unpacked copies are gone.

    def test_failures_name_the_service_and_the_reason(self):
        for mode, health, reason in (
                ("exit", None, "It stopped with exit code 3"), ("busy", None, "address already in use"),
                ("sick", {}, "after 3 failed checks. The last one said: not ready"),
                ("hang", dict(timeout_seconds=.1, retries=1), "it took longer than 0 seconds")):
            with self.subTest(mode):
                state = self.start({"db": self.spec(mode, health)})
                self.assertEqual(state["services"], dict(db="failed"))
                self.assertIn("Service db: ", state["error"])
                self.assertIn(reason, state["error"])
                (self.root / "unit/state.json").unlink()
        state = self.start({"db": self.spec("sick", {})}, hidden=["not re"])
        self.assertIn("The last one said: [redacted]ady", state["error"])
        (self.root / "unit/state.json").unlink()
        self.assertIn("Could not read the container images", self.start({}, disk="missing")["error"])

    def test_the_start_period_does_not_count_failures(self):
        began = time.monotonic()
        state = self.start({"db": self.spec("sick", dict(start_seconds=1, retries=1))})
        self.assertEqual(state["services"], dict(db="failed"))
        self.assertGreater(time.monotonic() - began, 1)
        self.assertGreater(len(self.calls("exec")), 1)


class Host(unittest.TestCase):
    def setUp(self):
        self.task = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(ci_services.time, "sleep"))
        settings = self.enterContext(patch.object(ci_services, "settings", return_value={}))
        self.settings = settings
        self.commands, self.log = [], "ready\n"
        self.states = [dict(services=dict(db="healthy"), error=None, done=True)]
        self.data = dict(id="a" * 12, state="active", containers={IMAGE: "sha256:" + "1" * 64})
        record(self.task, self.data)
        self.session = Mock()
        self.session.send.side_effect = self.send

    def send(self, _, *, command):
        self.commands.append(command)
        output = ""
        if command.startswith("cat "):
            state = self.states.pop(0)
            if state is None:
                return dict(ok=True, exit_code=3, output="")
            if isinstance(state, tuple):
                return dict(ok=True, exit_code=state[1], output=json.dumps(state[0]))
            output = state if isinstance(state, str) else json.dumps(state)
        if command.startswith("podman logs"):
            output = self.log
        return dict(ok=True, exit_code=0, output=output)

    def services(self, **changes):
        return ci_services.Services(self.session, self.task, self.data, dict(services=dict(db=service(**changes))))

    def saved(self):
        return ci.read(self.task)

    def test_a_job_without_services_sends_nothing(self):
        with ci_services.Services(self.session, self.task, self.data, dict(steps=[])):
            pass
        self.session.send.assert_not_called()
        self.assertNotIn("services", self.data)

    def test_records_state_and_stops_quietly_after_success(self):
        self.states = ["", dict(services=dict(db="waiting"), error=None, done=False), *self.states]
        with self.services():
            self.assertEqual(self.saved()["services"], [dict(
                name="db", image=IMAGE, digest="sha256:" + "1" * 64, state="healthy")])
            self.assertIsNone(self.saved().get("waiting"))
            self.assertNotIn("podman stop", " ".join(self.commands))
        self.assertIn("podman stop", self.commands[-1])
        self.assertFalse(list(self.task.glob("service-*.log")))

    def test_a_failed_start_keeps_the_log_without_secret_values(self):
        self.states = [dict(services=dict(db="failed"), error="Service db: bad hunter22\nvalue", done=True)]
        self.log = "\x1b[31mrole admin password hunter22\nusing public\n"
        with self.assertRaisesRegex(RuntimeError, r"^Service db: bad \[redacted\] value$"):
            with self.services(env=dict(DB_PASSWORD="hunter22", API_TOKEN="public", MODE="public")):
                self.fail("The steps ran")
        entry, = self.saved()["services"]
        text = (self.task / "service-0.log").read_text()
        self.assertEqual(entry["state"], "failed")
        self.assertEqual(entry["log_bytes"], len(text.encode()))
        self.assertIn("role admin password [redacted]", text)
        self.assertIn("using public", text)
        self.assertNotIn("\x1b", text)

    def test_a_failed_step_keeps_its_own_error_and_the_service_log(self):
        with self.assertRaisesRegex(RuntimeError, "step failed"):
            with self.services():
                self.session.send.side_effect = lambda *args, **options: (
                    self.send(*args, **options) if "logs" in options["command"]
                    else (_ for _ in ()).throw(RuntimeError("The guest is gone")))
                raise RuntimeError("step failed")
        self.assertEqual((self.task / "service-0.log").read_text(), "ready\n")

    def test_cancellation_does_not_talk_to_the_guest_again(self):
        class Cancelled(Exception):
            pass
        with self.assertRaises(Cancelled):
            with self.services():
                count = len(self.commands)
                raise Cancelled
        self.assertEqual(len(self.commands), count)

    def test_a_long_log_never_starts_inside_a_hidden_value(self):
        self.log = "ter22 rest\n" + "x" * ci_services.LOG_LIMIT
        with self.assertRaises(RuntimeError), self.services(env=dict(PASSWORD="hunter22")):
            raise RuntimeError("step failed")
        self.assertNotIn("ter22", (self.task / "service-0.log").read_text())

    def test_refuses_answers_that_the_guest_should_not_give(self):
        good = dict(services=dict(db="healthy"), error=None, done=True)
        for state in ("[" * 100000, "[]", dict(good, services=dict(db="fine")), dict(good, services=dict(db=[])),
                      dict(good, done=1), dict(good, error=["x"]), dict(done=True)):
            with self.subTest(str(state)[:60]), self.assertRaisesRegex(ValueError, "Invalid CI service response"):
                self.states = [state]
                with self.services():
                    self.fail("The steps ran")
        for states in ([None], [dict(good, done=False), (dict(good, done=False), 3)]):  # A stale state is not enough.
            self.states = states
            with self.assertRaisesRegex(RuntimeError, "stopped unexpectedly"), self.services():
                self.fail("The steps ran")

    def test_the_guest_gets_values_through_a_file_and_not_a_command(self):
        self.settings.return_value = dict(services=dict(db=dict(env=dict(PASSWORD="hunter22"))))
        with self.services(env=dict(PASSWORD="hunter22")):
            pass
        self.assertNotIn("hunter22", " ".join(self.commands))
        start = next(shlex.split(command) for command in self.commands if "systemd-run" in command)
        self.assertEqual(start[-2], ci_services.GUEST)


class Settings(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())) / ("a" * 64)
        self.project.mkdir(mode=0o700)
        image = Fake(settings=dict(Cmd=["run"], Healthcheck=dict(Test=["CMD", "check"], Interval=2 * 10 ** 9)))
        path = self.project.parent / "image.tar"
        path.write_bytes(image.oci())
        self.containers = {IMAGE: ci_containers.add(self.project, IMAGE, path)["digest"]}

    def health(self, **changes):
        spec = ci_services.settings(self.project / "task", dict(services=dict(db=service(**changes))), self.containers)
        return spec["services"]["db"]["health"]

    def test_a_workflow_check_replaces_the_one_of_the_image(self):
        own = self.health()
        self.assertEqual((own["test"], own["interval_seconds"], own["retries"]), (["CMD", "check"], 2, 3))
        given = dict(command="ready", interval_seconds=1, timeout_seconds=2, retries=4, start_seconds=5)
        self.assertEqual(self.health(health=given)["test"], ["CMD-SHELL", "ready"])
        self.assertEqual(self.health(health=given)["retries"], 4)

    def test_views_hide_values_of_secret_names_only(self):
        flow = dict(jobs=dict(test=dict(services=dict(db=service(env=dict(
            POSTGRES_PASSWORD="hunter22", PGUSER="admin", KEYBOARD="us")))), plain=dict(steps=[])))
        manifest = dict(id="b", workflow=flow)
        shown = ci_services.public(manifest)
        self.assertEqual(shown["workflow"]["jobs"]["test"]["services"]["db"]["env"],
                         dict(POSTGRES_PASSWORD="[redacted]", PGUSER="admin", KEYBOARD="us"))
        self.assertIn("hunter22", json.dumps(manifest))  # The run itself keeps the value.
        for other in (dict(id="b"), dict(workflow=dict(jobs=dict(plain=dict(steps=[]))))):
            self.assertIs(ci_services.public(other), other)


if __name__ == "__main__":
    unittest.main()
