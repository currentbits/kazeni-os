"""Kazeni Connect profiles: validation, private storage, pinned exports and a real handshake."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import clients, connect_profiles as cp, peers
from kazeni.controller import Controller
from kazeni.mission import Mission


def sample(**changes):
    return dict(dict(name="Review", client="t3", target="local", operations=["sessions", "capacity"],
                     allow_private=False, allow_write=False), **changes)


class ValidationTest(unittest.TestCase):
    def test_normalizes_order_and_name(self):
        clean = cp.normalize(sample(name="  Cafe\u0301 ", operations=["capacity", "sessions"]))
        self.assertEqual(clean["name"], "Café")
        self.assertEqual(clean["operations"], ["sessions", "capacity"])
        self.assertNotIn("session", clean)

    def test_access_levels_must_match_operations_exactly(self):
        self.assertTrue(cp.normalize(sample(operations=["conversation"], allow_private=True))["allow_private"])
        self.assertTrue(cp.normalize(sample(operations=["reply"], allow_private=True, allow_write=True))["allow_write"])
        for changes in ({"operations": ["conversation"]},                                  # private needed
                        {"operations": ["reply"], "allow_private": True},                  # write needed
                        {"allow_private": True},                                           # excess private
                        {"allow_write": True},                                             # excess write
                        {"operations": ["git_status"], "allow_private": True, "allow_write": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                cp.normalize(sample(**changes))

    def test_rejects_bad_fields_secrets_and_unscoped_sessions(self):
        session = "a" * 24
        for changes in ({"extra": 1}, {"token": "x"}, {"client": "vscode"}, {"target": "LOCAL"},
                        {"target": "bad name"}, {"operations": []}, {"operations": ["sessions", "sessions"]},
                        {"operations": ["launchx"]}, {"operations": "sessions"},
                        {"name": "line\nbreak"}, {"name": " "}, {"name": "x" * 81},
                        {"name": "sk-proj-" + "x" * 32}, {"allow_write": 0},
                        {"session": "A" * 24}, {"session": session},  # sessions is not session-scoped
                        {"target": "lab", "operations": ["launch"], "allow_private": True, "allow_write": True},
                        {"target": "lab", "operations": ["desktop_status"], "allow_private": True,
                         "session": session}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                cp.normalize(sample(**changes))
        clean = cp.normalize(sample(operations=["conversation", "preview"], allow_private=True, session=session))
        self.assertEqual(clean["session"], session)
        remote = cp.normalize(sample(target="lab", operations=["conversation"], allow_private=True, session=session))
        self.assertEqual(remote["target"], "lab")

    def test_admin_operations_are_never_offered(self):
        from kazeni import studio_ops
        spec = dict(studio_ops.SPECS["sessions"], admin=True)
        with patch.dict(studio_ops.SPECS, {"sessions": spec}):
            with self.assertRaises(ValueError):
                cp.normalize(sample())
            with self.assertRaises(ValueError):
                cp.normalize(sample(target="lab", operations=["sessions"]))
            with patch.object(cp, "workers", return_value=[]):
                data = cp.choices(SimpleNamespace())
            for target in ("local", "remote"):
                self.assertNotIn("sessions", {item["name"] for item in data["operations"][target]})

    def test_choices_are_json_safe(self):
        mission = SimpleNamespace(_owner=SimpleNamespace(tasks=Path("/nonexistent/kazeni-test")))
        with patch.object(cp, "workers", return_value=[]):
            data = cp.choices(mission)
        json.dumps(data)
        remote = {item["name"] for item in data["operations"]["remote"]}
        self.assertNotIn("launch", remote)
        self.assertIn("conversation", remote)


class Fixture(unittest.TestCase):
    def setUp(self):
        checkout = tempfile.TemporaryDirectory()
        self.addCleanup(checkout.cleanup)
        self.root = Path(checkout.name)
        self.repo = self.root / "project with 'quotes'"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.state = self.root / "state"
        self.owner = Controller(self.repo, state_dir=self.state)
        self.mission = Mission(self.repo, state_dir=self.state)
        worker = SimpleNamespace(_owner=SimpleNamespace(tasks=self.root / "worker"))
        (self.root / "worker").mkdir(mode=0o700)
        self.cert, self.pin = peers.identity(worker)

    def register(self, name="lab"):
        peers.register(self.mission, name, self.cert, self.pin, address="127.0.0.1", port=7311, loopback=True)


class StoreTest(Fixture):

    def test_save_reload_rename_and_delete_with_private_files(self):
        self.assertEqual(cp.list_profiles(self.mission), {"profiles": [], "problems": []})
        saved = cp.save_profile(self.mission, sample())
        directory = self.owner.tasks / cp.DIRECTORY
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        path = directory / (saved["id"] + ".json")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        listing = cp.list_profiles(self.mission)
        json.dumps(listing)
        [row] = listing["profiles"]
        self.assertEqual((row["id"], row["stamp"], row["name"], row["pinned"], row["stale"]),
                         (saved["id"], saved["stamp"], "Review", False, False))
        with self.assertRaises(ValueError):
            cp.save_profile(self.mission, sample(name="review"))
        renamed = cp.save_profile(self.mission, sample(name="Renamed", client="solenta"), saved["id"], saved["stamp"])
        self.assertNotEqual(renamed["stamp"], saved["stamp"])
        self.assertEqual(cp.list_profiles(self.mission)["profiles"][0]["client"], "solenta")
        self.assertEqual(cp.delete_profile(self.mission, saved["id"], renamed["stamp"]), {"deleted": saved["id"]})
        self.assertEqual(cp.list_profiles(self.mission)["profiles"], [])

    def test_stale_revisions_conflict(self):
        saved = cp.save_profile(self.mission, sample())
        newer = cp.save_profile(self.mission, sample(name="Newer"), saved["id"], saved["stamp"])
        with self.assertRaises(cp.Conflict):
            cp.save_profile(self.mission, sample(name="Older"), saved["id"], saved["stamp"])
        with self.assertRaises(cp.Conflict):
            cp.delete_profile(self.mission, saved["id"], saved["stamp"])
        with self.assertRaises(cp.Conflict):
            cp.save_profile(self.mission, sample(), saved["id"], None)
        cp.delete_profile(self.mission, saved["id"], newer["stamp"])
        with self.assertRaises(cp.Conflict):
            cp.save_profile(self.mission, sample(), saved["id"], newer["stamp"])
        with self.assertRaises(ValueError):
            cp.save_profile(self.mission, sample(), "../escape", newer["stamp"])

    def test_unreadable_and_unsafe_records(self):
        saved = cp.save_profile(self.mission, sample())
        directory = self.owner.tasks / cp.DIRECTORY
        bad = directory / ("f" * 32 + ".json")
        bad.write_text('{"version": 1, "profile": {}, "generation": null}')
        bad.chmod(0o600)
        listing = cp.list_profiles(self.mission)
        self.assertEqual([row["id"] for row in listing["profiles"]], [saved["id"]])
        self.assertEqual(listing["problems"], [bad.name])
        directory.chmod(0o755)
        with self.assertRaises(PermissionError):
            cp.list_profiles(self.mission)
        directory.chmod(0o700)
        # Tampering a local profile to carry a pin is refused.
        path = directory / (saved["id"] + ".json")
        record = json.loads(path.read_text())
        record["generation"] = "0" * 32
        path.write_text(json.dumps(record))
        self.assertIn(path.name, cp.list_profiles(self.mission)["problems"])

    def test_export_matches_client_conventions_without_secrets(self):
        session = "a" * 24
        saved = cp.save_profile(self.mission, sample(operations=["conversation", "reply"], allow_private=True,
                                                     allow_write=True, session=session))
        exported = cp.export_profile(self.mission, saved["id"])
        json.dumps(exported)
        server = json.loads(exported["config"])["mcpServers"][cp.SERVER]
        self.assertEqual(server["command"], "/bin/bash")
        self.assertEqual(server["args"][:4], ["-c", 'cd -- "$1" && shift && exec "$@"', cp.SERVER, str(clients.ROOT)])
        tail = server["args"][server["args"].index("--repo"):]
        self.assertEqual(tail, ["--repo", str(self.repo), "studio", "--state-dir", str(self.state),
                                "--allow-private", "--allow-write", "--session", session,
                                "--only", "conversation", "--only", "reply", "mcp"])
        self.assertNotIn("env", server)
        self.assertEqual(len(exported["warnings"]), 2)
        solenta = cp.save_profile(self.mission, sample(name="S", client="solenta"))
        [item] = json.loads(cp.export_profile(self.mission, solenta["id"])["config"])
        self.assertEqual((item["name"], item["transport"]), (cp.SERVER, "stdio"))
        self.assertNotIn("--allow-private", item["args"])

    def test_remote_profiles_pin_generation_and_fail_closed(self):
        with self.assertRaises(LookupError):
            cp.save_profile(self.mission, sample(target="lab"))
        self.register()
        generation = peers._worker(self.mission, "lab")["generation"]
        self.assertIsInstance(generation, str)
        saved = cp.save_profile(self.mission, sample(target="lab", operations=["sessions"]))
        self.assertTrue(cp.list_profiles(self.mission)["profiles"][0]["pinned"])
        args = json.loads(cp.export_profile(self.mission, saved["id"])["config"])["mcpServers"][cp.SERVER]["args"]
        self.assertEqual(args[args.index("--worker"):args.index("--worker") + 4],
                         ["--worker", "lab", "--worker-generation", generation])
        # Re-registration changes the generation: listing marks it stale and exports refuse.
        peers.revoke(self.mission, "lab")
        with self.assertRaises(cp.Conflict):
            cp.export_profile(self.mission, saved["id"])
        self.register()
        row = cp.list_profiles(self.mission)["profiles"][0]
        self.assertTrue(row["stale"])
        self.assertIn("re-registered", row["stale_reason"])
        with self.assertRaises(cp.Conflict), patch.object(clients, "_inspect_server") as inspect:
            cp.test_profile(self.mission, saved["id"])
        inspect.assert_not_called()
        # An ordinary edit keeps the old pin; only an explicit re-pin trusts the new registration.
        edited = cp.save_profile(self.mission, sample(name="Lab", target="lab", operations=["sessions"]),
                                 saved["id"], row["stamp"])
        self.assertTrue(cp.list_profiles(self.mission)["profiles"][0]["stale"])
        repinned = cp.save_profile(self.mission, sample(name="Lab", target="lab", operations=["sessions"]),
                                   saved["id"], edited["stamp"], repin=True)
        self.assertFalse(cp.list_profiles(self.mission)["profiles"][0]["stale"])
        args = json.loads(cp.export_profile(self.mission, saved["id"])["config"])["mcpServers"][cp.SERVER]["args"]
        self.assertEqual(args[args.index("--worker-generation") + 1], peers._worker(self.mission, "lab")["generation"])
        self.assertNotEqual(args[args.index("--worker-generation") + 1], generation)
        # Retargeting to local drops the pin.
        cp.save_profile(self.mission, sample(name="Lab"), saved["id"], repinned["stamp"])
        self.assertFalse(cp.list_profiles(self.mission)["profiles"][0]["pinned"])
        self.assertEqual(cp.workers(self.mission), ["lab"])

    def test_exported_remote_command_refuses_a_changed_registration(self):
        self.register()
        saved = cp.save_profile(self.mission, sample(target="lab", operations=["sessions"]))
        profile, generation, _ = cp.Store(self.mission).read(saved["id"])
        peers.revoke(self.mission, "lab")
        self.register()
        # Run the settings a client already holds, as `tools` so the process reports and exits.
        server = cp.command(self.mission, profile, generation)
        args = server["args"][:-1] + ["tools"]
        result = subprocess.run([server["command"], *args], capture_output=True, text=True, timeout=60,
                                env={key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ})
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("registration changed", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_real_stdio_handshake_lists_only_profile_tools(self):
        saved = cp.save_profile(self.mission, sample(operations=["sessions", "git_status"], allow_private=True))
        calls = []
        original = clients._inspect_server

        def spy(name, spec, task_id, timeout):
            calls.append(task_id)
            return original(name, spec, task_id, timeout)

        with patch.object(clients, "_inspect_server", spy):
            result = cp.test_profile(self.mission, saved["id"], timeout=30)
        self.assertEqual(calls, [None])  # no task lookup and no tools/call
        self.assertEqual(result, {"tools": ["studio_git_status", "studio_sessions"],
                                  "expected": ["studio_git_status", "studio_sessions"], "missing": []})

    def test_handshake_rejects_tools_outside_profile(self):
        saved = cp.save_profile(self.mission, sample(operations=["sessions"]))
        with patch.object(clients, "_inspect_server", return_value=({"studio_sessions", "studio_launch"}, None)):
            with self.assertRaises(clients.PreflightError):
                cp.test_profile(self.mission, saved["id"])
        with patch.object(clients, "_inspect_server", return_value=(set(), None)):
            with self.assertRaises(clients.PreflightError):
                cp.test_profile(self.mission, saved["id"])

    def test_profiles_never_live_in_the_checkout(self):
        inside = SimpleNamespace(repo=self.repo, _owner=SimpleNamespace(tasks=self.repo / ".kazeni"))
        (self.repo / ".kazeni").mkdir(mode=0o700)
        with self.assertRaises(PermissionError):
            cp.list_profiles(inside)
        self.assertFalse(os.path.exists(self.repo / ".kazeni" / cp.DIRECTORY))


if __name__ == "__main__":
    unittest.main()
