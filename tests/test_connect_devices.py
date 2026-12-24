import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from kazeni import connect_devices as devices, peers


class DevicesTest(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(TemporaryDirectory())
        self.mission = SimpleNamespace(_owner=SimpleNamespace(tasks=Path(work)))
        self.directory = peers._directory(self.mission)
        self.registry = self.directory / "registry.json"
        controller = dict(pem="public PEM", fingerprint="a" * 64, address=None, port=peers.PORT,
                          generation="registration-1", scopes=["status", "view"], loopback=False,
                          ci={"workflows": ["build.yml"]}, agents={"project": "private path"},
                          model={"endpoint": "private endpoint"})
        worker = dict(controller, address="100.64.0.2", generation="registration-2", fingerprint="b" * 64)
        self.registry.write_text(json.dumps({"office": controller, "runner": worker}))

    def test_metadata_and_scoped_grant_round_trip(self):
        rows = devices.list_devices(self.mission)
        controller, worker = rows
        self.assertEqual((controller["role"], worker["role"]), ("controller", "worker"))
        self.assertEqual(controller["fingerprint"], "a" * 64)
        self.assertEqual(worker["address"], "100.64.0.2")
        self.assertTrue(all(controller[k] for k in ("has_ci", "has_agents", "has_shared_model")))
        for value in ("public PEM", "registration-1", "private path", "private endpoint"):
            self.assertNotIn(value, json.dumps(rows))

        session = "c" * 24
        self.assertEqual(devices.set_grant(self.mission, "office", controller["stamp"],
                                           ["preview", "conversation"], session),
                         {"operations": ["conversation", "preview"], "session": session})
        with self.assertRaises(PermissionError):
            devices.clear_grant(self.mission, "office", controller["stamp"])
        controller = devices.list_devices(self.mission)[0]
        self.assertEqual(controller["studio"]["session"], session)
        devices.clear_grant(self.mission, "office", controller["stamp"])
        self.assertIsNone(devices.list_devices(self.mission)[0]["studio"])
        self.assertTrue(devices.list_devices(self.mission)[0]["has_agents"])

    def test_reject_outbound_or_non_scopable_grant(self):
        controller, worker = devices.list_devices(self.mission)
        original = self.registry.read_text()
        with self.assertRaises(ValueError):
            devices.set_grant(self.mission, "runner", worker["stamp"], ["preview"])
        with self.assertRaises(ValueError):
            devices.set_grant(self.mission, "office", controller["stamp"], ["cancel"], "c" * 24)
        self.assertEqual(self.registry.read_text(), original)

    def test_revoke_rechecks_generation_and_other_grants(self):
        controller, worker = devices.list_devices(self.mission)
        peers.revoke_agents(self.mission, "office")
        with self.assertRaises(PermissionError):
            devices.revoke_device(self.mission, "office", controller["stamp"])
        entries = peers._registry(self.directory)
        entries["runner"]["generation"] = "replacement-same-pin"
        self.registry.write_text(json.dumps(entries))
        with self.assertRaises(PermissionError):
            devices.revoke_device(self.mission, "runner", worker["stamp"])
        for row in devices.list_devices(self.mission):
            devices.revoke_device(self.mission, row["name"], row["stamp"])
        self.assertEqual(devices.list_devices(self.mission), [])

    def test_cli_changes_make_review_stale(self):
        controller = devices.list_devices(self.mission)[0]
        peers.grant_studio(self.mission, "office", ["preview"])
        with self.assertRaises(PermissionError):
            devices.set_grant(self.mission, "office", controller["stamp"], ["patch"])
        self.assertEqual(devices.list_devices(self.mission)[0]["studio"]["operations"], ["preview"])
