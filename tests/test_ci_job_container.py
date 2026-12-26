"""Jobs in a container: the workflow field, the guest helper, refusals and what the owner sees. No VM or Podman."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import ci, ci_cache_guest, ci_containers, ci_guest, ci_job_container, ci_job_guest, ci_services, workflow
from kazeni.controller import read, record
from tests.test_ci_containers import Fake
from tests.test_job_inputs import Guest

IMAGE = "docker.io/library/demo:1"
# Stands in for Podman in the guest. "exec" runs the command on this host, in the checkout.
PODMAN = """#!/usr/bin/python3 -I
import json, os, pathlib, sys
home, (verb, *args) = pathlib.Path(os.environ['HOME']), sys.argv[1:]
with (home/'calls').open('a') as calls:
    calls.write(json.dumps(sys.argv[1:]) + '\\n')
if verb == 'run':
    if 'KAZENI_TEST_SCOPE' not in os.environ:
        sys.exit('The container would end with the helper')
    if (home/'refuse').exists():
        sys.exit('no such user hunter22')
    group = pathlib.Path(CGROUPS + pathlib.Path('/proc/self/cgroup').read_text().strip().split(':', 2)[2])
    group.mkdir(parents=True)
    (group/'cgroup.procs').touch()
if verb == 'inspect':
    state = (home/'state').read_text() if (home/'state').exists() else 'running %d' % os.getppid()
    print(state if 'Pid' in ' '.join(args) else state.split()[0])
if verb == 'exec':
    name = args.index('kazeni.job')
    os.chdir(os.getcwd().removesuffix('-container') + '-container')
    env = {'PATH': str(home/'path')} if (home/'path').exists() else {'PATH': os.defpath}
    env.update(args[i + 1].split('=', 1) for i in range(name) if args[i] == '--env')
    try:
        os.execvpe(args[name + 1], args[name + 1:], env)
    except FileNotFoundError:
        sys.exit(127)
