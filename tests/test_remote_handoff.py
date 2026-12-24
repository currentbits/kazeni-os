"""Owner-reviewed patch handoffs between remote workers over pinned peer TLS."""
import base64
import hashlib
import json
import shutil
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, peers, remote_handoff
from kazeni.controller import git_env
from kazeni.mission import Mission

PATCH = b"diff --git a/README b/README\n--- a/README\n+++ b/README\n@@ -1 +1,2 @@\n project\n+first\n"
FINAL = PATCH + b"diff --git a/NOTES b/NOTES\n--- /dev/null\n+++ b/NOTES\n@@ -0,0 +1 @@\n+second\n"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                                    *args], env=git_env(), stderr=subprocess.DEVNULL).decode().strip()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Sessions:
    """A worker's VM sessions without KVM or model calls."""

    def __init__(self, export):
        self.export, self.launched, self.handoffs, self.states, self.agent = export, [], [], {}, {}
        self.fail = None

    def _new(self, record):
        if self.fail:
            raise self.fail
        task_id = f"{len(self.launched) + len(self.handoffs):024x}"
        record["id"] = task_id
        self.states[task_id] = dict(state="running")
        return {"id": task_id}

    def launch_agent(self, title, lease, **kwargs):
        record = dict(kwargs, title=title, lease=lease)
        task = self._new(record)
        self.launched.append(record)
        return task

    def handoff(self, grant, claim, prompt, title, data, key=""):
        record = dict(commit=claim["commit"], prompt=prompt, title=title, patch=data, model=grant["model"],
                      chat=claim.get("chat"), dispatch=claim["dispatch"])
        task = self._new(record)
        self.handoffs.append(record)
        return task

    def status(self, task_id):
        if task_id not in self.states:
            raise LookupError(task_id)
        return self.states[task_id]

    def cancel(self, task_id):
        self.states[task_id] = dict(state="closed", outcome="cancelled")

    def patch(self, task_id):
        if self.states[task_id] != dict(state="closed", outcome="success"):
            raise ValueError("No completed patch for this task")
        return self.export

    def finish(self, task_id):
        self.states[task_id] = dict(state="closed", outcome="success")
        self.agent[task_id] = "finished"


