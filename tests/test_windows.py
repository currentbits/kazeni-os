"""Windows runner protocol, input validation, isolation arguments and error paths.

No Windows image is available to these tests. A fake guest agent stands in for
Windows and emulates the runner's documented replies, real qemu-ga checks the
wire protocol and real QEMU checks the launch arguments when KVM is present.
"""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import ci_guest, ci_values, coding, vm, windows, windows_images, worker
from kazeni.controller import read

QEMU_GA = shutil.which("qemu-ga") or shutil.which("qemu-ga", path="/usr/sbin")
ENABLED = [{"name": name, "enabled": True} for name in windows.REQUIRED]
WINDOWS = {"id": "mswindows", "machine": "x86_64", "pretty-name": "Windows 11 Pro",
           "version": "11", "kernel-version": "10.0"}


def archive(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo("./" + name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return stream.getvalue()


class FakeWindows(threading.Thread):
    """Answer guest agent requests as a Windows guest running kazeni-runner.ps1 would."""

    def __init__(self, listener, task, *, osinfo=WINDOWS, commands=ENABLED, steps=None, raw=None, held=False,
                 overrun=(), report=(0, b""), values=None):
        super().__init__(daemon=True)
        self.listener, self.task = listener, task
        self.osinfo, self.commands = osinfo, commands
        self.steps = steps or {}
        self.values = values or {}  # {(step, file): bytes} that a step leaves for later ones
        self.raw = raw            # optional callable(request) -> bytes replacing the reply
        self.files, self.handles, self.procs = {}, {}, {}
        self.held = held          # a background process keeps every log open
        self.overrun = overrun    # steps that run until the runner stops them
        self.report = report      # exit code and output of the script that describes an image
        self.locked = set()
        self.checkout = {}
        self.paths, self.execs, self.observed = [], [], []
        self.next = 100

    def run(self):
        try:
            self.serve()
        except OSError:
            pass  # The host closed the channel after an expected failure.

    def serve(self):
        conn, _ = self.listener.accept()
        with conn, conn.makefile("rb") as stream:
            for line in stream:
                line = line.lstrip(b"\xff").strip()
                if not line:
                    continue
                request = json.loads(line)
                if self.raw and (reply := self.raw(request)) is not None:
                    conn.sendall(reply)
                    continue
                if request["execute"] == "guest-sync-delimited":
                    conn.sendall(b"\xff" + json.dumps({"return": request["arguments"]["id"]}).encode() + b"\n")
                    continue
                try:
                    reply = {"return": self.handle(request["execute"], request.get("arguments", {}))}
                except KeyError as exc:
                    reply = {"error": {"class": "GenericError", "desc": f"missing {exc}"}}
                conn.sendall(json.dumps(reply).encode() + b"\n")

    def handle(self, command, args):
        if command == "guest-info":
            return {"version": "9.2.0", "supported_commands": self.commands}
        if command == "guest-get-osinfo":
            return self.osinfo
        if command == "guest-file-open":
            path = args["path"]
            self.paths.append(path)
            if args["mode"] == "wb":
                self.files[path] = bytearray()
            elif path not in self.files or path in self.locked:
                raise KeyError(path)
            self.next += 1
            self.handles[self.next] = [path, 0]
            return self.next
        if command == "guest-file-write":
            path, _ = self.handles[args["handle"]]
            data = base64.b64decode(args["buf-b64"])
            self.files[path].extend(data)
            return {"count": len(data), "eof": False}
        if command == "guest-file-read":
            entry = self.handles[args["handle"]]
            data = bytes(self.files[entry[0]][entry[1]:entry[1] + args["count"]])
            entry[1] += len(data)
            return {"count": len(data), "buf-b64": base64.b64encode(data).decode(), "eof": not data}
        if command == "guest-file-close":
            del self.handles[args["handle"]]
            return {}
        if command == "guest-exec":
            return self.spawn(args)
        if command == "guest-exec-status":
            return self.status(args["pid"])
        raise KeyError(command)

    def spawn(self, args):
        assert args["path"] == windows.POWERSHELL
        argv = args["arg"]
        assert argv[:5] == windows.POWERSHELL_ARGS
        self.execs.append(argv[5:])
        self.next += 1
        if argv[5] == "-EncodedCommand":
            script = base64.b64decode(argv[6]).decode("utf-16-le")
            assert "C:\\kazeni-ci" in script
            self.procs[self.next] = dict(chunks=[], code=0, out=b"KAZENI-BOOTSTRAP 5.1.19041.4648\r\n")
            return {"pid": self.next}
        if argv[5:] == ["-File", windows_images.GUEST_SCRIPT]:
            self.procs[self.next] = dict(chunks=[], code=self.report[0], out=self.report[1])
            return {"pid": self.next}
        assert argv[5:7] == ["-File", windows.GUEST_RUNNER]
        action, rest = argv[7], argv[8:]
        assert all(part.isdigit() for part in rest)
        proc = dict(chunks=[], code=0, out=b"", capture=args["capture-output"])
        if action == "prepare":
            proc.update(self.prepare())
        elif action == "step":
            index = int(rest[0])
            text = self.files[f"{windows.GUEST_IN}\\step-{index}.ps1"].decode("utf-8-sig")
            code, chunks = self.steps.get(index, (0, [b"ok\r\n"]))
            proc.update(code=code, chunks=list(chunks), part=0, log=f"{windows.GUEST_OUT}\\step-{index}.log", text=text)
            self.files[proc["log"]] = bytearray()
            for name in ci_values.LIMITS:
                assert f"Create('{windows.values_file(index, name)}')" in text
                self.files[windows.values_file(index, name)] = bytearray(self.values.get((index, name), b""))
            self.locked.add(proc["log"])  # Windows refuses to share a log that is being written.
            if len(rest) > 1 and index in self.overrun:
                proc["until"] = time.monotonic() + int(rest[1])
        elif action == "inputs":
            proc.update(self.inputs(int(rest[0])))
        elif action == "artifact":
            proc.update(self.artifact(int(rest[0]), int(rest[1])))
        self.procs[self.next] = proc
        return {"pid": self.next}

    def prepare(self):
        manifest = json.loads(self.files[f"{windows.GUEST_IN}\\manifest.json"])
        source = bytes(self.files[f"{windows.GUEST_IN}\\source.tar"])
        if hashlib.sha256(source).hexdigest() != manifest["source"]["sha256"]:
            return dict(code=3, out=b"KAZENI-ERROR Source archive integrity check failed\r\n")
        with tarfile.open(fileobj=io.BytesIO(source)) as tar:
            for member in tar.getmembers():
                if member.isfile():
                    self.checkout[member.name.removeprefix("./")] = tar.extractfile(member).read()
        if manifest["dependency_count"]:
            if any(name.startswith(".kazeni-deps/") for name in self.checkout):
                return dict(code=3, out=b"KAZENI-ERROR The source tree already contains .kazeni-deps\r\n")
            for index, entry in enumerate(manifest["dependencies"]):
                data = bytes(self.files.pop(f"{windows.GUEST_IN}\\dep-{index}.bin"))
                assert hashlib.sha256(data).hexdigest() == entry["sha256"]
                self.checkout[".kazeni-deps/" + entry["name"]] = data
        return dict(out=f"KAZENI-PREPARED {manifest['dependency_count']}\r\n".encode())

    def inputs(self, count):
        entries = json.loads(self.files[f"{windows.GUEST_IN}\\inputs.json"])["entries"]
        assert len(entries) == count
        for index, entry in enumerate(entries):
            data = bytes(self.files.pop(f"{windows.GUEST_IN}\\input-{index}.bin"))
            assert (len(data), hashlib.sha256(data).hexdigest()) == (entry["size"], entry["sha256"])
            if entry["path"].lower() in map(str.lower, self.checkout):
                return dict(code=3, out=b"KAZENI-ERROR Input %d: its path already exists in the checkout\r\n" % (index + 1))
            self.checkout[entry["path"]] = data
        return dict(out=f"KAZENI-INPUTS {count}\r\n".encode())

    def artifact(self, index, limit):
        path = self.files[f"{windows.GUEST_IN}\\artifact-{index}.txt"].decode()
        if path not in self.checkout:
            return dict(code=3, out=b"KAZENI-ERROR Missing or unreadable regular artifact file\r\n")
        data = self.checkout[path]
        if len(data) > limit:
            return dict(code=3, out=b"KAZENI-ERROR Artifact exceeds size limit\r\n")
        self.files[f"{windows.GUEST_OUT}\\artifact-{index}.bin"] = bytearray(data)
        return dict(out=f"KAZENI-ARTIFACT {len(data)} {hashlib.sha256(data).hexdigest()}\r\n".encode())

    def status(self, pid):
        proc = self.procs[pid]
        if "log" in proc:
            log = self.task / f"step-{proc['log'][-5]}.log"
            self.observed.append(log.read_bytes() if log.exists() else None)
        if proc["chunks"]:
            chunk = proc["chunks"].pop(0)
            self.files[proc["log"]].extend(chunk)
            self.files[f"{proc['log']}.{proc['part']}"] = bytearray(chunk)
            proc["part"] += 1
            return {"exited": False}
        if "until" in proc:  # The runner stops its own job object at the limit.
            if time.monotonic() < proc["until"]:
                return {"exited": False}
            proc["code"] = 124
        if "log" in proc and not self.held:
            self.locked.discard(proc["log"])
        reply = {"exited": True, "exitcode": proc["code"]}
        if proc.get("capture", True):
            reply["out-data"] = base64.b64encode(proc["out"]).decode()
        return reply


class Harness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.task = Path(tmp.name) / "task"
        self.work = self.task / "vm"
        self.work.mkdir(parents=True)
        self.source = {"README.md": b"committed\n", "build/out.bin": bytes(range(256)) * 9}
        (self.work / "source.tar").write_bytes(archive(self.source))
        self.job = dict(steps=[dict(name="Build", run="Write-Output 'built'\n$x = 1"),
                               dict(name="Test", run="exit 0")],
                        artifacts=[dict(name="binary", path="build/out.bin")])
        (self.task / "job.json").write_text(json.dumps(self.job))
        self.data = dict(state="provisioning", commit="a" * 40)
        (self.task / "status.json").write_text(json.dumps(self.data))
        for name, value in (("POLL", 0.01), ("FRAME", 0.05)):
            patcher = patch.object(windows, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        capture = patch.object(vm, "capture", return_value=b"png")
        capture.start()
        self.addCleanup(capture.stop)
        self.guest = Mock()
        self.guest.poll.return_value = None

    def fake(self, **options):
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        fd = os.open(self.work, os.O_DIRECTORY)
        try:
            listener.bind(f"/proc/self/fd/{fd}/qga")
        finally:
            os.close(fd)
        listener.listen(1)
        guest = FakeWindows(listener, self.task, **options)
        guest.start()
        return guest

    def supervise(self, deadline=60):
        windows.supervise(self.task, self.data, self.guest, time.monotonic() + deadline, 0)


class Protocol(Harness):
    def test_runs_steps_streams_logs_stages_dependencies_and_exports(self):
        deps = self.work / "dependencies"
        deps.mkdir()
        (deps / "tool-1.2.zip").write_bytes(b"zip" * 1000)
        (deps / "lib.nupkg").write_bytes(b"\x00\xff" * 70000)
        fake = self.fake(steps={0: (0, [b"first line\r\n", b"API_TOKEN=hidden\r\n", b"\x1b[31mlast\r\n"])})
        self.supervise()
        status = read(self.task)
        self.assertEqual(status["state"], "exporting")
        self.assertEqual(status["runner"]["platform"], "windows-x64")
        self.assertEqual([s["exit_code"] for s in status["steps"]], [0, 0])
        log = (self.task / "step-0.log").read_text()
        self.assertIn("first line", log)
        self.assertIn("[redacted]", log)
        self.assertNotIn("hidden", log)
        self.assertNotIn("\x1b", log)
        # The host log already held the first chunk while the step was running.
        self.assertTrue(any(o and b"first line" in o and b"last" not in o for o in fake.observed))
        artifact = status["artifacts"][0]
        content = (self.task / "artifact-0.bin").read_bytes()
        self.assertEqual(content, self.source["build/out.bin"])
        self.assertEqual(artifact, dict(name="binary", size=len(content), sha256=hashlib.sha256(content).hexdigest()))
        self.assertEqual(fake.checkout[".kazeni-deps/tool-1.2.zip"], b"zip" * 1000)
        self.assertEqual(fake.checkout[".kazeni-deps/lib.nupkg"], b"\x00\xff" * 70000)
        self.assertEqual(bytes(fake.files[windows.GUEST_RUNNER]), windows.RUNNER.read_bytes())
        # Every guest file is host-named under the fixed root. Workflow text
        # and repository paths never reach a guest path or command line.
        self.assertTrue(all(p.startswith(windows.GUEST_ROOT + "\\") for p in fake.paths))
        self.assertFalse(any("build/out.bin" in p or "tool-1.2" in p for p in fake.paths))
        flat = json.dumps(fake.execs)
        self.assertNotIn("Write-Output", flat)
        self.assertNotIn("out.bin", flat)
        text = fake.procs[min(p for p, v in fake.procs.items() if "text" in v)]["text"]
        self.assertIn("$ErrorActionPreference = 'Stop'", text)
        self.assertIn("Write-Output 'built'\r\n$x = 1\r\n", text)
        self.assertEqual({p.name for p in self.task.iterdir()},
                         {"vm", "job.json", "status.json", "desktop.png", "step-0.log", "step-1.log",
                          "artifact-0.bin"})

    def test_failed_step_stops_before_next_step_and_artifacts(self):
        fake = self.fake(steps={0: (7, [b"broken\r\n"])})
        with self.assertRaisesRegex(RuntimeError, "Step 1 exited with code 7"):
            self.supervise()
        status = read(self.task)
        self.assertEqual(status["steps"][0]["exit_code"], 7)
        self.assertEqual(status["steps"][1], dict(name="Test", skipped=True))
        self.assertEqual(status["artifacts"], [])
        self.assertIn("broken", (self.task / "step-0.log").read_text())
        self.assertEqual(status["steps"][0]["log_bytes"], (self.task / "step-0.log").stat().st_size)
        self.assertFalse(any(e[2] == "artifact" for e in fake.execs if len(e) > 2))
        self.assertFalse(any(e[-1] == "1" and e[2] == "step" for e in fake.execs if len(e) > 3))

    def change(self, *steps, **job):
        self.job.update(job, steps=[dict(name=f"S{i}", run=f"command-{i}", **step) for i, step in enumerate(steps)])
        (self.task / "job.json").write_text(json.dumps(self.job))

    def test_conditions_tolerated_failures_environment_and_directory(self):
        self.change(dict(continue_on_error=True), dict(env={"MODE": "step", "NOTE": "'; exit 9 #\nâ"}),
                    {"if": "failure"}, dict(working_directory="sub dir/x"), {}, {"if": "failure"}, {"if": "always"},
                    env={"MODE": "job", "KEEP": ""})
        fake = self.fake(steps={0: (5, [b"tolerated\r\n"]), 3: (8, []), 6: (2, [])})
        with self.assertRaisesRegex(RuntimeError, "Step 4 exited with code 8"):
            self.supervise()
        steps = read(self.task)["steps"]
        self.assertEqual([step.get("exit_code", "skipped") for step in steps], [5, 0, "skipped", 8, "skipped", 0, 2])
        self.assertEqual([step["name"] for step in steps if step.get("continued")], ["S0"])
        self.assertTrue(steps[2]["skipped"])
        self.assertEqual(bytes(fake.files[f"{windows.GUEST_IN}\\step-3.dir"]), b"sub dir/x")
        self.assertNotIn(f"{windows.GUEST_IN}\\step-1.dir", fake.files)
        text = fake.files[f"{windows.GUEST_IN}\\step-1.ps1"].decode("utf-8-sig")
        encoded = base64.b64encode("'; exit 9 #\nâ".encode()).decode()
        self.assertIn(f"SetEnvironmentVariable('NOTE', [System.Text.Encoding]::UTF8.GetString("
                      f"[Convert]::FromBase64String('{encoded}'))", text)
        self.assertNotIn("exit 9", text)
        self.assertIn(base64.b64encode(b"step").decode(), text)
        self.assertNotIn(base64.b64encode(b"job").decode(), text)
        self.assertNotIn("sub dir", json.dumps(fake.execs))
        self.assertEqual(read(self.task)["artifacts"], [])

    def test_step_timeout_is_recorded_and_always_steps_still_run(self):
        self.change(dict(timeout_minutes=1), {}, {"if": "always"})
        fake = self.fake(steps={0: (0, [b"working\r\n"])}, overrun={0})
        with patch.object(ci_guest, "MINUTE", 1), self.assertRaisesRegex(RuntimeError, "Step 1 reached its 1-minute"):
            self.supervise()
        steps = read(self.task)["steps"]
        self.assertEqual((steps[0]["exit_code"], steps[0]["timed_out"]), (124, True))
        self.assertEqual((steps[1]["skipped"], steps[2]["exit_code"]), (True, 0))
        self.assertEqual((self.task / "step-0.log").read_text(), "working\n\n[Kazeni stopped this step at its 1-minute limit]\n")
        self.assertEqual([e[2:] for e in fake.execs if e[2:3] == ["step"]], [["step", "0", "1"], ["step", "2"]])

    def test_exit_124_before_the_limit_is_an_ordinary_failure(self):
        self.change(dict(timeout_minutes=1))
        self.fake(steps={0: (124, [])})
        with self.assertRaisesRegex(RuntimeError, "exited with code 124"):
            self.supervise()
        self.assertNotIn("timed_out", read(self.task)["steps"][0])

    def test_guest_that_ignores_the_limit_fails_the_job(self):
        self.change(dict(timeout_minutes=1), {"if": "always"})
        self.fake(overrun={0})
        with patch.object(windows, "STOP_GRACE", -60), self.assertRaisesRegex(RuntimeError, "did not stop"):
            self.supervise()
        self.assertEqual(len(read(self.task)["steps"]), 1)

    def test_cancellation_and_deadline_do_not_wait_for_always_steps(self):
        self.change({}, {"if": "always"})
        fake = self.fake(steps={0: (0, [b"tick\r\n"] * 100000)})
        with self.assertRaisesRegex(worker.Stopped, "expired"):
            self.supervise(deadline=1.5)
        self.assertEqual(len(read(self.task)["steps"]), 1)
        self.assertNotIn(["step", "1"], [e[2:] for e in fake.execs])

    def stage(self, *contents):
        directory = self.work / "inputs"
        directory.mkdir()
        self.data["inputs"] = []
        for index, (path, content) in enumerate(contents):
            (directory / str(index)).write_bytes(content)
            self.data["inputs"].append(dict(job="build", name=f"n{index}", path=path, size=len(content),
                                            sha256=hashlib.sha256(content).hexdigest()))
        (self.task / "status.json").write_text(json.dumps(self.data))

    def test_artifacts_of_earlier_jobs_reach_the_checkout(self):
        large = os.urandom(windows.TRANSFER * 3 + 5)
        self.stage(("dist/app.exe", large), ("empty", b""))
        fake = self.fake()
        self.supervise()
        self.assertEqual((fake.checkout["dist/app.exe"], fake.checkout["empty"]), (large, b""))
        self.assertNotIn("app.exe", json.dumps(fake.execs) + "".join(fake.paths))

    def test_input_never_replaces_a_tracked_file(self):
        self.stage(("readme.MD", b"other"))
        self.fake()
        with self.assertRaisesRegex(ValueError, "Input 1: its path already exists"):
            self.supervise()
        self.assertNotIn("steps", read(self.task))

    def test_changed_input_is_refused_before_it_is_placed(self):
        self.stage(("dist/app", b"built"))
        (self.work / "inputs/0").write_bytes(b"BUILT")
        self.fake()
        with self.assertRaisesRegex(ValueError, "changed before it reached the guest"):
            self.supervise()

    def test_log_is_truncated_without_reading_more(self):
        self.fake(steps={0: (0, [b"x" * 20000, b"y" * 20000, b"z" * 20000])})
        self.supervise()
        log = (self.task / "step-0.log").read_text()
        self.assertIn("truncated at 32 KiB", log)
        self.assertNotIn("z", log)
        self.assertLess(len(log), windows.MAX_LOG + 100)

    def test_log_held_by_a_background_process_keeps_the_live_output(self):
        for chunks, cut in (([b"first\r\n", b"second\r\n"], False), ([b"x" * 20000, b"y" * 20000], True)):
            with self.subTest(cut=cut):
                (self.work / "qga").unlink(missing_ok=True)
                self.fake(steps={0: (0, chunks)}, held=True)
                self.supervise()
                log = (self.task / "step-0.log").read_text()
                self.assertEqual("truncated at 32 KiB" in log, cut)
                self.assertIn(chunks[0].decode().strip(), log)
                if not cut:
                    self.assertIn("second", log)

    def test_rejects_non_windows_image_without_fallback(self):
        self.fake(osinfo={"id": "debian", "machine": "x86_64"})
        with self.assertRaisesRegex(RuntimeError, "never substitutes"):
            self.supervise()
        self.assertNotIn("steps", read(self.task))

    def test_rejects_other_architecture(self):
        self.fake(osinfo=dict(WINDOWS, machine="aarch64"))
        with self.assertRaisesRegex(RuntimeError, "not Windows x64"):
            self.supervise()

    def test_requires_enabled_guest_exec(self):
        commands = [dict(c, enabled=c["name"] != "guest-exec") for c in ENABLED]
        self.fake(commands=commands)
        with self.assertRaisesRegex(RuntimeError, "guest-exec"):
            self.supervise()

    def test_source_collision_with_dependency_directory(self):
        self.source[".kazeni-deps/tool.zip"] = b"repo"
        (self.work / "source.tar").write_bytes(archive(self.source))
        (self.work / "dependencies").mkdir()
        (self.work / "dependencies/tool.zip").write_bytes(b"cache")
        self.fake()
        with self.assertRaisesRegex(RuntimeError, "already contains .kazeni-deps"):
            self.supervise()

    def test_missing_artifact_and_size_limit(self):
        self.job["artifacts"] = [dict(name="gone", path="missing.txt")]
        (self.task / "job.json").write_text(json.dumps(self.job))
        self.fake()
        with self.assertRaisesRegex(ValueError, "Artifact gone: Missing"):
            self.supervise()

    def test_artifact_over_limit(self):
        with patch.object(windows.ci_guest, "MAX_FILE", 100):
            self.fake()
            with self.assertRaisesRegex(ValueError, "exceeds size limit"):
                self.supervise()

    def test_cancel_during_step(self):
        fake = self.fake(steps={0: (0, [b"tick\r\n"] * 1000)})

        def cancel():
            while not fake.observed:
                time.sleep(0.01)
            (self.task / "cancel").touch()
        threading.Thread(target=cancel, daemon=True).start()
        with self.assertRaisesRegex(worker.Stopped, "cancelled"):
            self.supervise()

    def test_deadline_during_step(self):
        self.fake(steps={0: (0, [b"tick\r\n"] * 100000)})
        with self.assertRaisesRegex(worker.Stopped, "expired"):
            self.supervise(deadline=1.5)

    def test_vm_exit_is_reported(self):
        self.guest.poll.return_value = 1
        self.guest.returncode = 1
        self.fake()
        with self.assertRaisesRegex(RuntimeError, "exited early"):
            self.supervise()

    def test_silent_agent_is_a_retryable_startup_timeout(self):
        self.fake(raw=lambda request: b"")
        with patch.object(windows, "HANDSHAKE", 0.5):
            with self.assertRaises(coding.StartupTimeout):
                self.supervise()

    def test_oversized_and_invalid_replies_fail(self):
        def huge(request):
            if request["execute"] == "guest-info":
                return b"{" + b" " * (windows.MAX_REPLY + 10)
        self.fake(raw=huge)
        with self.assertRaisesRegex(ValueError, "Oversized"):
            self.supervise()

    def test_guest_error_reply_is_bounded(self):
        self.fake(raw=lambda r: (b'{"error":{"desc":"' + b"\\u001b" + b"x" * 900 + b'"}}\n')
                  if r["execute"] == "guest-info" else None)
        with self.assertRaises(windows.GuestError) as caught:
            self.supervise()
        self.assertLess(len(str(caught.exception)), 200)
        self.assertNotIn("\x1b", str(caught.exception))

    def test_inconsistent_artifact_digest_fails(self):
        fake = self.fake()
        original = fake.artifact

        def tampered(index, limit):
            result = original(index, limit)
            fake.files[f"{windows.GUEST_OUT}\\artifact-{index}.bin"][0] ^= 1
            return result
        fake.artifact = tampered
        with self.assertRaisesRegex(ValueError, "Inconsistent artifact"):
            self.supervise()

    def test_bootstrap_failure_reports_guest_diagnostic(self):
        fake = self.fake()
        original = fake.spawn

        def spawn(args):
            reply = original(args)
            if args["arg"][5] == "-EncodedCommand":
                fake.procs[reply["pid"]].update(code=3, out=b"KAZENI-ERROR C:\\kazeni-ci already exists\r\n")
            return reply
        fake.spawn = spawn
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            self.supervise()


class Inputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def names(self):
        fd, names = windows.open_dependencies(self.work)
        if fd is not None:
            os.close(fd)
        return names

    def test_dependency_cache_is_optional_and_sorted(self):
        self.assertEqual(self.names(), [])
        deps = self.work / "dependencies"
        deps.mkdir()
        self.assertEqual(self.names(), [])
        for name in ("b.zip", "A_1.tar.gz", "c-2"):
            (deps / name).write_bytes(b"x")
        self.assertEqual(self.names(), ["A_1.tar.gz", "b.zip", "c-2"])

    def test_rejects_unsafe_dependency_names(self):
        for name in ("..", ".hidden", "con", "NUL.txt", "com1.zip", "a b", "trailing.", "x" * 101,
                     "a:b", "a\\b", "é.zip"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    windows.dependency_name(name)
        self.assertEqual(windows.dependency_name("console.zip"), "console.zip")

    def test_rejects_case_collisions_and_too_many(self):
        deps = self.work / "dependencies"
        deps.mkdir()
        (deps / "Tool.zip").write_bytes(b"1")
        (deps / "tool.zip").write_bytes(b"2")
        with self.assertRaisesRegex(ValueError, "collide"):
            self.names()
        shutil.rmtree(deps)
        deps.mkdir()
        for n in range(windows.MAX_DEPENDENCIES + 1):
            (deps / f"f{n}").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "At most"):
            self.names()

    def test_rejects_symlinked_cache_and_non_regular_entries(self):
        target = self.work / "elsewhere"
        target.mkdir()
        (self.work / "dependencies").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "real directory"):
            self.names()
        (self.work / "dependencies").unlink()
        deps = self.work / "dependencies"
        deps.mkdir()
        (deps / "link").symlink_to(target / "secret")
        (target / "secret").write_bytes(b"host only")
        fd, names = windows.open_dependencies(self.work)
        try:
            with self.assertRaisesRegex(ValueError, "regular file"):
                windows._open_regular("link", fd)
            os.mkdir("dir", dir_fd=fd)
            with self.assertRaisesRegex(ValueError, "regular file"):
                windows._open_regular("dir", fd)
            os.mkfifo("pipe", dir_fd=fd)
            with self.assertRaisesRegex(ValueError, "regular file"):
                windows._open_regular("pipe", fd)
        finally:
            os.close(fd)

    def test_transfer_limits(self):
        path = self.work / "big"
        path.write_bytes(b"x" * 1000)
        fd = os.open(path, os.O_RDONLY)
        try:
            with self.assertRaisesRegex(ValueError, "limit"):
                list(windows._stream(fd, 999, hashlib.sha256()))
        finally:
            os.close(fd)

    def test_artifact_paths(self):
        for path in ("a/b.txt", "dist/app.exe", "x"):
            self.assertEqual(windows.artifact_path(path), path)
        for path in ("", "/abs", "a//b", "../x", "a/./b", "C:/x", "a\\b", "nul", "dir/aux.txt",
                     "a/b.", "a/b ", 'a"b', "a|b", "a<b", "a\x01"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    windows.artifact_path(path)

    def test_step_script_wraps_command_and_never_spans_command_line(self):
        content = windows.script("Write-Output 'é'\nexit 4")
        self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
        text = content.decode("utf-8-sig")
        self.assertIn("Write-Output 'é'\r\nexit 4\r\n", text)
        self.assertNotIn("\r\r", text)
        self.assertTrue(text.rstrip().endswith("exit 0"))

    def test_runner_script_matches_host_layout(self):
        runner = windows.RUNNER.read_text()
        self.assertIn("$Root = 'C:\\kazeni-ci'", runner)
        self.assertIn("'.kazeni-deps'", runner)
        for marker in ("KAZENI-PREPARED", "KAZENI-ARTIFACT", "KAZENI-ERROR", "ReparsePoint"):
            self.assertIn(marker, runner)
        self.assertIn("C:\\kazeni-ci", windows.BOOTSTRAP)


class Launch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_isolated_arguments(self):
        args = windows.arguments(Path("/fw/OVMF_CODE.fd"), False)
        joined = " ".join(args)
        self.assertIn("-nodefaults", args)
        self.assertEqual(args[args.index("-nic") + 1], "none")
        self.assertEqual(args[args.index("-m") + 1], "4G")
        self.assertEqual(args[args.index("-smp") + 1], "2")
        self.assertIn("accel=kvm", joined)
        self.assertIn("file=disk.qcow2", joined)
        self.assertIn("name=org.qemu.guest_agent.0", joined)
        for forbidden in ("-netdev", "-virtfs", "-fsdev", "vhost-user", "smb=", "-net ", "-cdrom",
                          "snapshot", "-hda", "media=cdrom"):
            self.assertNotIn(forbidden, joined)
        self.assertEqual(windows.arguments(Path("/fw"), True)[windows.arguments(Path("/fw"), True).index("-display") + 1], "gtk")

    def test_launch_creates_overlay_and_never_attaches_base_image(self):
        image = self.root / "win.qcow2"
        image.write_bytes(b"QFI\xfb")
        calls = []
        info = json.dumps({"format": "qcow2", "format-specific": {"type": "qcow2", "data": {}}}).encode()

        def run(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, info, b"")
        code, template = self.root / "code.fd", self.root / "vars.fd"
        code.write_bytes(b"c")
        template.write_bytes(b"v")
        work = self.root / "work"
        work.mkdir()
        with patch.object(windows.subprocess, "run", side_effect=run), \
                patch.object(windows.confine, "launch") as popen, \
                patch.object(windows.shutil, "disk_usage") as disk, \
                patch.object(vm, "find_firmware", return_value=(code, template)):
            disk.return_value.free = 10 * windows.DISK_MARGIN
            windows.launch(work, image)
            (work / "qemu.log").unlink()
            disk.return_value.free = windows.DISK_MARGIN
            with self.assertRaisesRegex(ValueError, "free disk space"):
                windows.launch(work, image)
        self.assertEqual(calls[1][0], ["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                                       "-b", str(image), "disk.qcow2"])
        self.assertEqual(calls[1][1]["cwd"], work)
        args = popen.call_args[0][0]
        self.assertIn("cache=unsafe", " ".join(args))  # The stubbed qemu-img made no overlay to probe.
        self.assertNotIn(str(image), " ".join(args))
        self.assertEqual(popen.call_args[0][1], work)
        self.assertEqual(popen.call_args[1]["readonly"], [code, image])
        self.assertEqual(popen.call_args[1]["file_limit"], 9 * windows.DISK_MARGIN)
        self.assertEqual((work / "vars.fd").read_bytes(), b"v")

    def test_overlay_bypasses_the_page_cache_only_where_direct_reads_work(self):
        overlay = self.root / "disk.qcow2"
        overlay.write_bytes(bytes(8192))
        direct = windows.DIRECT + ",backing.cache.direct=off"
        with patch.object(windows.os, "preadv", return_value=4096):
            self.assertEqual(windows.disk_cache(overlay), direct)
        for name, change in (("open", dict(side_effect=OSError(22, "Invalid argument"))),
                             ("preadv", dict(side_effect=OSError(22, "Invalid argument"))),
                             ("preadv", dict(return_value=512))):
            with self.subTest(name=name, change=change), patch.object(windows.os, name, **change):
                self.assertEqual(windows.disk_cache(overlay), "cache=unsafe")
        self.assertIn(direct, " ".join(windows.arguments(Path("/fw"), False, direct)))

    @unittest.skipUnless(shutil.which("qemu-img") and shutil.which("qemu-io"), "qemu-io unavailable")
    def test_qemu_accepts_the_chosen_cache_options(self):
        base, overlay = self.root / "base.qcow2", self.root / "disk.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", base, "1M"], check=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", base, overlay], check=True)
        options = windows.disk_cache(overlay).replace("cache=unsafe", "cache.no-flush=on")
        subprocess.run(["qemu-io", "--image-opts", f"driver=qcow2,file.filename={overlay},{options}",
                        "-c", "write 0 64k", "-c", "read 64k 64k"], check=True, capture_output=True)

    def test_check_image_rejects_bad_inputs(self):
        with self.assertRaisesRegex(ValueError, "absolute"):
            windows.check_image(Path("relative.qcow2"))
        raw = self.root / "raw.img"
        raw.write_bytes(b"\0" * 512)
        with self.assertRaisesRegex(ValueError, "qcow2"):
            windows.check_image(raw)
        with self.assertRaisesRegex(ValueError, "regular"):
            windows.check_image(self.root)

    @unittest.skipUnless(shutil.which("qemu-img"), "qemu-img unavailable")
    def test_check_image_with_qemu_img(self):
        base = self.root / "base.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", base, "16M"], check=True)
        windows.check_image(base)
        child = self.root / "child.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", base, child], check=True)
        with self.assertRaisesRegex(ValueError, "standalone"):
            windows.check_image(child)
        external = self.root / "external.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-o",
                        f"data_file={self.root / 'data.raw'}", external, "16M"], check=True)
        with self.assertRaisesRegex(ValueError, "external data file"):
            windows.check_image(external)

    @unittest.skipUnless(shutil.which("qemu-system-x86_64") and shutil.which("qemu-img")
                         and os.access("/dev/kvm", os.R_OK | os.W_OK), "KVM or QEMU unavailable")
    def test_real_qemu_accepts_arguments_and_leaves_base_image_unchanged(self):
        base = self.root / "base.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", base, "64M"], check=True)
        before = hashlib.sha256(base.read_bytes()).hexdigest()
        task = self.root / "task"
        work = task / "vm"
        work.mkdir(parents=True)
        (task / "job.json").write_text(json.dumps(dict(steps=[], artifacts=[])))
        (task / "status.json").write_text("{}")
        try:
            vm.find_firmware()
        except ValueError:
            # A clean CI checkout has no downloaded OVMF files. Keep the real
            # QEMU overlay, sockets and timeout test with an idle reset vector.
            code, variables = self.root / "code.fd", self.root / "vars.fd"
            rom = bytearray(128 * 1024)
            rom[-16:-12] = b"\xfa\xf4\xeb\xfd"  # cli, hlt, jump back to hlt
            code.write_bytes(rom)
            variables.write_bytes(bytes(128 * 1024))
            self.enterContext(patch.dict(os.environ, OVMF_CODE=str(code), OVMF_VARS=str(variables)))
        guest = windows.launch(work, base)
        try:
            with patch.object(windows, "HANDSHAKE", 3), patch.object(vm, "capture"):
                with self.assertRaises(coding.StartupTimeout):
                    windows.supervise(task, {}, guest, time.monotonic() + 30, 0)
            self.assertIsNone(guest.poll(), (work / "qemu.log").read_text())
            self.assertTrue((work / "monitor").exists())
            info = json.loads(subprocess.check_output(["qemu-img", "info", "-U", "--output=json",
                                                       work / "disk.qcow2"]))
            self.assertEqual(info["backing-filename"], str(base))
        finally:
            vm.stop(guest)
        self.assertEqual(hashlib.sha256(base.read_bytes()).hexdigest(), before)


