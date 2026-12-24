"""Studio operations on a registered worker over real loopback peers TLS."""
import argparse
import json
from pathlib import Path
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import peers, studio_api, studio_ops, studio_peer

SESSION = "a" * 24
OTHER = "d" * 24
DISPATCH = "b" * 32
TURN = "c" * 32


class StudioPeerTests(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tasks = [dict(id=SESSION, state="running", created_at=2, agent={"state": "question"}),
                      dict(id=OTHER, state="closed", outcome="success", created_at=1)]
        self.worker = self.mission(work / "worker")
        self.controller = self.mission(work / "controller")
        self.client_cert, self.client_pin = peers.identity(self.controller)
        self.worker_cert, self.worker_pin = peers.identity(self.worker)
        self.listener = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        thread = Thread(target=self.listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.listener.shutdown)
        self.register_worker()
        # Desktop scopes never imply Studio access.
        peers.register(self.worker, "controller", self.client_cert, self.client_pin, scopes=list(peers.SCOPES))
        self.calls = []

        def fake(name):
            def handler(mission, **arguments):
                self.assertIs(mission, self.worker)
                self.calls.append((name, arguments))
                return dict(op=name, arguments=arguments)
            return handler

        handlers = {name: fake(name) for name in studio_ops.SPECS if name not in ("sessions", "events")}
        self.enterContext(patch.dict(studio_ops._HANDLERS, handlers))
        dispatches = [dict(id=DISPATCH, state="running", created_at=3, chat=True)]
        self.enterContext(patch.object(studio_ops.agent_dispatch, "records", return_value=dispatches))

    def mission(self, path):
        path.mkdir(mode=0o700)
        return SimpleNamespace(_owner=SimpleNamespace(tasks=path, task_id=None, coding=False),
                               tasks=lambda: [dict(task) for task in self.tasks])

    def register_worker(self):
        peers.register(self.controller, "worker", self.worker_cert, self.worker_pin,
                       address="127.0.0.1", port=self.listener.server_address[1], loopback=True)

    def service(self, remote, **flags):
        return studio_api.Service(self.controller, ops=remote, **flags)

    def raw(self, request):
        return peers.call(self.controller, "worker", request)

    def test_grants_are_validated(self):
        for operations, session in ((["launch"], None), (["workspace_pull"], None), (["plan_launch"], None),
                                    (["save_memory"], None), (["apply_patch"], None), ([], None),
                                    (["sessions"], SESSION), (["cancel"], SESSION), (["team"], SESSION),
                                    (["broadcast"], SESSION), (["events"], SESSION),
                                    (["conversation"], DISPATCH), (["conversation"], "A" * 24)):
            with self.assertRaises(ValueError, msg=(operations, session)):
                peers.grant_studio(self.worker, "controller", operations, session=session)
        with self.assertRaises(ValueError):
            peers.grant_studio(self.worker, "controller", "sessions")
        with self.assertRaisesRegex(ValueError, "inbound"):
            peers.grant_studio(self.controller, "worker", ["sessions"])
        with self.assertRaises(LookupError):
            peers.grant_studio(self.worker, "nobody", ["sessions"])
        with self.assertRaises(LookupError):
            peers.revoke_studio(self.worker, "controller")
        grant = peers.grant_studio(self.worker, "controller", ["reply", "conversation", "reply"], session=SESSION)
        self.assertEqual(grant, dict(operations=["conversation", "reply"], session=SESSION))
        self.assertTrue(set(studio_peer.ALLOWLIST) <= set(studio_ops.SPECS))

    def test_no_grant_and_scopes_do_not_imply_access(self):
        with self.assertRaisesRegex(PermissionError, "not granted"):
            studio_peer.RemoteOps(self.controller, "worker")
        self.assertEqual(self.raw({"op": "studio_call", "operation": "capacity", "arguments": {}}),
                         {"ok": False, "error": "Permission denied"})
        self.assertEqual(self.calls, [])

    def test_unscoped_grant_lists_and_calls_only_granted_operations(self):
        peers.grant_studio(self.worker, "controller", ["sessions", "conversation", "reply", "events", "git_status"])
        remote = studio_peer.RemoteOps(self.controller, "worker")
        self.assertIsNone(remote.session)
        self.assertEqual(list(remote.SPECS), ["sessions", "events", "conversation", "reply", "git_status"])
        limited = self.service(remote)
        self.assertEqual([op["name"] for op in limited.operations()], ["sessions"])
        with self.assertRaises(PermissionError):
            limited.call("conversation", {"session": SESSION})
        service = self.service(remote, allow_write=True, allow_private=True)
        listed = service.call("sessions", {})[0]
        self.assertEqual([item["id"] for item in listed["items"]], [SESSION, OTHER])
        self.assertNotIn(DISPATCH, json.dumps(listed))
        result, _ = service.call("conversation", {"session": SESSION})
        self.assertEqual(result, dict(op="conversation", arguments={"session": SESSION}))
        service.call("reply", {"session": SESSION, "turn": TURN, "text": "Résumé ✓" * 400})
        self.assertEqual(self.calls[-1][1]["text"], "Résumé ✓" * 400)
        # Remote dispatch IDs are refused by the narrowed schema and again by the worker.
        with self.assertRaises(ValueError):
            service.call("conversation", {"session": DISPATCH})
        self.assertEqual(self.raw({"op": "studio_call", "operation": "conversation",
                                   "arguments": {"session": DISPATCH}}), {"ok": False, "error": "Invalid request"})
        with self.assertRaises(studio_api.RequestError):
            service.call("cancel", {"session": SESSION})
        for operation in ("cancel", "launch", "workspace_pull", "nope", 3):
            self.assertEqual(self.raw({"op": "studio_call", "operation": operation, "arguments": {}}),
                             {"ok": False, "error": "Permission denied"})
        for request in ({"op": "studio_call", "operation": "sessions"},
                        {"op": "studio_call", "operation": "sessions", "arguments": {}, "x": 1},
                        {"op": "studio_ops", "x": 1},
                        {"op": "studio_call", "operation": "sessions", "arguments": {"limit": 0}},
                        {"op": "studio_call", "operation": "sessions", "arguments": []}):
            self.assertIn(self.raw(request)["error"], ("Invalid request", "Permission denied"))
        self.assertEqual([name for name, _ in self.calls], ["conversation", "reply"])

    def test_hand_edited_grant_cannot_exceed_the_allowlist(self):
        peers.grant_studio(self.worker, "controller", ["sessions"])
        directory = self.worker._owner.tasks / "peers"
        registry = json.loads((directory / "registry.json").read_text())
        registry["controller"]["studio"]["operations"].append("launch")
        (directory / "registry.json").write_text(json.dumps(registry))
        self.assertEqual(self.raw({"op": "studio_ops"}), {"ok": False, "error": "Permission denied"})
        registry["controller"]["studio"] = dict(operations=["sessions", "cancel"], session=SESSION)
        (directory / "registry.json").write_text(json.dumps(registry))
        self.assertEqual(self.raw({"op": "studio_ops"}), {"ok": False, "error": "Permission denied"})

    def test_session_grant_confines_to_one_local_session(self):
        peers.grant_studio(self.worker, "controller", ["conversation", "reply", "preview", "patch"], session=SESSION)
        remote = studio_peer.RemoteOps(self.controller, "worker")
        self.assertEqual(remote.session, SESSION)
        self.assertEqual(set(remote.SPECS), {"conversation", "reply", "preview", "patch"})
        service = self.service(remote, allow_write=True, allow_private=True)
        service.call("preview", {"session": SESSION})
        with self.assertRaises(ValueError):
            service.call("conversation", {"session": OTHER})
        for session in (OTHER, DISPATCH):
            self.assertIn(self.raw({"op": "studio_call", "operation": "conversation",
                                    "arguments": {"session": session}})["error"],
                          ("Permission denied", "Invalid request"))
        self.assertEqual(self.raw({"op": "studio_call", "operation": "sessions", "arguments": {}}),
                         {"ok": False, "error": "Permission denied"})
        self.assertEqual(self.calls, [("preview", {"session": SESSION})])

    def test_grants_are_rechecked_for_every_call(self):
        peers.grant_studio(self.worker, "controller", ["conversation", "capacity"])
        remote = studio_peer.RemoteOps(self.controller, "worker")
        service = self.service(remote, allow_private=True)
        service.call("capacity", {})
        peers.grant_studio(self.worker, "controller", ["capacity"])
        with self.assertRaises(PermissionError):
            service.call("conversation", {"session": SESSION})
        peers.revoke_studio(self.worker, "controller")
        with self.assertRaises(PermissionError):
            service.call("capacity", {})
        peers.grant_studio(self.worker, "controller", ["capacity"])
        service.call("capacity", {})
        peers.revoke(self.worker, "controller")
        with self.assertRaises(OSError):
            service.call("capacity", {})
        self.assertEqual([name for name, _ in self.calls], ["capacity", "capacity"])

    def test_revocation_during_a_call_withholds_the_result(self):
        peers.grant_studio(self.worker, "controller", ["capacity"])
        remote = studio_peer.RemoteOps(self.controller, "worker")

        def revoke(mission):
            peers.revoke_studio(self.worker, "controller")
            return {"secret": True}

        with patch.dict(studio_ops._HANDLERS, {"capacity": revoke}):
            with self.assertRaises(OSError) as caught:
                remote.call(self.controller, "capacity", {})
        self.assertNotIn("secret", str(caught.exception))

    def test_adapter_pins_the_exact_worker_registration(self):
        peers.grant_studio(self.worker, "controller", ["capacity"])
        remote = studio_peer.RemoteOps(self.controller, "worker")
        peers.revoke(self.controller, "worker")
        self.register_worker()
        with self.assertRaisesRegex(PermissionError, "registration changed"):
            remote.call(self.controller, "capacity", {})
        self.assertEqual(self.calls, [])

    def test_worker_errors_are_generic(self):
        peers.grant_studio(self.worker, "controller", ["capacity", "team", "git_status"])
        remote = studio_peer.RemoteOps(self.controller, "worker")

        def broken(mission, **arguments):
            raise OSError("/secret/path")

        def missing(mission, **arguments):
            raise LookupError("secret team detail")

        def invalid(mission, **arguments):
            raise ValueError("secret value detail")

        with patch.dict(studio_ops._HANDLERS, {"capacity": broken, "team": missing, "git_status": invalid}):
            for name, arguments, kind in (("capacity", {}, OSError), ("team", {"session": SESSION}, LookupError),
                                          ("git_status", {}, ValueError)):
                with self.assertRaises(kind) as caught:
                    remote.call(self.controller, name, arguments, allow_private=True)
                self.assertNotIn("secret", str(caught.exception))

    def test_events_use_the_canonical_operation_without_dispatch_ids(self):
        root = self.worker._owner.tasks
        for name, data in ((f"{SESSION}/status.json", dict(state="running", title="private")),
                           (f"agent-dispatch-out/{DISPATCH}.json", dict(state="queued"))):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(json.dumps(data))
        peers.grant_studio(self.worker, "controller", ["events"])
        remote = studio_peer.RemoteOps(self.controller, "worker")
        self.assertEqual(remote.SPECS["events"]["optional"], studio_ops.SPECS["events"]["optional"])
        service = self.service(remote, allow_private=True)
        first, _ = service.call("events", {})
        self.assertEqual([(item["kind"], item["id"]) for item in first["items"]], [("session", SESSION)])
        self.assertNotIn(DISPATCH, json.dumps(first))
        self.assertNotIn("private", json.dumps(first))
        idle, _ = service.call("events", {"cursor": first["cursor"]})
        self.assertEqual(idle["items"], [])
        self.assertFalse(idle["reset"])

    def test_large_preview_results_fit_the_frame(self):
        peers.grant_studio(self.worker, "controller", ["preview"])
        remote = studio_peer.RemoteOps(self.controller, "worker")
        data = "iVBORw0KGgo" + "A" * (4 * 1024 * 1024)

        def preview(mission, session):
            return dict(pending=False, mime_type="image/png", data=data)

        with patch.dict(studio_ops._HANDLERS, {"preview": preview}):
            result = remote.call(self.controller, "preview", {"session": SESSION}, allow_private=True)
        self.assertEqual(result["data"], data)

    def test_cli_arguments(self):
        parser = argparse.ArgumentParser()
        peers.configure(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["peers", "grant-studio", "controller", "--operation", "conversation",
                                  "--operation", "reply", "--session", SESSION])
        self.assertEqual((args.peer_action, args.operation, args.session),
                         ("grant-studio", ["conversation", "reply"], SESSION))
        args = parser.parse_args(["peers", "revoke-studio", "controller"])
        self.assertEqual((args.peer_action, args.name), ("revoke-studio", "controller"))


if __name__ == "__main__":
    unittest.main()