class Handoff(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.root / "image"
        self.image.write_bytes(b"image")
        repo = self.root / "controller"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        (repo / "README").write_text("project\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "Start")
        self.commit = git(repo, "rev-parse", "HEAD")
        self.repo = repo
        self.controller = Mission(repo, image=self.image, state_dir=self.root / "controller-state")
        self.client_cert, self.client_pin = peers.identity(self.controller)
        self.sessions, self.missions = {}, {}
        self.source = self.worker("source", PATCH)
        self.recipient = self.worker("recipient", FINAL)
        self.enterContext(patch.object(agent_dispatch, "host_available", return_value=(2, "")))
        self.enterContext(patch.object(agent_dispatch, "agent_state",
                                       lambda m, task: self.sessions[m.repo].agent.get(task)))
        self.enterContext(patch.object(remote_handoff, "launch",
                                       lambda m, *a, **k: self.sessions[m.repo].handoff(*a, **k)))

    def worker(self, name, export):
        repo = self.root / name
        subprocess.check_call(["git", "clone", "-q", self.repo, repo], env=git_env(), stderr=subprocess.DEVNULL)
        mission = Mission(repo, image=self.image, state_dir=self.root / f"{name}-state")
        sessions = Sessions(export)
        mission.launch_agent = sessions.launch_agent
        mission.patch = sessions.patch
        mission.cancel = sessions.cancel
        mission._owner.status = sessions.status
        self.sessions[mission.repo] = sessions
        cert, pin = peers.identity(mission)
        listener = self.enterContext(peers.server(mission, port=0, loopback=True))
        thread = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(listener.shutdown)
        peers.register(self.controller, name, cert, pin, address="127.0.0.1", port=listener.server_address[1],
                       loopback=True)
        peers.register(mission, "controller", self.client_cert, self.client_pin, scopes=["status"])
        mission.pin = pin
        return mission

    def grant(self, mission, handoff=True, **options):
        settings = dict(provider="local", model="qwen-coder", commits=[self.commit],
                        endpoint="http://127.0.0.1:11434/v1")
        settings.update(options)
        return peers.grant_agents(mission, "controller", handoff=handoff, **settings)

    def finished_source(self):
        self.grant(self.source, handoff=False)
        record = agent_dispatch.dispatch(self.controller, ["source"], commit=self.commit, prompt="Add a line")
        self.sessions[self.source.repo].finish(record["task"])
        return record

    def fetched(self):
        return remote_handoff.fetch(self.controller, self.finished_source()["id"])

    def submit(self, handoff, workers=("source", "recipient"), **options):
        settings = dict(prompt="Add notes", title="Notes", reviewed_sha256=sha(PATCH))
        settings.update(options)
        return remote_handoff.submit(self.controller, handoff["id"], list(workers), **settings)

    def staged_files(self, mission):
        return sorted(p.name for p in agent_dispatch._claims(mission).iterdir()
                      if p.suffix in (".stage", ".meta"))

    def test_review_then_hand_off_to_another_worker_with_base_and_patch(self):
        self.grant(self.recipient)
        handoff = self.fetched()
        self.assertEqual((handoff["state"], handoff["commit"], handoff["source_worker"]),
                         ("review", self.commit, "source"))
        self.assertEqual(handoff["patch"], dict(size=len(PATCH), sha256=sha(PATCH)))
        self.assertEqual(handoff["files"], [dict(path="README", added=1, removed=0)])
        view = remote_handoff.review(self.controller, handoff["id"])
        self.assertEqual(view["patch"], PATCH)
        stored = remote_handoff._path(self.controller, handoff["id"], ".patch")
        self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
        # Fetching the same source again reuses the open review.
        self.assertEqual(remote_handoff.fetch(self.controller, handoff["source"])["id"], handoff["id"])

        rows = {r["worker"]: r for r in remote_handoff.capacity(self.controller, handoff["id"],
                                                                ["source", "recipient"])}
        self.assertFalse(rows["source"]["eligible"])
        self.assertTrue(rows["recipient"]["eligible"] and rows["recipient"]["handoff"])

        record = self.submit(handoff)
        self.assertEqual((record["state"], record["worker"], record["dispatch_state"]),
                         ("dispatched", "recipient", "running"))
        self.assertEqual(record["prompt"], "Add notes")
        launched, = self.sessions[self.recipient.repo].handoffs
        self.assertEqual((launched["commit"], launched["patch"], launched["prompt"], launched["title"]),
                         (self.commit, PATCH, "Add notes", "Notes"))
        dispatch = agent_dispatch.load(self.controller, record["dispatch"])
        self.assertEqual((dispatch["handoff"], dispatch["patch_sha256"], dispatch["commit"]),
                         (handoff["id"], sha(PATCH), self.commit))
        self.assertEqual(self.staged_files(self.recipient), [])
        self.assertEqual(self.sessions[self.source.repo].handoffs, [])
        with self.assertRaises(ValueError):
            self.submit(handoff)

        self.sessions[self.recipient.repo].finish(launched["id"])
        self.assertEqual(remote_handoff.status(self.controller, handoff["id"])["state"], "finished")
        self.assertEqual(remote_handoff.patch(self.controller, handoff["id"]), FINAL)
        claim, = agent_dispatch.inbound(self.recipient)
        self.assertEqual(claim["handoff_patch_sha256"], sha(PATCH))

    def test_recipient_must_opt_in(self):
        self.grant(self.recipient, handoff=False)
        handoff = self.fetched()
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.submit(handoff)
        self.assertIn("does not accept patch handoffs", str(caught.exception))
        self.assertIn("source worker", str(caught.exception))
        self.assertEqual(remote_handoff.load(self.controller, handoff["id"])["state"], "review")
        self.assertEqual(self.sessions[self.recipient.repo].handoffs, [])
        # Even when asked directly, a worker without the opt-in refuses staged bytes.
        project = agent_dispatch.project_identity(self.repo)
        reply = peers.call(self.controller, "recipient", dict(
            op="agent_handoff_stage", dispatch="2" * 32, project=project, commit=self.commit, offset=0,
            size=len(PATCH), sha256=sha(PATCH), data=base64.b64encode(PATCH).decode()))
        self.assertEqual(reply["error"], "Patch handoff is not granted by the worker")
        self.assertEqual(self.staged_files(self.recipient), [])

    def test_changed_patch_or_source_is_refused_before_sending(self):
        self.grant(self.recipient)
        handoff = self.fetched()
        with self.assertRaises(ValueError):
            self.submit(handoff, reviewed_sha256="0" * 64)
        stored = remote_handoff._path(self.controller, handoff["id"], ".patch")
        stored.write_bytes(PATCH + b"+tampered\n")
        with self.assertRaises(ValueError):
            self.submit(handoff)
        stored.write_bytes(PATCH)
        with self.assertRaises(ValueError):
            self.submit(handoff, prompt="x" * (remote_handoff.PROMPT_BYTES + 1))
        self.assertEqual(self.sessions[self.recipient.repo].handoffs, [])
        self.assertEqual(remote_handoff.load(self.controller, handoff["id"])["state"], "review")

    def test_stage_checks_commit_and_budgets_before_writing(self):
        self.grant(self.recipient, max_agents=1)
        project = agent_dispatch.project_identity(self.repo)

        def stage(dispatch, data=PATCH, commit=None, offset=0, size=None, digest=None):
            chunk = data[offset:offset + remote_handoff.CHUNK]
            return peers.call(self.controller, "recipient", dict(
                op="agent_handoff_stage", dispatch=dispatch, project=project, commit=commit or self.commit,
                offset=offset, size=size or len(data), sha256=digest or sha(data),
                data=base64.b64encode(chunk).decode()))

        git(self.repo, "commit", "-q", "--allow-empty", "-m", "Unreviewed")
        self.assertEqual(stage("3" * 32, commit=git(self.repo, "rev-parse", "HEAD"))["error"],
                         "Commit is not in the worker's reviewed list")
        self.assertEqual(self.staged_files(self.recipient), [])
        self.assertTrue(stage("3" * 32)["complete"])
        self.assertEqual(stage("4" * 32)["error"], "Too many pending patch handoffs from this controller")
        self.assertEqual(stage("3" * 32, digest="1" * 64)["error"], "Dispatch ID already used")
        listed, = remote_handoff.inbound_staged(self.recipient)
        self.assertEqual((listed["origin"], listed["received"]), (self.controller_pin(), len(PATCH)))
        with patch.object(remote_handoff, "STAGE_TTL", -61):
            remote_handoff._prune(self.recipient)
        self.assertEqual(self.staged_files(self.recipient), [])
        with patch.object(remote_handoff, "STAGE_BUDGET", len(PATCH) - 1):
            self.assertEqual(stage("5" * 32)["error"], "Worker staging space is full; retry later")
        with patch("shutil.disk_usage", return_value=shutil._ntuple_diskusage(10, 9, 1)):
            self.assertEqual(stage("5" * 32)["error"], "Worker disk space is low")
        self.assertEqual(self.staged_files(self.recipient), [])

    def controller_pin(self):
        return self.client_pin

    def test_large_patch_is_staged_in_order_and_verified(self):
        self.grant(self.recipient)
        big = PATCH + b"".join(b"+line %d\n" % i for i in range(6000))
        self.assertGreater(len(big), 2 * remote_handoff.CHUNK)
        project = agent_dispatch.project_identity(self.repo)

        def stage(offset, data=big, digest=None):
            chunk = data[offset:offset + remote_handoff.CHUNK]
            return peers.call(self.controller, "recipient", dict(
                op="agent_handoff_stage", dispatch="6" * 32, project=project, commit=self.commit,
                offset=offset, size=len(data), sha256=digest or sha(data),
                data=base64.b64encode(chunk).decode()))

        self.assertEqual(stage(remote_handoff.CHUNK)["error"], "Patch upload expired; start again")
        self.assertEqual(stage(0)["received"], remote_handoff.CHUNK)
        self.assertEqual(stage(0)["received"], remote_handoff.CHUNK)  # exact replay is harmless
        self.assertEqual(stage(2 * remote_handoff.CHUNK)["error"], "Patch chunk out of order")
        wrong = bytearray(big)
        wrong[remote_handoff.CHUNK + 5] ^= 1
        offsets = range(remote_handoff.CHUNK, len(big), remote_handoff.CHUNK)
        replies = [stage(o, data=bytes(wrong), digest=sha(big)) for o in offsets]
        self.assertEqual(replies[-1]["error"], "Patch digest mismatch")
        self.assertEqual(self.staged_files(self.recipient), [])

        self.sessions[self.source.repo].export = big
        source = self.finished_source()
        handoff = remote_handoff.fetch(self.controller, source["id"])
        self.submit(handoff, reviewed_sha256=sha(big))
        self.assertEqual(self.sessions[self.recipient.repo].handoffs[0]["patch"], big)

    def test_uncertain_submission_is_never_resubmitted_and_reconciles(self):
        self.grant(self.recipient)
        handoff = self.fetched()

        def lossy(mission, name, request, **kwargs):
            if request["op"] == "agent_submit":
                raise OSError("connection lost")
            return peers.call(mission, name, request, **kwargs)

        with self.assertRaises(agent_dispatch.Ambiguous):
            self.submit(handoff, workers=["recipient", "recipient"], call=lossy)
        record = remote_handoff.load(self.controller, handoff["id"])
        self.assertEqual((record["state"], record["worker"]), ("unknown", "recipient"))
        with self.assertRaises(ValueError):
            self.submit(handoff)
        with self.assertRaises(ValueError):
            remote_handoff.discard(self.controller, handoff["id"])
        lost = record["dispatch"]
        record = remote_handoff.status(self.controller, handoff["id"])
        self.assertEqual((record["state"], record["dispatch"]), ("review", None))
        self.assertEqual(record["previous"][-1], dict(dispatch=lost, worker="recipient", state="not-started"))
        # The abandon tombstone also removed the staged bytes, and a late submit cannot start.
        self.assertEqual(self.staged_files(self.recipient), [])
        late = dict(op="agent_submit", dispatch=lost, project=agent_dispatch.project_identity(self.repo),
                    commit=self.commit, prompt="Add notes", title="Notes", patch_sha256=sha(PATCH),
                    patch_size=len(PATCH))
        self.assertTrue(peers.call(self.controller, "recipient", late)["refused"])
        self.assertEqual(self.sessions[self.recipient.repo].handoffs, [])
        # The owner may then submit again explicitly.
        self.assertEqual(self.submit(handoff)["state"], "dispatched")

    def test_reply_lost_after_acceptance_reconciles_to_running(self):
        self.grant(self.recipient)
        handoff = self.fetched()

        def lost_reply(mission, name, request, **kwargs):
            reply = peers.call(mission, name, request, **kwargs)
            if request["op"] == "agent_submit":
                raise OSError("reply lost")
            return reply

        with self.assertRaises(agent_dispatch.Ambiguous):
            self.submit(handoff, call=lost_reply)
        record = remote_handoff.status(self.controller, handoff["id"])
        self.assertEqual((record["state"], record["dispatch_state"]), ("dispatched", "running"))
        self.assertEqual(len(self.sessions[self.recipient.repo].handoffs), 1)
        cancelled = remote_handoff.cancel(self.controller, handoff["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        remote_handoff.discard(self.controller, handoff["id"])
        with self.assertRaises(LookupError):
            remote_handoff.load(self.controller, handoff["id"])

    def test_repeated_submit_is_idempotent_and_digest_bound(self):
        self.grant(self.recipient, max_agents=2)
        project = agent_dispatch.project_identity(self.repo)
        dispatch = "7" * 32
        stage = dict(op="agent_handoff_stage", dispatch=dispatch, project=project, commit=self.commit, offset=0,
                     size=len(PATCH), sha256=sha(PATCH), data=base64.b64encode(PATCH).decode())
        self.assertTrue(peers.call(self.controller, "recipient", stage)["complete"])
        request = dict(op="agent_submit", dispatch=dispatch, project=project, commit=self.commit, prompt="Go",
                       title="", patch_sha256=sha(PATCH), patch_size=len(PATCH))
        first = peers.call(self.controller, "recipient", request)
        again = peers.call(self.controller, "recipient", request)
        self.assertTrue(first["accepted"] and again["accepted"])
        self.assertEqual(first["task"], again["task"])
        other = peers.call(self.controller, "recipient", dict(request, patch_sha256="2" * 64))
        self.assertEqual(other["error"], "Dispatch ID already used")
        self.assertEqual(peers.call(self.controller, "recipient", stage)["error"], "Dispatch ID already used")
        unstaged = peers.call(self.controller, "recipient", dict(request, dispatch="8" * 32))
        self.assertEqual(unstaged["error"], "No complete staged patch matches this handoff")
        self.assertEqual(len(self.sessions[self.recipient.repo].handoffs), 1)

    def test_changed_registration_is_skipped(self):
        self.grant(self.recipient)
        handoff = self.fetched()
        pin, endpoint = peers.destination(self.controller, "recipient")
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.submit(handoff, expected={"recipient": (pin, ("127.0.0.1", 1, True))})
        self.assertIn("changed since review", str(caught.exception))
        self.assertEqual(self.staged_files(self.recipient), [])
        record = self.submit(handoff, expected={"recipient": (pin, endpoint)})
        self.assertEqual(record["state"], "dispatched")

    def test_failed_launch_is_a_definite_refusal(self):
        self.grant(self.recipient)
        handoff = self.fetched()
        self.sessions[self.recipient.repo].fail = ValueError("The base commit is unavailable on the worker")
        with self.assertRaises(agent_dispatch.NoWorker) as caught:
            self.submit(handoff)
        self.assertIn("base commit is unavailable", str(caught.exception))
        record = remote_handoff.load(self.controller, handoff["id"])
        self.assertEqual(record["state"], "review")
        self.assertIn("base commit is unavailable", record["error"])
        self.assertEqual(self.staged_files(self.recipient), [])


    def test_missing_linked_dispatch_stays_unknown(self):
        self.grant(self.recipient)
        handoff = self.fetched()

        def vanish(mission, name, request, **kwargs):
            if request["op"] == "agent_submit":
                for path in agent_dispatch._records(mission).glob("*.json"):
                    if json.loads(path.read_bytes()).get("handoff") == handoff["id"]:
                        path.unlink()
                raise RuntimeError("controller crashed mid-submit")
            return peers.call(mission, name, request, **kwargs)

        with self.assertRaises(RuntimeError):
            self.submit(handoff, workers=["recipient"], call=vanish)
        record = remote_handoff.load(self.controller, handoff["id"])
        self.assertEqual(record["state"], "unknown")
        self.assertRegex(record["dispatch"], "^[0-9a-f]{32}$")
        with self.assertRaises(ValueError):
            self.submit(handoff)

    def test_concurrent_fetch_opens_one_handoff(self):
        source = self.finished_source()
        results = []
        threads = [Thread(target=lambda: results.append(remote_handoff.fetch(self.controller, source["id"])))
                   for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len({r["id"] for r in results}), 1)
        self.assertEqual(len(remote_handoff.records(self.controller)), 1)


class Launch(unittest.TestCase):
    def test_applies_patch_in_fresh_vm_at_base_commit(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", "Start")
        commit = git(repo, "rev-parse", "HEAD")
        (root / "image").write_bytes(b"image")
        mission = Mission(repo, image=root / "image", state_dir=root / "state")
        grant = dict(provider="local", model="m", endpoint="http://127.0.0.1:11434/v1", max_turns=8, lease=900)
        claim = dict(dispatch="9" * 32, commit=commit, patch_sha256=sha(PATCH), chat=False)
        started = {}

        def start(self, base, reservation, **kwargs):
            started.update(kwargs, commit=base)
            task = self.tasks / ("d" * 24)
            task.mkdir()
            (task / "status.json").write_text(json.dumps(dict(id=task.name, state="queued")))
            return {"id": task.name}

        with patch("kazeni.controller.Controller.prepare", return_value=commit), \
                patch("kazeni.controller.Controller._start", start), \
                patch("kazeni.agent.start") as agent_start:
            task = remote_handoff.launch(mission, grant, claim, "Continue", "", PATCH)
        self.assertEqual(task["id"], "d" * 24)
        self.assertEqual((started["commit"], started["restore"]), (commit, PATCH))
        self.assertEqual(started["fleet"]["restored_from"], "remote:" + "9" * 12)
        self.assertEqual(started["fleet"]["remote_handoff"], dict(dispatch="9" * 32, patch_sha256=sha(PATCH)))
        kwargs = agent_start.call_args.kwargs
        self.assertTrue(kwargs["prompt"].startswith("Continue") and kwargs["prompt"].endswith(
            "preserve relevant work."))
        self.assertEqual((kwargs["model"], kwargs["limit"]), ("m", 8))
        with self.assertRaises(ValueError):
            remote_handoff.launch(mission, grant, dict(claim, patch_sha256="0" * 64), "Continue", "", PATCH)

    def test_files_summary(self):
        self.assertEqual(remote_handoff.files(FINAL), [dict(path="README", added=1, removed=0),
                                                       dict(path="NOTES", added=1, removed=0)])


if __name__ == "__main__":
    unittest.main()