@unittest.skipUnless(QEMU_GA, "qemu-ga unavailable")
class RealAgent(unittest.TestCase):
    """Exercise the client against the real guest agent binary on this Linux host."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        sock = self.root / "qga.sock"
        self.proc = subprocess.Popen([QEMU_GA, "-m", "unix-listen", "-p", str(sock), "-t", str(self.root)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # qemu-ga can stall during shutdown after a socket disconnect.
        self.addCleanup(vm.stop, self.proc)
        for _ in range(100):
            if sock.exists():
                break
            time.sleep(0.05)
        self.conn = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.conn.close)
        self.conn.connect(str(sock))
        self.agent = windows.Agent(self.conn, lambda: None)

    def test_sync_discards_parse_errors_and_stale_replies(self):
        self.conn.sendall(b'garbage{"execute":"guest-sync-delimited","arguments":{"id":999}}\n')
        windows.handshake(self.agent, timeout=10)
        windows.handshake(self.agent, timeout=10)
        self.assertIsInstance(self.agent.call("guest-ping"), dict)

    def test_refuses_linux_guest(self):
        windows.handshake(self.agent, timeout=10)
        with self.assertRaisesRegex(RuntimeError, "not Windows x64"):
            windows.inspect(self.agent)

    def test_file_round_trip_tail_and_errors(self):
        windows.handshake(self.agent, timeout=10)
        path = str(self.root / "payload")
        data = os.urandom(windows.TRANSFER * 2 + 17)
        self.assertEqual(windows.write_file(self.agent, path, windows._pieces(data)), len(data))
        self.assertEqual(windows.read_file(self.agent, path, len(data)), data)
        with self.assertRaisesRegex(ValueError, "limit"):
            windows.read_file(self.agent, path, len(data) - 1)
        with self.assertRaises(windows.GuestError):
            windows.read_file(self.agent, str(self.root / "missing"), 10)
        log = self.root / "log"
        tail = windows.Tail(self.agent, str(log))
        self.assertFalse(tail.poll())
        log.write_bytes(b"one\n")
        self.assertTrue(tail.poll())
        with log.open("ab") as stream:
            stream.write(b"two\n")
        self.assertTrue(tail.poll())
        self.assertFalse(tail.poll())
        self.assertEqual(tail.text(), "one\ntwo\n")
        tail.close()

    def test_log_parts_are_read_in_bounded_amounts(self):
        windows.handshake(self.agent, timeout=10)
        log = self.root / "parts"
        for number in range(2 * windows.PARTS + 5):
            (self.root / f"parts.{number}").write_bytes(b"x")
        tail = windows.Tail(self.agent, str(log))
        self.assertTrue(tail.poll())
        self.assertEqual(tail.part, windows.PARTS)
        tail.finish()
        self.assertEqual(len(tail.data), 2 * windows.PARTS + 5)
        (self.root / "empty.0").touch()
        with self.assertRaisesRegex(ValueError, "empty log part"):
            windows.Tail(self.agent, str(self.root / "empty")).poll()

    def test_device_names_are_refused_as_workflows_refuse_them(self):
        for name in ("COM\u00b9.txt", "CON .txt", "CONIN$", "conout$.log", "nul", "a/LPT3.txt", "a.", "a "):
            with self.subTest(name), self.assertRaises(ValueError):
                windows.artifact_path(name)
        self.assertEqual(windows.artifact_path("console/COM10.txt"), "console/COM10.txt")

    def test_exec_status_exit_code_and_output(self):
        windows.handshake(self.agent, timeout=10)
        result = self.agent.call("guest-exec", path="/bin/sh", arg=["-c", "printf out; exit 5"],
                                 **{"capture-output": True})
        code, out, _ = windows.wait(self.agent, windows._field(result, "pid", int), lambda: None)
        self.assertEqual((code, out), (5, b"out"))


if __name__ == "__main__":
    unittest.main()
