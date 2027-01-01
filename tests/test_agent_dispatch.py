"""Opt-in agent dispatch over pinned peer TLS: grants, refusals, routing, ownership and reconciliation."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, peers, scheduler, workers
from kazeni.controller import git_env
from kazeni.mission import Mission

TASK = "a" * 24
PATCH = b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                                    *args], env=git_env(), stderr=subprocess.DEVNULL).decode().strip()


class FakeSessions:
    """Stands in for the worker's VM sessions: no KVM, no model calls."""

    def __init__(self):
        self.launched, self.cancelled, self.states, self.fail = [], [], {}, None
        self.agent, self.side_effect = {}, None

    def launch_agent(self, title, lease, **kwargs):
        if self.side_effect:
            self.side_effect()
        if self.fail:
            raise self.fail
        task_id = f"{len(self.launched):024x}"
        self.launched.append(dict(kwargs, title=title, lease=lease, id=task_id))
        self.states[task_id] = dict(state="running")
        return {"id": task_id}

    def status(self, task_id):
        if task_id not in self.states:
            raise LookupError(task_id)
        return self.states[task_id]

    def cancel(self, task_id):
        self.cancelled.append(task_id)
        self.states[task_id] = dict(state="closed", outcome="cancelled")

    def patch(self, task_id):
        if self.states[task_id] != dict(state="closed", outcome="success"):
            raise ValueError("No completed patch for this task")
        return PATCH

    def finish(self, task_id, agent="finished"):
        self.states[task_id] = dict(state="closed", outcome="success")
        self.agent[task_id] = agent

    def agent_state(self, _mission, task_id):
        return self.agent.get(task_id)


class DispatchFixture(unittest.TestCase):
    def setUp(self, *, mock_pool=True):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        image = self.root / "image"
        image.write_bytes(b"image")
        self.controller_repo = self.root / "controller"
        self.controller_repo.mkdir()
        git(self.controller_repo, "init", "-q", "-b", "main")
        (self.controller_repo / "README").write_text("project\n")
        git(self.controller_repo, "add", ".")
        git(self.controller_repo, "commit", "-qm", "Start")
        self.worker_repo = self.root / "worker"
        subprocess.check_call(["git", "clone", "-q", self.controller_repo, self.worker_repo],
                              env=git_env(), stderr=subprocess.DEVNULL)
        self.commit = git(self.worker_repo, "rev-parse", "HEAD")
        self.worker = Mission(self.worker_repo, image=image, state_dir=self.root / "worker-state")
        self.controller = Mission(self.controller_repo, image=image, state_dir=self.root / "controller-state")
        self.sessions = FakeSessions()
        self.worker.launch_agent = self.sessions.launch_agent
        self.worker.patch = self.sessions.patch
        self.worker.cancel = self.sessions.cancel
        self.worker._owner.status = self.sessions.status
        self.host = self.enterContext(patch.object(agent_dispatch, "host_available", return_value=(2, "")))
        if mock_pool:
            self.pool_slots = self.enterContext(patch.object(scheduler, "preview",
                                                            return_value=dict(available=2, reason="")))
        self.enterContext(patch.object(agent_dispatch, "agent_state", self.sessions.agent_state))
        self.client_cert, self.client_pin = peers.identity(self.controller)
        worker_cert, self.worker_pin = peers.identity(self.worker)
        self.listener = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        thread = Thread(target=self.listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.listener.shutdown)
        peers.register(self.controller, "builder", worker_cert, self.worker_pin, address="127.0.0.1",
                       port=self.listener.server_address[1], loopback=True)
        peers.register(self.worker, "controller", self.client_cert, self.client_pin, scopes=["status"])

    def grant(self, **options):
        settings = dict(provider="local", model="qwen-coder", commits=[self.commit],
                        endpoint="http://127.0.0.1:11434/v1")
        settings.update(options)
        return peers.grant_agents(self.worker, "controller", **settings)

    def send(self, **options):
        settings = dict(commit=self.commit, prompt="Fix the README", title="Readme")
        settings.update(options)
        return agent_dispatch.dispatch(self.controller, ["builder"], **settings)

    def pool_capacity(self, call=None):
        expected = {"builder": peers.destination(self.controller, "builder")}
        return agent_dispatch.pool_capacity(self.controller, ["builder"], expected=expected, call=call)[0]


