import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from kazeni import artifact_cache as cache, ci, ci_dispatch, ci_distributed, peers
from kazeni.controller import record
from kazeni.mission import Mission


def key(data):
    return hashlib.sha256(data).hexdigest(), len(data)


class Cache(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.engine = ci.CI(self.repo, state_dir=self.state)

    def test_project_private_storage_verifies_bytes_and_supports_clear(self):
        sibling = self.root / "other-project"
        sibling.mkdir()
        other = ci.CI(sibling, state_dir=self.state)
        data = b"payload"
        digest, size = key(data)
        with self.assertRaises(ValueError):
            cache.store(self.engine, digest, size, b"corrupt")
        self.assertEqual(cache.inspect(self.engine)["entries"], 0)
        cache.store(self.engine, digest, size, data)
        entry = self.engine.owner.tasks / cache.CACHE / digest
        self.assertEqual(entry.stat().st_mode & 0o777, 0o600)
        self.assertEqual(entry.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(cache.load(self.engine, digest, size), data)
        self.assertIsNone(cache.load(other, digest, size))
        cache.store(other, digest, size, data)
        self.assertEqual(cache.inspect(self.engine, clear=True), dict(removed_entries=1, removed_bytes=size))
        self.assertIsNone(cache.load(self.engine, digest, size))
        self.assertEqual(cache.load(other, digest, size), data)

    def test_size_and_entry_limits_with_recent_use(self):
        with patch.object(cache, "MAX_BYTES", 4), patch.object(cache, "MAX_ENTRIES", 2):
            for data in (b"aa", b"bb"):
                cache.store(self.engine, *key(data), data)
            os.utime(self.engine.owner.tasks / cache.CACHE / key(b"bb")[0], (1, 1))
            self.assertEqual(cache.load(self.engine, *key(b"aa")), b"aa")
            cache.store(self.engine, *key(b"ccc"), b"ccc")
            self.assertEqual(cache.inspect(self.engine), dict(entries=1, bytes=3, max_entries=2, max_bytes=4))
            self.assertIsNone(cache.load(self.engine, *key(b"aa")))
            cache.store(self.engine, *key(b""), b"")
            self.assertEqual(cache.load(self.engine, *key(b"")), b"")
            cache.store(self.engine, *key(b"d"), b"d")
            self.assertEqual(cache.inspect(self.engine)["entries"], 2)

    def test_concurrent_insertions_share_one_blob(self):
        data = b"shared"
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: cache.store(self.engine, *key(data), data), range(32)))
        self.assertEqual(cache.inspect(self.engine)["entries"], 1)
        self.assertEqual(cache.load(self.engine, *key(data)), data)

    def test_corruption_refetches_and_legacy_worker_always_sends_bytes(self):
        payload = b"verified"
        digest, size = key(payload)
        expected = dict(sha256=digest, size=size)
        worker = dict(id="d" * 32, worker="builder", fingerprint="a" * 64)
        calls = []

        def transport(_owner, _peer, request, **_):
            calls.append(request["op"])
            if request["op"] == "ci_artifact_check":
                return dict(ok=True, name="output", **expected)
            return dict(ok=True, data=base64.b64encode(payload).decode("ascii"))

        def fetch(call=transport):
            return ci_dispatch.worker_artifact(self.engine, worker, "build", "output", expected, call=call)

        self.assertEqual(fetch(), payload)
        entry = self.engine.owner.tasks / cache.CACHE / digest
        entry.write_bytes(b"corrupt!")
        self.assertEqual(fetch(), payload)
        self.assertEqual(calls, ["ci_artifact", "ci_artifact_check", "ci_artifact"])
        self.assertEqual(entry.read_bytes(), payload)

        def legacy(*args, **kwargs):
            if args[2]["op"] == "ci_artifact_check":
                calls.append(args[2]["op"])
                return dict(ok=False, refused=True, error="Invalid request")
            return transport(*args, **kwargs)

        self.assertEqual(fetch(legacy), payload)
        self.assertEqual(calls[-2:], ["ci_artifact_check", "ci_artifact"])


