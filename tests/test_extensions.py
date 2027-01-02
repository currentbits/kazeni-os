"""Offline signature, consent, recovery and local feed checks."""

from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop import extension, extension_feed
from kazeni import agent_desktop
from kazeni.controller import Controller


class ExtensionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = self.home / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {
            "XDG_STATE_HOME": str(self.home / "state"), "XDG_RUNTIME_DIR": str(self.runtime),
            "KAZENI_NO_EXTENSIONS": "0", "HYPRLAND_INSTANCE_SIGNATURE": "extension-tests",
        }))
        self.store = extension.ExtensionStore(installed_version=(0, 62, 0))
        self.v1 = self.bundle("queue-v1")
        self.v2 = self.bundle("queue-v2")
        self.overprivileged = self.bundle("queue-overprivileged")

    @staticmethod
    def bundle(name):
        return extension.read_bundle(extension.ASSETS / f"{name}.kazeni-widget")

    def install(self, bundle):
        self.store.install(bundle, expected=self.store.state())

    def enable(self):
        self.store.enable(expected=self.store.state(), allow_counts=True)

    def cli(self):
        result = subprocess.run(
            [sys.executable, "-I", str(extension.ASSETS.parent / "extension_feed.py")],
            cwd=self.home, check=True, capture_output=True, timeout=5,
        )
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def local_controller(self, project_name="repo"):
        repo = self.home / project_name
        repo.mkdir()
        (repo / ".git").mkdir()
        owner = Controller(repo)
        agent_desktop.activate(SimpleNamespace(repo=repo, image=owner.image, state_dir=None))
        return owner

    def task(self, owner, digit, state, *, locked=True, mode="coding"):
        task_id = digit * 24
        directory = owner.tasks / task_id
        directory.mkdir(mode=0o700)
        lock = self.enterContext((directory / "owner").open("xb"))
        if locked:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (directory / "status.json").write_text(json.dumps({
            "id": task_id, "state": state, "mode": mode, "prompt": "private",
            "title": "private project", "worker": "private host",
        }))
        return directory

    def test_signature_covers_every_manifest_field(self):
        info = self.store.inspect(self.v1)
        self.assertEqual((info.release, info.signer, info.publisher), ("1.0.0", "kazeni-preview", "Kazeni preview"))
        self.assertEqual((info.minimum, info.before, info.permissions), ("0.62.0", "0.63.0", ("local-job-counts",)))
        self.assertFalse(info.problem)
        for field in ("version", "name", "permissions", "kazeni", "widget", "publisher"):
            with self.subTest(field=field):
                changed = deepcopy(self.v1)
                changed["manifest"][field] = "changed"
                with self.assertRaisesRegex(extension.ExtensionError, "signature is invalid"):
                    self.install(changed)
        stranger = deepcopy(self.v1)
        stranger["manifest"]["signer"] = "stranger"
        with self.assertRaisesRegex(extension.ExtensionError, "signer is not trusted"):
            self.install(stranger)
        with self.assertRaisesRegex(extension.ExtensionError, "bundle fields"):
            self.install(dict(self.v1, script="run me"))
        self.assertEqual(self.store.state(), extension.empty_state())

    def test_file_inputs_are_bounded_and_unambiguous(self):
        path = self.home / "input.kazeni-widget"
        for content in (b"{}", b'{"a":1,"a":2}', b'{"number":1e9999}', b"[" * 1500, b" " * 9000):
            with self.subTest(content=content[:22]):
                path.write_bytes(content)
                with self.assertRaises(extension.ExtensionError):
                    self.install(extension.read_bundle(path))
        path.unlink()
        os.mkfifo(path)
        with self.assertRaisesRegex(extension.ExtensionError, "regular file"):
            extension.read_bundle(path)

    def test_incompatible_kazeni_versions_are_refused(self):
        for version in ((0, 60, 0), (0, 61, 0), (0, 63, 0)):
            store = extension.ExtensionStore(self.store.directory, installed_version=version)
            self.assertIn("incompatible", store.inspect(self.v1).problem)
            with self.assertRaisesRegex(extension.ExtensionError, "incompatible"):
                store.install(self.v1, expected=store.state())
        self.assertEqual(self.store.state(), extension.empty_state())

    def test_explicit_consent_revocation_and_removal(self):
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        self.install(self.v1)
        self.assertFalse(self.store.state()["enabled"])
        self.assertFalse(self.store.state()["granted"])
        with self.assertRaisesRegex(extension.ExtensionError, "Allow access"):
            self.store.enable(expected=self.store.state())
        self.enable()
        self.assertEqual(self.cli(), dict(enabled=True, running=0, queued=0))
        self.store.disable()
        self.assertTrue(self.store.state()["granted"])
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        self.store.enable(expected=self.store.state())
        self.store.disable(revoke=True)
        self.assertFalse(self.store.state()["granted"])
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        self.store.remove(expected=self.store.state())
        self.assertEqual(self.store.state(), extension.empty_state())

    def test_failed_updates_preserve_the_active_release_and_rollback(self):
        self.install(self.v1)
        self.enable()
        self.install(self.v2)
        accepted = self.store.state()
        self.assertEqual(accepted["previous"], self.v1)
        self.assertTrue(accepted["enabled"])
        self.assertTrue(accepted["granted"])
        self.assertEqual(self.store.inspect(self.overprivileged).permissions, ("local-job-counts", "clipboard.read"))
        for _ in range(3):
            with self.assertRaisesRegex(extension.ExtensionError, "unsupported permissions"):
                self.install(self.overprivileged)
            with self.assertRaisesRegex(extension.ExtensionError, "Choose a newer"):
                self.install(self.v1)
            self.assertEqual(self.store.state(), accepted)
        self.store.disable(revoke=True)
        self.store.rollback(expected=self.store.state())
        self.assertEqual(self.store.state()["current"], self.v1)
        self.assertIsNone(self.store.state()["previous"])
        self.assertFalse(self.store.state()["enabled"])
        self.assertFalse(self.store.state()["granted"])

    def test_interrupted_replace_leaves_a_valid_installation(self):
        with patch.object(extension.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.install(self.v1)
        self.assertEqual(self.store.state(), extension.empty_state())
        self.install(self.v1)
        confirmed = self.store.state()
        with patch.object(extension.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.install(self.v2)
        self.assertEqual(self.store.state(), confirmed)
        self.assertEqual({item.name for item in self.store.directory.iterdir()}, {"state.json", "lock"})
        self.install(self.v2)
        self.assertEqual(self.store.state()["previous"], self.v1)

    def test_stale_inspection_and_consent_cannot_commit(self):
        first = self.store.state()
        self.install(self.v1)
        second = self.store.state()
        self.store.pause(True)
        with self.assertRaisesRegex(extension.ExtensionError, "changed during the review"):
            self.store.install(self.v2, expected=first)
        with self.assertRaisesRegex(extension.ExtensionError, "changed during the review"):
            self.store.enable(expected=second, allow_counts=True)
        self.assertTrue(self.store.state()["paused"])

    def test_disable_all_and_recovery_environment_stop_the_feed(self):
        self.install(self.v1)
        self.enable()
        with patch.dict(os.environ, {"KAZENI_NO_EXTENSIONS": "1"}):
            self.assertEqual(self.cli(), extension_feed.DISABLED)
            self.assertTrue(self.store.state()["enabled"])
            with self.assertRaisesRegex(extension.ExtensionError, "disabled for this session"):
                self.enable()
        self.store.pause(True)
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        self.store.pause(False)
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        self.store.enable(expected=self.store.state())
        self.assertEqual(self.cli(), dict(enabled=True, running=0, queued=0))

    def test_corrupt_state_can_be_reset_or_a_bad_active_bundle_rolled_back(self):
        self.install(self.v1)
        self.enable()
        self.install(self.v2)
        corrupt = self.store.state()
        corrupt["current"]["manifest"]["name"] = "tampered"
        state_path = self.store.directory / "state.json"
        state_path.write_bytes(extension.canonical(corrupt))
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        self.store.rollback(expected=self.store.state())
        self.assertEqual(self.store.state()["current"], self.v1)
        self.assertFalse(self.store.state()["granted"])
        state_path.write_text("{")
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        self.store.reset_damaged_state()
        self.assertEqual(self.store.state(), dict(extension.empty_state(), paused=True))

    def test_private_state_is_required(self):
        self.install(self.v1)
        self.enable()
        path = self.store.directory / "state.json"
        moved = path.rename(self.home / "moved")
        path.symlink_to(moved)
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        with self.assertRaises(OSError):
            self.store.disable(revoke=True)
        self.assertTrue(json.loads(moved.read_bytes())["granted"])

    def test_feed_skips_counts_when_disabled_or_on_guest(self):
        self.install(self.v1)
        with patch.object(extension_feed, "local_counts") as counts:
            self.assertEqual(extension_feed.sample(self.store), extension_feed.DISABLED)
            self.enable()
            with patch.object(extension, "owner_desktop", return_value=False):
                self.assertEqual(extension_feed.sample(self.store), extension_feed.DISABLED)
            counts.assert_not_called()

    def test_feed_discards_counts_if_grant_changes_during_read(self):
        self.install(self.v1)
        self.enable()

        def during_read():
            self.store.disable(revoke=True)
            return {"running": 8, "queued": 9}

        with patch.object(extension_feed, "local_counts", side_effect=during_read):
            self.assertEqual(extension_feed.sample(self.store), extension_feed.DISABLED)

    def test_isolated_cli_counts_only_local_selected_project(self):
        self.install(self.v1)
        self.enable()
        other = self.local_controller("other")
        self.task(other, "a", "running")
        owner = self.local_controller()
        running = self.task(owner, "b", "running")
        self.task(owner, "c", "queued")
        self.task(owner, "d", "running", mode="ci")
        stale = self.task(owner, "e", "running", locked=False)
        self.task(owner, "f", "closed", locked=False)
        self.task(owner, "1", "running", mode="remote")
        self.assertEqual(self.cli(), dict(enabled=True, running=1, queued=1))
        self.store.remove(expected=self.store.state())
        self.assertEqual(self.cli(), extension_feed.DISABLED)
        for path in (running, stale):
            self.assertEqual(json.loads((path / "status.json").read_bytes())["state"], "running")


if __name__ == "__main__":
    unittest.main()
