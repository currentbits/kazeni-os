"""Owner-only Connect operations across Studio CLI, HTTP and MCP."""
import json
import subprocess
import sys
from unittest.mock import patch

from kazeni import connect_profiles, peers, studio_api, studio_ops, studio_peer
from kazeni.mission import Mission
from tests import test_studio_ops
from tests.test_studio_patch import PatchRepo


class ConnectAdmin(PatchRepo):
    server = test_studio_ops.Operations.server
    http = test_studio_ops.Operations.http

    def setUp(self):
        super().setUp()
        self.access = dict(allow_private=True, allow_write=True)
        self.api = studio_api.Service(self.mission, allow_admin=True, **self.access)
        self.command = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio",
                        "--state-dir", self.mission.state_dir, "--allow-admin", "--allow-private", "--allow-write"]

    def invoke(self, op, **args):
        return self.api.call(op, args)[0]

    def test_explicit_local_admin_only(self):
        admin_ops = {name for name, spec in studio_ops.SPECS.items() if spec.get("admin")}
        self.assertIn("connect_register", admin_ops)
        self.assertEqual(admin_ops, {op for op in self.api.specs if op.startswith("connect_")})
        self.assertFalse(admin_ops.intersection(studio_peer.ALLOWLIST))
        for flag in (False, 1, "true"):
            ordinary = studio_api.Service(self.mission, allow_admin=flag, **self.access)
            self.assertFalse(admin_ops.intersection(ordinary.specs))
            with self.assertRaises(studio_api.RequestError):
                ordinary.call("connect_identity", {})
            with self.assertRaises(PermissionError):
                studio_ops.call(self.mission, "connect_identity", {}, allow_admin=flag, **self.access)
        with self.assertRaises(ValueError):
            studio_api.Service(self.mission, **self.access, only=["connect_devices"])
        for flags in (dict(worker="missing"), dict(session=self.task)):
            with self.assertRaises(ValueError):
                studio_api.Service(self.mission, **flags, allow_admin=True)
        with self.assertRaises(PermissionError):
            studio_api.Service(self.mission, allow_admin=True).call("connect_devices", {})
        with self.assertRaises(PermissionError):
            studio_api.Service(self.mission, allow_admin=True, allow_private=True).call("connect_identity", {})
        choices = self.invoke("connect_choices")["operations"]
        for target in ("remote", "local"):
            self.assertFalse(admin_ops.intersection(entry["name"] for entry in choices[target]))
        with self.assertRaises(ValueError):
            self.invoke("connect_save_profile", name="Restricted", client="t3", target="local",
                        operations=["connect_register"], **self.access)

    def test_two_identities_permissions_and_revocation(self):
        other = Mission(self.repo, state_dir=self.root / "other")
        identity = studio_api.Service(other, allow_admin=True, **self.access).call("connect_identity", {})[0]
        self.assertEqual(set(identity), {"fingerprint", "certificate"})
        self.assertNotIn("PRIVATE KEY", identity["certificate"])
        for invalid in (dict(fingerprint="0" * 64), dict(address="127.0.0.1"),
                        dict(certificate=str(self.repo / "old.txt")), dict(port=22)):
            with self.assertRaises(ValueError):
                self.invoke("connect_register", name="desk", **(identity | invalid))
        self.invoke("connect_register", name="desk", **identity)

        def review():
            [row] = self.invoke("connect_devices")["items"]
            return dict(name=row["name"], stamp=row["stamp"])

        initial = review()
        grant = self.invoke("connect_grant", **initial, operations=["preview"], session=self.task)
        self.assertEqual(grant, dict(session=self.task, operations=["preview"]))
        with self.assertRaises(PermissionError):
            self.invoke("connect_revoke", **initial)
        self.invoke("connect_clear_grant", **review())
        self.invoke("connect_revoke", **review())
        self.assertEqual(self.invoke("connect_devices")["total"], 0)

    def test_replaced_worker_stops_before_transport(self):
        with self.assertRaises(ValueError):
            studio_api.Service(self.mission, worker_generation="0" * 32)
        other = Mission(self.repo, state_dir=self.root / "other")
        cert = peers.identity(other)
        peers.register(self.mission, "worker", *cert, address="100.64.1.1")
        old = peers._worker(self.mission, "worker")["generation"]
        stamp = self.invoke("connect_devices")["items"][0]["stamp"]
        peers.revoke(self.mission, "worker")
        peers.register(self.mission, "worker", *cert, address="100.64.1.1")
        with patch.object(peers, "call") as call:
            for value in (old, "", 42):
                with self.assertRaises(PermissionError):
                    studio_api.Service(self.mission, worker="worker", worker_generation=value)
            with self.assertRaises(PermissionError):
                self.invoke("connect_probe", name="worker", stamp=stamp)
            call.assert_not_called()

    def test_invite_from_cli_review_over_http_and_revoke_with_mcp(self):
        args = dict(login="studio@example.invalid", session=self.task, reply=True, minutes=5)
        invite = json.loads(subprocess.check_output([*self.command, "call", "connect_browser_invite",
                                                     "--json", json.dumps(args)], timeout=15))
        with self.server():
            row, = self.http("connect_browser_grants")["items"]
        self.assertEqual(row["id"], invite["id"])
        self.assertEqual(row["task"], self.task)
        self.assertEqual(row["scopes"], ["reply", "status", "studio"])
        self.assertNotIn(invite["code"], json.dumps(row))
        messages = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                    dict(method="tools/call", params={"name": "studio_connect_browser_revoke",
                                                     "arguments": {"device": row["id"]}})]
        payload = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0")) + "\n" for i, item in enumerate(messages))
        output = subprocess.check_output([*self.command, "mcp"], input=payload, text=True, timeout=15)
        self.assertEqual(json.loads(output.splitlines()[-1])["result"]["structuredContent"], {"revoked": True})
        self.assertEqual(self.invoke("connect_browser_grants")["total"], 0)

    def test_profile_shared_across_three_transports(self):
        args = dict(name="Monitor", client="solenta", target="local", operations=["sessions"],
                    allow_write=False, allow_private=False)
        saved = json.loads(subprocess.check_output([*self.command, "call", "connect_save_profile",
                                                    "--json", json.dumps(args)], timeout=15))
        profile = dict(profile_id=saved["id"])
        with self.server():
            self.assertEqual(self.http("connect_profiles")["profiles"][0]["stamp"], saved["stamp"])
            exported = self.http("connect_export", **profile)
        messages = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                    dict(method="tools/call", params={"name": "studio_connect_export", "arguments": profile})]
        payload = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0")) + "\n" for i, item in enumerate(messages))
        output = subprocess.check_output([*self.command, "mcp"], input=payload, text=True, timeout=15)
        self.assertEqual(json.loads(output.splitlines()[-1])["result"]["structuredContent"], exported)
        self.assertNotIn("--allow-admin", exported["config"])
        updated = self.invoke("connect_save_profile", **profile, stamp=saved["stamp"], **(args | {"name": "New"}))
        with patch.object(connect_profiles.clients, "_inspect_server") as inspect:
            with self.assertRaises(connect_profiles.Conflict):
                self.invoke("connect_test", **profile, stamp=saved["stamp"])
            inspect.assert_not_called()
        self.invoke("connect_delete_profile", **profile, stamp=updated["stamp"])
        self.assertFalse(self.invoke("connect_profiles")["profiles"])
