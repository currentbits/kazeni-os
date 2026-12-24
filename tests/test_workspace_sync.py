"""Reviewed workspace exchange between separate clones over a pinned loopback listener."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from kazeni import peers, workspace_sync as sync, workspaces
from kazeni.controller import git_env
from kazeni.mission import Mission


class Exchange(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = self.root / "source"
        git = ["git", "-c", "user.name=Trial", "-c", "user.email=t@example.invalid"]
        for args in (["init", "-q", repo], ["-C", repo, "commit", "--allow-empty", "-qm", "Start"],
                     ["clone", "-q", repo, self.root / "clone"]):
            subprocess.run(git + args, check=True, env=git_env())
        self.source = Mission(repo, state_dir=self.root / "a")
        self.target = Mission(self.root / "clone", state_dir=self.root / "b")
        self.listener = self.enterContext(peers.server(self.source, port=0, loopback=True))
        thread = threading.Thread(target=self.listener.serve_forever, kwargs={"poll_interval": .025})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.listener.shutdown)
        peers.register(self.source, "desk", *peers.identity(self.target), scopes=peers.SCOPES)
        self.register_source()
        record = workspaces.create(self.source, "Release")
        self.key = record["id"]
        self.item = workspaces.save_memory(self.source, self.key, "Use revision A.", record["revision"])

    def register_source(self):
        peers.register(self.target, "machine", *peers.identity(self.source), address="127.0.0.1",
                       port=self.listener.server_address[1], loopback=True)

    def publish(self):
        offer = sync.offer(self.source, "desk", self.key)
        sync.publish(self.source, "desk", self.key, offer["token"])

    def compare(self):
        return sync.preview(self.target, "machine", self.key)

    def apply(self, review):
        return sync.pull(self.target, "machine", self.key, review["token"])

    def test_only_explicitly_published_saved_notes_move(self):
        other = workspaces.create(self.source, "Private")
        with self.assertRaises(PermissionError):
            sync.available(self.target, "machine")
        self.publish()
        rows = sync.available(self.target, "machine")
        self.assertEqual(rows, [dict(id=self.key, name="Release", revision=self.item["revision"])])
        self.assertNotIn("Use revision A.", (peers._directory(self.source) / "registry.json").read_text())
        with self.assertRaises(PermissionError):
            sync.preview(self.target, "machine", other["id"])
        preview = self.compare()
        self.assertIsNone(preview["local"])
        self.assertEqual(workspaces.list_workspaces(self.target), [])
        result = self.apply(preview)
        self.assertEqual(result["memory"], self.item["memory"])
        self.assertNotEqual(result["revision"], self.item["revision"])
        self.assertEqual(self.apply(self.compare()), result)
        self.assertIsNone(workspaces.active_id(self.target))
        self.assertFalse(self.target.tasks())
        self.assertEqual(list(self.target.repo.iterdir()), [self.target.repo / ".git"])
        sync.unpublish(self.source, "desk", self.key)
        with self.assertRaises(PermissionError):
            self.compare()
        self.assertEqual(workspaces.get(self.target, self.key), result)

    def test_either_edit_invalidates_review_and_publication_is_revision_bound(self):
        self.publish()
        original = self.apply(self.compare())
        old = self.compare()
        prior = sync.offer(self.source, "desk", self.key)
        workspaces.save_memory(self.source, self.key, "Next version", self.item["revision"])
        with self.assertRaises(workspaces.Conflict):
            sync.publish(self.source, "desk", self.key, prior["token"])
        self.assertEqual(sync.available(self.target, "machine"), [])
        with self.assertRaises(PermissionError):
            self.apply(old)
        self.publish()
        with self.assertRaises(workspaces.Conflict):
            self.apply(old)
        new = self.compare()
        workspaces.save_memory(self.target, self.key, "Keep this edit", original["revision"])
        with self.assertRaises(workspaces.Conflict):
            self.apply(new)
        self.assertEqual(self.compare()["local"]["memory"], "Keep this edit")
        self.assertEqual(self.apply(self.compare())["memory"], "Next version")

    def test_cli_exchange_rechecks_review_token(self):
        def command(mission, *args, fail=False):
            result = subprocess.run(
                [sys.executable, "-m", "kazeni", "--repo", mission.repo, "workspace-sync",
                 "--state-dir", mission.state_dir, *args], capture_output=True, timeout=15, text=True)
            self.assertEqual(result.returncode, int(fail), result.stderr)
            if not fail:
                return json.loads(result.stdout)

        self.assertEqual(command(self.source, "local"), [dict(id=self.key, name="Release")])
        offer = command(self.source, "offer", "desk", self.key)
        command(self.source, "publish", "desk", self.key, "--reviewed", offer["token"])
        self.assertEqual(command(self.target, "available", "machine")[0]["id"], self.key)
        preview = command(self.target, "preview", "machine", self.key)
        command(self.target, "pull", "machine", self.key, "--reviewed", offer["token"], fail=True)
        self.assertEqual(workspaces.list_workspaces(self.target), [])
        result = command(self.target, "pull", "machine", self.key, "--reviewed", preview["token"])
        self.assertEqual(result["memory"], self.item["memory"])
        command(self.source, "unpublish", "desk", self.key)
        command(self.target, "available", "machine", fail=True)

    def test_registration_replacement_or_other_project_stops_sync(self):
        self.publish()
        review = self.compare()
        peers.revoke(self.target, "machine")
        self.register_source()
        with self.assertRaises(workspaces.Conflict):
            self.apply(review)
        with patch.object(sync, "_project", side_effect=lambda m: "different" if m is self.target else "original"):
            with self.assertRaises(PermissionError):
                self.compare()
        self.assertEqual(workspaces.list_workspaces(self.target), [])

    def test_name_collision_and_malformed_replies_do_not_change_local_notes(self):
        local = workspaces.create(self.target, "release")
        self.publish()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.apply(self.compare())
        for data in (dict(self.item, memory="a" * 4097), dict(self.item, memory="bad\0text"),
                     dict(self.item, tasks=[]), dict(self.item, id="a" * 32)):
            with patch.object(peers, "call", return_value=dict(ok=True, workspace=data)), self.assertRaises(ValueError):
                self.compare()
        self.assertEqual(workspaces.list_workspaces(self.target), [local])


try:
    from kazeni.workspace_sync_ui import WorkspaceSync
    from kazeni.mission_ui import application
    from PySide6.QtTest import QTest
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    WorkspaceSync = None


@unittest.skipIf(WorkspaceSync is None, "Install PySide6 to run Mission Control")
class SyncDialog(unittest.TestCase):
    setUp = Exchange.setUp
    register_source = Exchange.register_source

    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def dialog(self, mission):
        dialog = WorkspaceSync(None, mission)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        return dialog

    def click(self, dialog, button):
        self.assertTrue(button.isEnabled(), dialog.notice.text())
        button.click()
        for _ in range(500):
            QTest.qWait(15)
            if dialog.job is None:
                return
        self.fail("Timed out during workspace sync")

    def test_share_compare_save_and_stop_sharing(self):
        sender, receiver = self.dialog(self.source), self.dialog(self.target)
        self.assertEqual(sender.tabs.currentIndex(), 1)
        self.assertFalse(receiver.pull.isEnabled())
        with patch("kazeni.workspace_sync_ui.confirm", return_value=False):
            self.click(sender, sender.publish)
        self.assertFalse(sender.revoke.isEnabled())
        with patch("kazeni.workspace_sync_ui.confirm", return_value=True):
            self.click(sender, sender.publish)
        self.assertTrue(sender.revoke.isEnabled(), sender.notice.text())
        self.click(receiver, receiver.fetch)
        self.assertFalse(receiver.pull.isEnabled())
        self.click(receiver, receiver.compare)
        self.assertEqual(receiver.remote_notes.toPlainText(), self.item["memory"])
        self.click(receiver, receiver.pull)
        saved = workspaces.get(self.target, self.key)
        workspaces.save_memory(self.target, self.key, "Keep this", saved["revision"])
        self.click(receiver, receiver.compare)
        self.assertEqual(receiver.local_notes.toPlainText(), "Keep this")
        with patch("kazeni.workspace_sync_ui.confirm", return_value=False):
            self.click(receiver, receiver.pull)
        self.assertEqual(workspaces.get(self.target, self.key)["memory"], "Keep this")
        self.click(sender, sender.revoke)
        self.assertFalse(sender.revoke.isEnabled())
        self.click(receiver, receiver.fetch)
        self.assertFalse(receiver.pull.isEnabled())
        self.assertEqual(receiver.incoming.count(), 0)