class Dispatch(DispatchFixture):
    def test_pool_capacity_is_read_only_and_checks_current_head(self):
        self.grant(endpoint="http://localhost:11434/v1/")
        calls = []

        def call(mission, name, request, **pins):
            calls.append(request["op"])
            self.assertEqual(pins["expected_fingerprint"], self.worker_pin)
            return peers.call(mission, name, request, **pins)

        row = self.pool_capacity(call)
        self.assertTrue(row["compatible"])
        self.assertTrue(row["accepting"])
        self.assertEqual(row["pool_version"], agent_dispatch.POOL_VERSION)
        self.assertEqual(row["head"], self.commit)
        self.assertEqual(row["commits"], [self.commit])
        self.assertEqual(row["model_destination"], "http://127.0.0.1:11434/v1")
        self.assertEqual((row["max_turns"], row["lease"]), (16, 3600))
        self.pool_slots.return_value = dict(available=0, reason="Busy")
        row = self.pool_capacity(call)
        self.assertTrue(row["compatible"])
        self.assertFalse(row["accepting"])
        self.assertEqual(row["reason"], "Busy")
        git(self.worker_repo, "commit", "-qm", "Advance", "--allow-empty")
        row = self.pool_capacity(call)
        self.assertFalse(row["compatible"])
        self.assertEqual(row["head"], git(self.worker_repo, "rev-parse", "HEAD"))
        self.assertEqual(row["reason"], "Worker HEAD differs from controller HEAD")
        self.assertEqual(calls, ["agent_capacity"] * 3)
        self.assertEqual(self.sessions.launched, [])
        self.assertEqual(agent_dispatch.records(self.controller), [])

    def test_pool_capacity_rejects_paused_and_unsafe_destination(self):
        self.grant(endpoint="http://127.0.0.1:11434/private-key/v1")
        row = self.pool_capacity()
        self.assertFalse(row["compatible"])
        self.assertFalse(row["accepting"])
        self.assertIsNone(row["model_destination"])
        self.assertNotIn("private-key", str(row))
        self.assertGreater(agent_dispatch.capacity(self.controller, ["builder"])[0]["available"], 0)
        agent_dispatch.set_accepting(self.worker, False)
        row = self.pool_capacity()
        self.assertFalse(row["compatible"])
        self.assertIn("paused", row["reason"])

    def test_pool_capacity_requires_reviewed_registration(self):
        pin, _ = peers.destination(self.controller, "builder")
        for expected in ({}, {"builder": None}, {"builder": (pin, ("127.0.0.1", 1, True))}):
            with self.subTest(expected=expected):
                row = agent_dispatch.pool_capacity(
                    self.controller, ["builder"], expected=expected,
                    call=lambda *_args, **_kwargs: self.fail("unexpected capacity probe"),
                )[0]
                self.assertFalse(row["ok"])
                self.assertFalse(row["compatible"])

    def test_pool_capacity_advertises_fixed_cloud_and_device_destinations(self):
        from kazeni import agent

        for provider, model, destination in (
            ("openai", "gpt-5", "https://api.openai.com/v1/responses"),
            ("anthropic", "claude-sonnet-4-5", "https://api.anthropic.com/v1/messages"),
            ("device", agent.device.MODEL, "device"),
        ):
            with self.subTest(provider=provider):
                self.grant(provider=provider, model=model)
                row = self.pool_capacity()
                self.assertTrue(row["compatible"])
                self.assertEqual(row["model_destination"], destination)

    def test_pool_handshake_is_opt_in(self):
        self.grant()
        request = dict(op="agent_capacity", project=self.commit)
        manual = peers.call(self.controller, "builder", request)
        self.assertTrue(manual["ok"])
        self.assertNotIn("head", manual)
        self.assertNotIn("model_destination", manual)
        for version in (True, 1, None):
            reply = peers.call(self.controller, "builder", dict(request, pool_version=version))
            self.assertFalse(reply["ok"])

    def test_pool_capacity_fails_closed_on_legacy_and_malformed_replies(self):
        self.grant()
        entry = {"agents": dict(provider="local", model="qwen-coder", commits=[self.commit],
                                endpoint="http://127.0.0.1:11434/v1", max_agents=1, max_turns=16,
                                lease=3600, project=agent_dispatch.project_identity(self.worker_repo))}
        reply = agent_dispatch.handle(self.worker, {"op": "agent_capacity",
                                                    "pool_version": agent_dispatch.POOL_VERSION,
                                                    "project": entry["agents"]["project"]},
                                      entry, self.client_pin)
        for change in (
            {"pool_version": None}, {"pool_version": 1}, {"pool_version": True},
            {"operations": ["agent_submit"]}, {"operations": reply["operations"] + ["pool_submit"]},
            {"max_agents": True}, {"available": 2}, {"available": True}, {"accepting": "true"}, {"ok": 1}, {"max_turns": 0}, {"lease": False},
            {"commits": [self.commit, "invalid"]}, {"commits": ["f" * 40]}, {"head": "invalid"},
            {"model_destination": "http://user:secret@127.0.0.1/v1"},
            {"model_destination": "http://127.0.0.1/v1?secret"}, {"model_destination": "http://192.0.2.1/v1"},
            {"gpu": {}}, {"gpu_free": {}}, {"grant_sha256": "invalid"},
        ):
            with self.subTest(change=change):
                row = self.pool_capacity(lambda *_args, **_kwargs: dict(reply, **change))
                self.assertFalse(row["compatible"])
                self.assertFalse(row["accepting"])
                self.assertEqual(row["available"], 0)

    def test_without_grant_desktop_scopes_do_not_allow_agents(self):
        peers.revoke(self.worker, "controller")
        peers.register(self.worker, "controller", self.client_cert, self.client_pin,
                       scopes=["view", "manage", "approve", "control"])
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send()
        self.assertIn("Permission denied", str(caught.exception))
        self.assertEqual(self.sessions.launched, [])
        self.assertEqual(agent_dispatch.records(self.controller), [])

    def test_grant_is_inbound_only_and_validated(self):
        with self.assertRaises(ValueError):
            peers.grant_agents(self.controller, "builder", provider="local", model="m", commits=[self.commit])
        with self.assertRaises(ValueError):
            self.grant(commits=["abc"])
        with self.assertRaises(ValueError):
            self.grant(max_agents=5)
        with self.assertRaises(ValueError):
            self.grant(provider="local", endpoint="https://example.invalid/v1")
        grant = self.grant(provider="anthropic", model="claude-opus-5-5", endpoint=None)
        self.assertNotIn("key", grant)
        row = next(r for r in workers.registrations(self.worker) if r["name"] == "controller")
        self.assertEqual(row["agents"]["model"], "claude-opus-5-5")
        self.assertTrue(any(line.startswith("agents:") for line in workers.permissions(row)))
        peers.revoke_agents(self.worker, "controller")
        with self.assertRaises(LookupError):
            peers.revoke_agents(self.worker, "controller")

    def test_dispatch_runs_with_worker_model_and_retrieves_verified_patch(self):
        self.grant()
        record = self.send()
        self.assertEqual(record["state"], "running")
        self.assertEqual((record["worker"], record["model"], record["provider"]), ("builder", "qwen-coder", "local"))
        self.assertEqual(self.host.call_args.kwargs, {"device_model": False})
        launched, = self.sessions.launched
        self.assertEqual(launched["model"], "qwen-coder")
        self.assertEqual(launched["endpoint"], "http://127.0.0.1:11434/v1")
        self.assertEqual(launched["key"], "")
        self.assertEqual(launched["expected_commit"], self.commit)
        self.assertEqual((launched["limit"], launched["lease"], launched["title"]), (16, 3600, "Readme"))
        with self.assertRaises(ValueError):
            agent_dispatch.patch(self.controller, record["id"])
        self.sessions.finish(launched["id"])
        done = agent_dispatch.status(self.controller, record["id"])
        self.assertEqual(done["state"], "finished")
        self.assertEqual(done["patch"], dict(size=len(PATCH), sha256=hashlib.sha256(PATCH).hexdigest()))
        self.assertEqual(agent_dispatch.patch(self.controller, record["id"]), PATCH)
        inbound, = agent_dispatch.inbound(self.worker)
        self.assertEqual((inbound["origin"], inbound["state"]), (self.client_pin, "finished"))
        audit = (self.worker._owner.tasks / "access.jsonl").read_text()
        self.assertIn('"agent_submit"', audit)
        self.assertIn('"agent_patch"', audit)

    def test_vm_can_close_before_final_agent_write(self):
        self.grant()
        record = self.send()
        self.sessions.finish(record["task"], agent="working")
        self.assertEqual(agent_dispatch.status(self.controller, record["id"])["state"], "running")
        self.sessions.finish(record["task"])
        self.assertEqual(agent_dispatch.status(self.controller, record["id"])["state"], "finished")

    def test_multibyte_assignment_fits_the_agent_frame(self):
        self.grant()
        prompt = "検証" * 2500
        agent_dispatch.dispatch(self.controller, ["builder"], commit=self.commit, prompt=prompt)
        self.assertEqual(self.sessions.launched[0]["prompt"], prompt)

    def test_clean_shutdown_without_finished_agent_is_failed(self):
        self.grant()
        record = self.send()
        self.sessions.finish(self.sessions.launched[0]["id"], agent="failed")
        self.assertEqual(agent_dispatch.status(self.controller, record["id"])["state"], "failed")
        with self.assertRaises(ValueError):
            agent_dispatch.patch(self.controller, record["id"])
        reply = peers.call(self.controller, "builder", {"op": "agent_patch", "dispatch": record["id"]})
        self.assertEqual(reply["error"], "No finished patch for this dispatch")

    def test_failure_after_session_created_is_uncertain(self):
        self.grant()
        tasks = self.worker._owner.tasks
        self.sessions.side_effect = lambda: (tasks / ("c" * 24)).mkdir()
        self.sessions.fail = ValueError("late failure")
        with self.assertRaises(agent_dispatch.Ambiguous) as caught:
            self.send()
        claim, = agent_dispatch.inbound(self.worker)
        self.assertEqual(claim["state"], "failed")
        self.assertEqual(agent_dispatch.status(self.controller, caught.exception.record["id"])["state"], "failed")

    def test_cloud_key_comes_from_worker_vault_only(self):
        self.grant(provider="anthropic", model="claude-opus-5-5", endpoint=None)
        with patch("kazeni.vault.lookup", return_value="") as lookup:
            with self.assertRaises(agent_dispatch.NoWorker) as caught:
                self.send()
        lookup.assert_called_once_with("anthropic", self.worker.state_dir)
        self.assertIn("no stored credential", str(caught.exception))
        with patch("kazeni.vault.lookup", return_value="worker-secret"):
            record = self.send()
        self.assertEqual(self.sessions.launched[0]["key"], "worker-secret")
        self.assertNotIn("worker-secret", json.dumps(record))

    def test_controller_cannot_choose_model_or_forward_credentials(self):
        self.grant()
        project = agent_dispatch.project_identity(self.controller_repo)
        for extra in ({"model": "other"}, {"key": "sk-forwarded"}, {"provider": "openai"}):
            request = dict(op="agent_submit", dispatch="0" * 32, project=project, commit=self.commit,
                           prompt="x", title="", **extra)
            reply = peers.call(self.controller, "builder", request)
            self.assertEqual(reply, dict(ok=False, refused=True, error="Invalid request"))
        self.assertEqual(self.sessions.launched, [])

    def test_refusals_start_nothing(self):
        other = git(self.controller_repo, "commit", "-q", "--allow-empty", "-m", "Next") or \
            git(self.controller_repo, "rev-parse", "HEAD")
        self.grant(commits=[self.commit, other])
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send(commit=other)
        self.assertIn("not present on the worker", str(caught.exception))
        git(self.worker_repo, "fetch", "-q", "origin")
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send(commit=other)
        self.assertIn("not at the requested commit", str(caught.exception))
        self.sessions.fail = ValueError("The project revision changed.")
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send()
        self.assertIn("revision changed", str(caught.exception))
        claim, = agent_dispatch.inbound(self.worker)
        self.assertEqual(claim["state"], "not-started")
        self.assertEqual(self.sessions.launched, [])
        self.assertEqual(agent_dispatch.records(self.controller), [])

    def test_unreviewed_commit_and_other_project_are_refused(self):
        self.grant()
        git(self.controller_repo, "commit", "-q", "--allow-empty", "-m", "Unreviewed")
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send(commit=git(self.controller_repo, "rev-parse", "HEAD"))
        self.assertIn("reviewed list", str(caught.exception))
        reply = peers.call(self.controller, "builder", {"op": "agent_capacity", "project": "b" * 40})
        self.assertEqual(reply["error"], "Different project")

    def test_pause_and_limits(self):
        self.grant(max_agents=1)
        agent_dispatch.set_accepting(self.worker, False)
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send()
        self.assertIn("paused", str(caught.exception))
        agent_dispatch.set_accepting(self.worker, True)
        first = self.send()
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send()
        self.assertIn("concurrency limit", str(caught.exception))
        cancelled = agent_dispatch.cancel(self.controller, first["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.sessions.cancelled, [self.sessions.launched[0]["id"]])
        self.send()
        self.assertEqual(len(self.sessions.launched), 2)

    def test_other_controller_cannot_see_or_retrieve(self):
        self.grant()
        record = self.send()
        self.sessions.finish(self.sessions.launched[0]["id"])
        intruder = Mission(self.controller_repo, image=self.root / "image", state_dir=self.root / "other-state")
        cert, pin = peers.identity(intruder)
        peers.register(self.worker, "other", cert, pin)
        peers.grant_agents(self.worker, "other", provider="local", model="m", commits=[self.commit])
        worker_cert = self.worker._owner.tasks / "peers" / "identity" / "certificate.pem"
        peers.register(intruder, "builder", worker_cert, self.worker_pin, address="127.0.0.1",
                       port=self.listener.server_address[1], loopback=True)
        for op in ("agent_status", "agent_patch", "agent_cancel"):
            reply = peers.call(intruder, "builder", {"op": op, "dispatch": record["id"]})
            self.assertNotIn("data", reply)
            self.assertIn(reply.get("state", "absent") if reply.get("ok") else reply["error"],
                          ("absent", "Unknown dispatch"))
        self.assertEqual(self.sessions.cancelled, [])

    def test_uncertain_submission_is_not_retried_and_reconciles(self):
        self.grant()

        def lossy(mission, name, request, **kwargs):
            if request["op"] == "agent_submit":
                raise OSError("connection lost")
            return peers.call(mission, name, request, **kwargs)

        with self.assertRaises(agent_dispatch.Ambiguous) as caught:
            agent_dispatch.dispatch(self.controller, ["builder", "builder"], commit=self.commit,
                                    prompt="Fix", call=lossy)
        record = caught.exception.record
        self.assertEqual(agent_dispatch.load(self.controller, record["id"])["state"], "unknown")
        reconciled = agent_dispatch.status(self.controller, record["id"])
        self.assertEqual(reconciled["state"], "not-started")
        # A delayed copy of the lost request can no longer start anything.
        late = dict(op="agent_submit", dispatch=record["id"], commit=self.commit, prompt="Fix", title="",
                    project=agent_dispatch.project_identity(self.controller_repo))
        self.assertTrue(peers.call(self.controller, "builder", late)["refused"])
        self.assertEqual(self.sessions.launched, [])

    def test_repeated_submission_returns_existing_claim(self):
        self.grant(max_agents=1)
        project = agent_dispatch.project_identity(self.controller_repo)
        request = dict(op="agent_submit", dispatch="1" * 32, project=project, commit=self.commit,
                       prompt="Fix", title="")
        first = peers.call(self.controller, "builder", request)
        again = peers.call(self.controller, "builder", request)
        self.assertTrue(first["accepted"] and again["accepted"])
        self.assertEqual(first["task"], again["task"])
        self.assertEqual(len(self.sessions.launched), 1)

    def test_changed_registration_is_skipped(self):
        self.grant()
        reviewed = {"builder": (self.worker_pin, ("127.0.0.1", 1, True))}
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.send(expected=reviewed)
        self.assertIn("changed since review", str(caught.exception))
        record = self.send(expected={"builder": peers.destination(self.controller, "builder")})
        self.assertEqual(record["state"], "running")


class Routing(unittest.TestCase):
    """Capacity-aware choice among selected workers, with a scripted transport."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", "Start")
        self.commit = git(repo, "rev-parse", "HEAD")
        (root / "image").write_bytes(b"image")
        self.mission = Mission(repo, image=root / "image", state_dir=root / "state")
        self.enterContext(patch.object(peers, "destination",
                                       side_effect=lambda _m, name: (name * 2, ("100.64.0.1", 9457, False))))
        self.calls = []

    def transport(self, available, refuse=(), lose=()):
        def call(_mission, name, request, **_kwargs):
            self.calls.append((name, request["op"]))
            if request["op"] == "agent_capacity":
                return dict(ok=True, accepting=available[name] > 0, available=available[name], reason="",
                            provider="local", model="m", commits=[self.commit])
            if name in lose:
                raise OSError("lost")
            if name in refuse:
                return dict(ok=False, refused=True, error="Worker owner paused agent dispatch")
            return dict(ok=True, accepted=True, state="running", task=TASK,
                        dispatch=request["dispatch"], commit=request["commit"])
        return call

    def test_prefers_most_free_capacity_and_falls_through_refusals(self):
        call = self.transport({"a": 1, "b": 3, "c": 0}, refuse={"b"})
        record = agent_dispatch.dispatch(self.mission, ["a", "b", "c"], commit=self.commit, prompt="x", call=call)
        self.assertEqual(record["worker"], "a")
        submits = [name for name, op in self.calls if op == "agent_submit"]
        self.assertEqual(submits, ["b", "a"])

    def test_uncertainty_stops_routing(self):
        call = self.transport({"a": 1, "b": 3}, lose={"b"})
        with self.assertRaises(agent_dispatch.Ambiguous):
            agent_dispatch.dispatch(self.mission, ["a", "b"], commit=self.commit, prompt="x", call=call)
        self.assertEqual([name for name, op in self.calls if op == "agent_submit"], ["b"])

    def test_malformed_reply_is_ambiguous(self):
        def call(_m, name, request, **_k):
            if request["op"] == "agent_capacity":
                return dict(ok=True, accepting=True, available=1, commits=[self.commit])
            return dict(ok=False, error="Worker request failed")
        with self.assertRaises(agent_dispatch.Ambiguous):
            agent_dispatch.dispatch(self.mission, ["a"], commit=self.commit, prompt="x", call=call)


if __name__ == "__main__":
    unittest.main()
