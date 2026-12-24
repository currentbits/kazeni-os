"""Owner policy, digest pinning, guest staging and live log boundaries."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from kazeni import ci, ci_deps, ci_guest, worker, windows
from kazeni.controller import read, record


class Inputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        repo = self.root / "repo"
        repo.mkdir()
        self.engine = ci.CI(repo, state_dir=self.root / "state")
        self.owner = self.engine.owner
        self.policy = self.root / "policy.json"
        self.data = b"example\x00file"
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.spec = {"sha256": self.digest, "url": "https://example.invalid/dependency"}
        self.config = {"dependencies": {"input": self.spec}}
        self.jobs = {"build": {"dependencies": ["input"]}}
        self.cache = self.owner.tasks.parent / "ci-cache" / self.digest
        env = patch.dict(os.environ, KAZENI_CI_POLICY=str(self.policy))
        env.start()
        self.addCleanup(env.stop)

    def prepare(self):
        self.policy.write_text(json.dumps(self.config))
        self.policy.chmod(0o600)
        return ci_deps.prepare(self.owner, self.jobs)

    def test_explicit_download_then_offline_and_tamper_detection(self):
        with patch.object(ci_deps, "fetch", return_value=self.data) as fetch:
            with self.assertRaisesRegex(ValueError, "Offline"):
                self.prepare()
            fetch.assert_not_called()
            self.config["allow_downloads"] = True
            pins = self.prepare()
            fetch.assert_called_once_with(self.spec["url"])
            self.config["allow_downloads"] = False
            os.utime(self.cache, (1, 1))
            self.assertEqual(self.prepare(), pins)
            self.assertGreater(self.cache.stat().st_mtime, time.time() - 60)  # Cleanup keeps recent use.
            self.assertEqual(fetch.call_count, 1)
        task = self.owner.tasks / ("f"*24)
        (task / "vm").mkdir(parents=True)
        ci_deps.stage(task, pins)
        self.assertEqual((task / "vm/dependencies/input").read_bytes(), self.data)
        self.cache.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.prepare()
        other = self.owner.tasks / ("d"*24)
        (other / "vm").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            ci_deps.stage(other, pins)

    def test_invalid_or_unapproved_inputs_never_reach_the_cache(self):
        self.config["allow_downloads"] = True
        with patch.object(ci_deps, "fetch", return_value=b"wrong"):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.prepare()
        self.assertFalse(self.cache.exists())
        self.jobs["build"]["dependencies"] = ["other"]
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.prepare()
        self.policy.chmod(0o644)
        with self.assertRaises(PermissionError):
            ci_deps.prepare(self.owner, self.jobs)
        with patch.dict(os.environ, KAZENI_CI_POLICY=str(self.owner.repo / "policy")):
            with self.assertRaisesRegex(ValueError, "outside"):
                ci_deps.prepare(self.owner, self.jobs)
        self.assertEqual(ci_deps.prepare(self.owner, {"x": {}}), {})

    def test_local_input_is_limited_and_outside_source(self):
        local = self.root/"input"
        local.write_bytes(self.data)
        del self.spec["url"]
        self.spec["path"] = str(self.owner.repo / "file")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.prepare()
        self.spec["path"] = str(local)
        with patch.object(ci_deps, "MAX_FILE", 4), self.assertRaisesRegex(ValueError, "size"):
            self.prepare()
        self.assertEqual(self.prepare(), {"input": self.digest})
        self.assertEqual(self.cache.read_bytes(), self.data)

    def test_plain_http_and_embedded_authority_are_not_downloaded(self):
        with patch("urllib.request.build_opener") as client:
            for url in ("http://example.org/blob", "https://user:pass@example.org/a", "file:///etc/hosts"):
                with self.assertRaises(ValueError):
                    ci_deps.fetch(url)
            client.assert_not_called()
        self.assertIsNone(ci_deps.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.org"))

    def test_windows_is_never_replaced_by_linux(self):
        windows = {"win": {"runs_on": "windows-x64"}}
        with patch.dict(os.environ, KAZENI_WINDOWS_IMAGE=""):
            with self.assertRaisesRegex(ValueError, "KAZENI_WINDOWS_IMAGE"):
                self.engine._images(windows | {"linux": {"runs_on": "linux-x64"}})
        stub = self.root / "windows.qcow2"
        stub.touch()
        with patch.dict(os.environ, KAZENI_WINDOWS_IMAGE=str(stub)):
            self.assertEqual(self.engine._images(windows), {"windows-x64": stub})
        with self.assertRaisesRegex(ValueError, "platform"):
            self.engine._images({"mac": {"runs_on": "macos"}})

    def test_windows_worker_routes_and_cleans_up(self):
        image = self.root / "image.qcow2"
        image.touch()
        task = self.owner.tasks / ("e" * 24)
        task.mkdir()
        now = time.time()
        record(task, {}, mode="ci", platform="windows-x64", commit="a" * 40,
               created_at=now, expires_at=now + 90, image_identity=ci.image_identity(image))
        reservation = Mock()
        guest = Mock(pid=999, vm_pid=999, level="filter")
        with (patch.object(worker.scheduler, "reserve", return_value=(reservation, None)) as reserve,
              patch.object(worker, "snapshot"), patch.object(worker.signal, "signal"),
              patch.object(worker.vm, "launch") as linux, patch.object(worker.vm, "stop") as stop,
              patch.object(windows, "launch", return_value=guest) as launch,
              patch.object(windows, "supervise") as supervise):
            worker.run(task, self.owner.repo, image, False, 0)
        self.assertTrue(reserve.call_args.kwargs["windows"])
        linux.assert_not_called()
        launch.assert_called_once_with(task / "vm", image, False, disks=[])
        self.assertIs(supervise.call_args.args[2], guest)
        stop.assert_called_once_with(guest)
        reservation.close.assert_called_once()
        self.assertEqual(read(task)["outcome"], "success")
        self.assertFalse((task / "vm").exists())

    def test_follow_emits_each_line_once_through_completion(self):
        key = "a" * 24
        path = self.owner.tasks / key
        path.mkdir()
        record(path, {}, id=key)
        log = path / "step-0.log"
        def updates():
            for text, state in [("first\n", "running"), ("first\n", "running"),
                                ("first\nlast\n", "success")]:
                log.write_text(text)
                item = dict(task_id=key, state=state, steps=[{"name": "Build"}])
                yield dict(state=state, jobs={"build": item})
        with patch.object(self.engine, "status", side_effect=updates()), patch.object(ci.time, "sleep"):
            self.assertEqual(list(self.engine.follow(key)), ["[build] Build", "[build] first",
                                                             "[build] last", "[build] success"])


class LiveLogs(unittest.TestCase):
    def test_partial_secret_not_exposed_and_late_exit_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp)
            data = dict(steps=[{}])
            session = Mock()
            path = task / "step-0.log"
            def response(value):
                return {"ok": True, "exit_code": 0, "output": value}

            first = b"started\nPASSWORD=priv"
            second = b"ate\nfinished\n"
            def replies():
                for _ in range(3):  # directory, step file and start
                    yield response("")
                yield response("running -1 " + base64.b64encode(first).decode() + "\n")
                self.assertEqual(path.read_text(), "started\n")
                self.assertEqual(read(task)["steps"][0]["log_bytes"], 8)
                yield response(f"9 {len(first)+len(second)} " + base64.b64encode(second).decode() + "\n")
                yield response("4 YT0xCg==\n0 \n0 \n0 \n")
            session.send.side_effect = replies()
            with patch.object(ci_guest.time, "sleep"):
                code = ci_guest.run_step(session, task, data, 0, dict(run="exit 9"))
            self.assertEqual(code, (9, False, dict(output=b"a=1\n", env=b"", path=b"", summary=b"")))
            self.assertEqual(path.read_text(), "started\nPASSWORD=[redacted]\nfinished\n")

    def test_bad_guest_log_lengths_fail_closed(self):
        session = Mock()
        session.send.side_effect = [*[dict(ok=True, exit_code=0, output="")] * 3,
                                    dict(ok=True, exit_code=0, output="0 3 eA==\n")]
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "Inconsistent"):
            ci_guest.run_step(session, Path(tmp), dict(steps=[{}]), 0, dict(run="echo x"))