"""


def flow(container, **changes):
    job = dict(dict(runs_on="linux-x64", container=container, steps=[dict(run="true")]), **changes)
    return dict(version=1, name="Test", triggers=["manual"], jobs=dict(test=job))


def parse(container, **changes):
    return workflow.parse(json.dumps(flow(container, **changes)).encode())["jobs"]


class Field(unittest.TestCase):
    def test_a_text_names_only_the_image(self):
        self.assertEqual(parse("demo:1")["test"]["container"], dict(image=IMAGE))
        self.assertNotIn("container", workflow.parse(json.dumps(dict(flow(""), jobs=dict(test=dict(
            runs_on="linux-x64", steps=[dict(run="true")])))).encode())["jobs"]["test"])

    def test_a_mapping_adds_variables_and_a_user(self):
        jobs = parse(dict(image="demo:${{ matrix.tag }}", env=dict(TAG="${{ matrix.tag }}"), user="1000:100"),
                     matrix=dict(tag=["1", "2"]))
        self.assertEqual(jobs["test-2"]["container"],
                         dict(image="docker.io/library/demo:2", env=dict(TAG="2"), user="1000:100"))

    def test_refuses_other_platforms_options_and_users(self):
        for container, changes, reason in (
                ("demo:1", dict(runs_on="windows-x64"), "needs a job that runs on linux-x64"),
                ("Demo:1", {}, "container must be a container image"), ("", {}, "must be a container image"),
                (None, {}, "must be a mapping"), ({}, {}, "requires 'image'"),
                (dict(image="demo", options="--privileged"), {}, "unsupported key 'options'"),
                (dict(image="demo", volumes=["/:/host"]), {}, "unsupported key 'volumes'"),
                (dict(image="demo", user=1000), {}, "user must be quoted text"),
                (dict(image="demo", user="a --privileged"), {}, "user must be quoted text"),
                (dict(image="demo", env=dict(PATH="/x")), {}, "reserved name")):
            with self.subTest(container=container), self.assertRaisesRegex(ValueError, reason):
                parse(container, **changes)


class Steps(unittest.TestCase):
    """The real host and guest code with a stand-in for Podman and its cgroups."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home, self.checkout, self.task = (self.root / name for name in ("home", "checkout", "task"))
        tools, groups = self.root / "bin", self.root / "groups"
        for path in (self.home, self.checkout / "sub dir", self.task, tools):
            path.mkdir(parents=True)
        (tools / "podman").write_text(PODMAN.replace("CGROUPS", repr(str(groups))))
        (tools / "podman").chmod(0o755)
        (tools / "systemd-run").write_text(
            '#!/bin/sh\ntest "$1 $2" = "--user --scope" || exit 1\nwhile [ "$1" != -- ]; do shift; done\nshift\n'
            'KAZENI_TEST_SCOPE=1 exec "$@"\n')
        (tools / "systemd-run").chmod(0o755)
        helper = self.root / "helper.py"
        helper.write_text(ci_job_container.HELPER.read_text().replace(
            'CGROUPS = "/sys/fs/cgroup"', f"CGROUPS = {str(groups)!r}").replace(
            'INITS = (', f"INITS = ({sys.executable!r}, "))
        self.enterContext(patch.object(ci_job_container, "HELPER", helper))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), PATH=f"{tools}:{os.environ['PATH']}"))
        self.enterContext(patch.object(ci_job_container.ci_containers, "configurations",
                                       return_value={IMAGE: ("f" * 64, dict(config=dict(User="node")))}))
        self.enterContext(patch.object(ci_job_container.ci_cache_linux, "run", self.ask))
        self.guest = Guest(self.checkout)
        self.addCleanup(lambda: [process.wait() for process in self.guest.units.values()])
        self.data = dict(id="a" * 24, state="active", commit="c" * 40, containers={IMAGE: "sha256:" + "1" * 64})
        record(self.task, self.data)

    def ask(self, _, spec, helper):
        """Run the helper directly. The transport to a guest has its own tests."""
        (self.root / "request.json").write_text(json.dumps(spec))
        reply = json.loads(subprocess.run([sys.executable, "-I", helper, self.root / "request.json"], cwd=self.checkout,
                                          capture_output=True, check=True).stdout)
        if "error" in reply:
            raise ci_job_container.ci_cache.Failed(reply["error"])
        return reply

    def run_steps(self, *steps, container=(), artifacts=(), **job):
        job = dict(job, container=dict(dict(image=IMAGE), **dict(container)), artifacts=list(artifacts),
                   steps=[dict(name=f"S{index}", **step) for index, step in enumerate(steps)])
        moved = Path(f"{self.checkout}-container")
        try:
            with ci_job_container.JobContainer(self.guest, self.task, self.data, job) as made:
                self.addCleanup(subprocess.run, ["rm", "-rf", "--", made.root], check=True)
                self.made = made
                ci_guest.run_steps(self.guest, self.task, self.data, job, made)
            self.assertEqual(list(moved.iterdir()), [])
            moved.rmdir()  # A guest ends with its job. Here the checkout is used again.
        finally:
            if moved.exists():
                self.checkout.rmdir()
                moved.rename(self.checkout)
        return read(self.task)["steps"]

    def log(self, index):
        return (self.task / f"step-{index}.log").read_text()

    def calls(self, verb):
        return [args for args in map(json.loads, (self.home / "calls").read_text().splitlines()) if args[0] == verb]

    def test_steps_run_in_the_container_with_their_settings_as_data(self):
        value = "a'b\"; $(exit 9) `exit 9` é\n--"
        steps = self.run_steps(
            dict(run='printf %s "$VALUE$LEVEL"; pwd; false | true; echo never', working_directory="sub dir",
                 env=dict(VALUE=value, LEVEL="step"), continue_on_error=True),
            dict(run='echo "$LEVEL-${VALUE-unset}-${HOME-unset}" >&2; exit 7', continue_on_error=True),
            env=dict(LEVEL="job"))
        self.assertEqual((self.log(0), self.log(1)), (f"{value}step{self.checkout}-container/sub dir\n", "job-unset-unset\n"))
        self.assertEqual([step["exit_code"] for step in steps], [1, 7])
        self.assertFalse(any("exit 9" in command for command in self.guest.commands))
        self.assertEqual(read(self.task)["container"], dict(
            image=IMAGE, digest="sha256:" + "1" * 64, user="node", shell="bash"))

    def test_values_move_between_steps_of_the_container(self):
        path = self.home / "path"
        path.mkdir()
        for shell, target in (("bash", "/bin/bash"), ("sh", "/bin/sh")):
            (path / shell).symlink_to(target)
            with self.subTest(shell):
                steps = self.run_steps(
                    dict(id="a", run='echo v=1 >> "$KAZENI_OUTPUT"; echo "T=\'; exit 9" >> "$GITHUB_ENV"; '
                                     'echo "$PWD/tools" >> "$KAZENI_PATH"; echo done >> "$KAZENI_STEP_SUMMARY"',
                         working_directory="sub dir", env=dict(count="kept")),
                    {"if": "steps.a.outputs.v == '1'", "run": 'printf "%s|%s|%s|" "$V" "$T" "$count"; test -n "$PATH"',
                     "env": {"V": "${{ steps.a.outputs.v }}$(exit 8)", "count": "kept"}},
                    {"if": "steps.a.outputs.v == '2'", "run": "touch never"},
                    dict(run='test ! -s "$KAZENI_OUTPUT"; echo "PATH=/x" >> "$KAZENI_ENV"', continue_on_error=True),
                    outputs={"version": "v${{ steps.a.outputs.v }}"})
                self.assertEqual([step.get("exit_code", "skipped") for step in steps], [0, 0, "skipped", 1])
                self.assertEqual(self.log(1), "1$(exit 8)|'; exit 9|kept|")
                self.assertIn("--- Summary ---\ndone", self.log(0))
                self.assertIn("reserved name", self.log(3))
                self.assertEqual(read(self.task)["outputs"], {"version": "v1"})
            subprocess.run(["rm", "-rf", self.root / "groups", path / shell], check=True)

    def test_an_added_directory_cannot_replace_the_shell(self):
        for name in ("sh", "bash"):
            (self.checkout / name).write_text("#!/bin/true\n")
            (self.checkout / name).chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, "Step 2 exited with code 5"):
            self.run_steps(dict(run='echo "$PWD" >> "$KAZENI_PATH"'), dict(run="exit 5"))

    def test_the_user_of_the_container_may_lock_the_checkout(self):
        (self.checkout / "file").write_text("x")
        with patch.object(ci_guest, "download", side_effect=lambda session, path, *_: (self.checkout / path).read_bytes()):
            steps = self.run_steps(dict(run="echo one > /dev/stderr; chmod 500 ."), dict(run="cat file; chmod 0 ."),
                                   artifacts=[dict(name="file", path="file")])
        self.assertEqual(([step["exit_code"] for step in steps], self.log(0), self.log(1)), ([0, 0], "one\n", "x"))

    def test_nothing_in_the_shared_directory_redirects_the_value_files(self):
        victim, link, private = (self.root / name for name in ("victim", "link", "private"))
        for path in (victim, private):
            path.mkdir(mode=0o700)
        link.symlink_to(victim)
        with self.assertRaises(OSError):
            ci_job_guest.value_files(dict(root=str(private), values_directory=str(link), values=dict(KAZENI_ENV="env")))
        self.assertEqual((victim.stat().st_mode & 0o777, list(victim.iterdir())), (0o700, []))

    def test_added_directories_come_first_and_never_reach_podman(self):
        fake = self.checkout / "tools"
        fake.mkdir()
        for name in ("podman", "tool"):
            (fake / name).write_text("#!/bin/sh\necho $0 >&2; touch %s/ran-%s\n" % (self.root, name))
            (fake / name).chmod(0o755)
        self.run_steps(dict(run='echo "$PWD/tools" >> "$KAZENI_PATH"'), dict(run="tool; test -n \"${PATH#*:}\""))
        self.assertTrue((self.root / "ran-tool").exists())
        self.assertFalse((self.root / "ran-podman").exists())

    def test_the_container_gets_only_its_own_directories(self):
        self.run_steps(dict(run="true"), container=dict(env=dict(TOKEN="hunter22"), user="0"))
        started, = self.calls("run")
        control = self.made.control
        self.assertEqual([started[at + 1].rpartition(":")[0] if part == "--volume" else None
                          for at, part in enumerate(started) if part == "--volume"],
                         [f"{self.checkout}-container:/kazeni/work", f"{self.home}/kazeni-home:/kazeni/home",
                          control, f"{os.path.realpath(sys.executable)}:/kazeni/init"])
        for option, given in (("--network", "none"), ("--user", "0"), ("--entrypoint", '["/kazeni/init", "-P"]')):
            self.assertEqual(started[started.index(option) + 1], given)
        self.assertEqual([started[at + 1] for at, part in enumerate(started) if part == "--env"],
                         ["HOME=/kazeni/home", "KAZENI_COMMIT=" + "c" * 40, "TOKEN=hunter22"])
        self.assertFalse({"--privileged", "--cap-add", "--device", "--security-opt"} & set(started))
        self.assertEqual((started[-1], "--pull=never" in started), ("f" * 64, True))
        self.assertEqual(ci_job_container.settings(self.task, self.data, dict(
            container=dict(image=IMAGE), services=dict(db={})), "/r")["network"], "kazeni")

    def test_a_working_directory_never_follows_a_link(self):
        (self.root / "outside").mkdir()
        (self.checkout / "link").symlink_to(self.root / "outside")
        for path in ("link", "missing", "sub dir/missing"):
            with self.subTest(path), self.assertRaisesRegex(RuntimeError, "Step 1 exited with code 1"):
                self.run_steps(dict(run="touch escaped", working_directory=path))
            self.assertIn("Check its working directory", self.log(0))
            subprocess.run(["rm", "-rf", self.root / "groups"], check=True)
        self.assertEqual(list((self.root / "outside").iterdir()), [])

    def test_a_background_process_outlives_its_step(self):
        self.run_steps(dict(run="(sleep 4; echo late; touch survived) & echo started"), dict(run="test ! -e survived"))
        self.assertEqual(self.log(0), "started\n")
        deadline = time.monotonic() + 10
        while not (self.checkout / "survived").exists() and time.monotonic() < deadline:
            time.sleep(.1)
        self.assertTrue((self.checkout / "survived").exists())

    def test_a_container_that_is_gone_fails_the_step_with_a_reason(self):
        begin = ci_guest.run_steps
        with patch.object(ci_guest, "run_steps", side_effect=lambda *args: (
                subprocess.run(["rm", "-rf", self.root / "groups"], check=True), begin(*args))):
            with self.assertRaisesRegex(RuntimeError, "Step 1 exited with code 1"):
                self.run_steps(dict(run="touch ran"))
        self.assertIn("It is not running any more", self.log(0))
        self.assertFalse((self.checkout / "ran").exists())

    def test_a_time_limit_kills_the_group_of_the_step_first(self):
        with patch.object(ci_guest, "MINUTE", 2), self.assertRaisesRegex(RuntimeError, "Step 1 reached its 1-minute"):
            self.run_steps(dict(run="echo begun; sleep 60", timeout_minutes=1), {"run": "echo after", "if": "always"})
        self.assertTrue(self.log(0).startswith("begun\n\n[Kazeni stopped this step"))
        self.assertEqual(self.log(1), "after\n")
        kill, = (self.root / "groups").rglob("cgroup.kill")
        self.assertEqual(kill.read_text(), "1")
        stopped = [next(at for at, command in enumerate(self.guest.commands) if text in command)
                   for text in ("stop.json", "systemctl")]
        self.assertEqual(stopped, sorted(stopped))

    def test_an_image_without_bash_uses_sh_and_one_without_a_shell_is_refused(self):
        path = self.home / "path"
        path.mkdir()
        with self.assertRaisesRegex(RuntimeError, "neither bash nor sh"):
            self.run_steps(dict(run="true"))
        subprocess.run(["rm", "-rf", self.root / "groups"], check=True)
        (path / "sh").symlink_to("/bin/sh")
        with self.assertRaisesRegex(RuntimeError, "Step 1 exited"):
            self.run_steps(dict(run='echo "${BASH_VERSION-none}"; false; echo never'))
        self.assertEqual((self.log(0), read(self.task)["container"]["shell"]), ("none\n", "sh"))

    def test_files_are_collected_only_after_the_container_is_gone(self):
        (self.checkout / "out").write_text("made")
        calls = []
        with patch.object(ci_guest, "download", side_effect=lambda *_: calls.append(self.calls("unshare")) or b"made"):
            self.run_steps(dict(run="true"), artifacts=[dict(name="out", path="out")])
        self.assertEqual(calls, [[["unshare", "chown", "-hR", "0:0", "--", f"{self.checkout}-container",
                                   str(self.home / "kazeni-home")]]])
        self.assertEqual(self.calls("rm"), [["rm", "--force", "--time", "0", "kazeni.job"]])

    def test_a_command_that_starts_at_the_end_keeps_its_directory(self):
        """The host asks for the state while the helper gives the checkout back. Bash must not add a warning."""
        waiting = []

        def ask(session, spec, helper):
            if spec["action"] == "finish":  # This process is in the directory, but its shell starts later.
                waiting.append(subprocess.Popen(
                    [sys.executable, "-I", "-c", "import os; input(); os.execvp('bash', ['bash', '-c', 'echo running'])"],
                    cwd=self.checkout, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
            return self.ask(session, spec, helper)

        real = ci_job_container.JobContainer.__exit__

        def leave(*args):
            waiting.append(waiting[0].communicate("\n", timeout=30)[0])
            return real(*args)

        with patch.object(ci_job_container.ci_cache_linux, "run", ask), \
                patch.object(ci_job_container.JobContainer, "__exit__", leave):
            self.run_steps(dict(run="echo mine > new"))
        self.assertEqual(waiting[1], "running\n")
        self.assertEqual((self.checkout / "new").read_text(), "mine\n")

    def test_the_checkout_never_disappears_while_it_moves(self):
        Path(ci_job_guest.moved(str(self.checkout))).mkdir()
        done, missing = threading.Event(), []

        def look():
            while not done.is_set():
                if not self.checkout.is_dir():
                    missing.append(True)

        thread = threading.Thread(target=look)
        thread.start()
        try:
            for _ in range(2000):
                ci_job_guest.swap(str(self.checkout))
        finally:
            done.set()
            thread.join()
        self.assertEqual(missing, [])
        self.assertTrue((self.checkout / "sub dir").is_dir())

    def test_failures_of_the_container_end_the_job(self):
        (self.home / "refuse").touch()
        with self.assertRaisesRegex(RuntimeError, r"demo:1: It could not start: no such user \[redacted\]"):
            self.run_steps(dict(run="echo ran"), container=dict(env=dict(PASSWORD="hunter22")))
        self.assertNotIn("steps", read(self.task))
        (self.home / "refuse").unlink()
        (self.home / "state").write_text("exited 0")
        with self.assertRaisesRegex(RuntimeError, "It stopped at once"):
            self.run_steps(dict(run="echo ran"))
        self.assertEqual(self.calls("exec"), [])

    def test_a_step_never_runs_outside_a_missing_container(self):
        with self.assertRaisesRegex(RuntimeError, "container of this job is not running"):
            ci_guest.run_steps(self.guest, self.task, self.data, dict(container=dict(image=IMAGE), steps=[
                dict(name="Never", run="touch ran")], artifacts=[]))
        self.assertEqual(self.guest.commands, [])

    def test_a_job_without_a_container_sends_nothing(self):
        with ci_job_container.JobContainer(self.guest, self.task, self.data, dict(steps=[])) as made:
            self.assertIsNone(made)
        self.assertEqual(self.guest.commands, [])


class Use(unittest.TestCase):
    def test_images_of_jobs_need_the_owners_approval(self):
        jobs = parse("demo:1", services=dict(db=dict(image="db:1")))
        self.assertEqual(ci_containers.wanted(jobs), {"docker.io/library/db:1": "test", IMAGE: "test"})
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / ("a" * 64)
            project.mkdir(mode=0o700)
            with self.assertRaisesRegex(ci_containers.Missing, "ci containers pull docker.io/library/demo:1"):
                ci_containers.resolve(project, parse("demo:1"))
            (Path(tmp) / "image.tar").write_bytes(Fake(settings=dict(User="node")).oci())
            digest = ci_containers.add(project, "demo:1", Path(tmp) / "image.tar")["digest"]
            self.assertEqual(ci_containers.resolve(project, parse("demo:1")), {IMAGE: digest})
            data = dict(containers={IMAGE: digest})
            self.assertEqual(ci_job_container.image_user(project / "task", data, dict(image=IMAGE)), "node")

    def test_the_guest_loads_images_for_a_container_without_services(self):
        for job, starts in ((dict(container=dict(image=IMAGE)), 1), (dict(steps=[]), 0)):
            services = ci_services.Services(Mock(), None, {}, job)
            with patch.object(services, "_start") as start, services:
                self.assertEqual(start.call_count, starts)

    def test_views_hide_secret_values_and_the_log_names_the_container(self):
        manifest = dict(workflow=dict(jobs=parse(dict(image="demo:1", env=dict(API_TOKEN="hunter22", MODE="fast")))))
        shown = ci_services.public(manifest)["workflow"]["jobs"]["test"]["container"]["env"]
        self.assertEqual(shown, dict(API_TOKEN="[redacted]", MODE="fast"))
        entry = dict(image=IMAGE, digest="sha256:" + "1" * 64, user="node")
        self.assertEqual(ci_job_container.describe(entry), f"Container {IMAGE} (sha256:{'1' * 12}…)")
        self.assertTrue(ci_job_container.describe(dict(entry, shell="sh")).endswith(", steps run as node in sh"))
        engine = Mock(spec=ci.CI)
        engine.status.return_value = dict(jobs=dict(test=dict(state="success", container=entry)))
        engine._service_logs.return_value = []
        self.assertIn(ci_job_container.describe(entry), ci.CI.logs(engine, "a" * 24))

    def test_the_review_shows_the_container(self):
        try:
            from kazeni.ci_panel import describe
        except ImportError:
            self.skipTest("PySide6 is not installed")
        plan = flow(dict(image="demo:1", user="node", env=dict(API_TOKEN="hunter22")))
        text = describe(dict(commit="1" * 40, workflow=workflow.parse(json.dumps(plan).encode())))
        for expected in ("Container  " + IMAGE, "Steps run as node", "[redacted]"):
            self.assertIn(expected, text)
        self.assertNotIn("hunter22", text)

    def test_a_home_cache_of_a_container_never_follows_a_link(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            home = Path(tmp) / "kazeni-home"
            home.mkdir()
            (home / "link").symlink_to(tmp)
            self.assertEqual(ci_cache_guest.locate("~/.npm/a", "kazeni-home"), f"{home}/.npm/a")
            with self.assertRaisesRegex(ci_cache_guest.Refused, "follows a link"):
                ci_cache_guest.locate("~/link/secret", "kazeni-home")
            self.assertEqual(ci_cache_guest.locate("~/.npm"), os.path.realpath(f"{tmp}/.npm"))


if __name__ == "__main__":
    unittest.main()