class Loopback(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        controller_repo, worker_repo = root / "controller", root / "worker"
        controller_repo.mkdir()
        worker_repo.mkdir()
        subprocess.run(["git", "-C", worker_repo, "init", "-q"], env=ci.git_env(), check=True)
        self.engine = ci.CI(controller_repo, state_dir=root / "controller-state")
        worker_state = root / "worker-state"
        self.source = ci.CI(worker_repo, state_dir=worker_state)
        self.worker = Mission(worker_repo, state_dir=worker_state)
        self.controller = ci_dispatch.peer_owner(self.engine)
        client_cert, self.controller_pin = peers.identity(self.controller)
        worker_cert, self.worker_pin = peers.identity(self.worker)
        listener = self.enterContext(peers.server(self.worker, loopback=True, port=0))
        thread = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(listener.shutdown)
        peers.register(self.controller, "builder", worker_cert, self.worker_pin, address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
        peers.register(self.worker, "controller", client_cert, self.controller_pin, scopes=["status"])
        self.commit = "a" * 40
        self.payload = b"identical output"
        self.grant([self.commit])

    def grant(self, commits):
        peers.grant_ci(self.worker, "controller", ["verify.yml"], "refs/heads/main", job_commits=commits)

    def seed(self, digit, job):
        dispatch, parent = digit * 32, (digit + "f") * 16
        run_id, task_id = digit * 24, ("a" + digit) * 12
        digest, size = key(self.payload)
        entry = dict(name="output", sha256=digest, size=size)
        task = self.source.owner.tasks / task_id
        task.mkdir(mode=0o700)
        record(task, {})
        path = task / "artifact-0.bin"
        path.write_bytes(self.payload)
        run = self.source.runs / run_id
        run.mkdir(mode=0o700)
        record(run, dict(id=run_id, state="success", jobs={job: dict(state="success", task_id=task_id,
                                                                     artifacts=[entry])}))
        ci_dispatch._create(ci_dispatch._claim(self.source, self.controller_pin, dispatch),
                            dict(dispatch=dispatch, commit=self.commit, workflow="verify.yml",
                                 job=job, run_id=run_id))
        ci_dispatch._save(self.engine, dict(id=parent, kind="distributed", controller=self.controller_pin,
                                           workers={"builder": self.worker_pin},
                                           jobs={job: dict(state="success", worker="builder", dispatch_id=dispatch,
                                                           artifacts=[entry])}))
        return parent, path

    def test_warm_cache_reuses_bytes_across_jobs_and_runs_after_live_checks(self):
        first, _ = self.seed("1", "build")
        second, path = self.seed("2", "package")
        calls = []

        def transport(owner, worker, request, **pins):
            reply = peers.call(owner, worker, request, **pins)
            calls.append((request["op"], "data" in reply))
            return reply

        def fetch(run=second, job="package"):
            return ci_distributed.artifact(self.engine, run, job, "output", call=transport)

        self.assertEqual(fetch(first, "build"), self.payload)
        self.assertEqual(fetch(), self.payload)
        self.assertEqual(calls, [("ci_artifact", True), ("ci_artifact_check", False)])
        self.assertEqual(cache.inspect(self.engine)["entries"], 1)

        self.grant(["b" * 40])
        with self.assertRaisesRegex(PermissionError, "Commit not granted"):
            fetch()
        self.grant([self.commit])
        peers.revoke_ci(self.worker, "controller")
        with self.assertRaisesRegex(PermissionError, "Permission denied"):
            fetch()
        self.grant([self.commit])
        path.write_bytes(b"!" * len(self.payload))
        with self.assertRaisesRegex(PermissionError, "integrity check failed"):
            fetch()
        path.unlink()
        with self.assertRaisesRegex(PermissionError, "artifact file is unavailable"):
            fetch()
        self.assertEqual(calls[-4:], [("ci_artifact_check", False)] * 4)
        peers.revoke(self.controller, "builder")
        with self.assertRaisesRegex(LookupError, "Unknown worker peer"):
            fetch()
        self.assertEqual(cache.inspect(self.engine)["entries"], 1)
