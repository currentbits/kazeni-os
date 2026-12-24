"""Owner-initiated worktree preparation and conservative cleanup in real Git repositories."""
import json
from unittest.mock import patch

from kazeni import studio_worktrees as wt
from tests.test_studio_worktrees import WorktreeRepo


class LifecycleTests(WorktreeRepo):
    def request(self):
        (self.task_dir / "agent.json").write_text(json.dumps(
            dict(automatic_worktree=True, state="finished", events=[])))
        wt.prepare_automatic(self.mission, [self.task])
        item, = wt.list_worktrees(self.mission)
        self.assertTrue(item.automatic)
        return item

    def expire(self, item, days=8):
        with patch.object(wt.time, "time", return_value=item.created + 86400 * days):
            return wt.expire_worktrees(self.mission)

    def test_receipt_survives_expiry_and_branch_is_retained(self):
        (self.repo / "old.txt").write_text("primary draft")
        before = self.primary_snapshot()
        item = self.request()
        self.assertIn(item.branch, wt.automatic_result(self.task_dir))
        self.assertEqual(self.expire(item), [])
        wt.set_retention(self.mission, 7)
        self.assertEqual(self.expire(item, 6), [])
        wt.set_pinned(self.mission, item, True)
        self.assertEqual(self.expire(item), [])
        pinned, = wt.list_worktrees(self.mission)
        wt.set_pinned(self.mission, pinned, False)
        self.assertEqual(self.expire(item), [item.name])
        self.assertFalse(item.path.exists())
        self.assertEqual(self.git("rev-parse", item.branch).strip().decode(), self.commit)
        wt.prepare_automatic(self.mission, [self.task])
        self.assertEqual(wt.list_worktrees(self.mission), [])
        self.assertEqual(self.primary_snapshot(), before)
        self.assertEqual(self.artifact.read_bytes(), self.patch)

    def test_skip_manual_and_changed_exports(self):
        item = self.request()
        manual = self.prepare("manual")
        wt.set_retention(self.mission, 1)
        self.artifact.write_bytes(b"replaced")
        self.assertEqual(self.expire(item), [])
        self.assertTrue(manual.path.exists() and item.path.exists())

    def test_skip_locks_staged_ignored_untracked_and_edits(self):
        item = self.request()
        wt.set_retention(self.mission, 1)
        self.git("worktree", "lock", str(item.path))
        self.assertEqual(self.expire(item), [])
        self.git("worktree", "unlock", str(item.path))
        self.wgit(item.path, "add", "old.txt")
        self.assertEqual(self.expire(item), [])
        self.wgit(item.path, "reset", "--quiet", "HEAD")
        for path in ("ignored", "untracked", "old.txt"):
            (item.path / path).write_text("owner edits")
            self.assertEqual(self.expire(item), [])
            self.assertEqual((item.path / path).read_text(), "owner edits")
            (item.path / path).unlink()

    def test_no_opt_in_no_checkout_and_invalid_policy_rejected(self):
        (self.task_dir / "agent.json").write_text('{"state":"finished"}')
        wt.prepare_automatic(self.mission, [self.task])
        self.assertEqual(wt.list_worktrees(self.mission), [])
        for bad in (True, -1, 366, "1"):
            with self.assertRaises(wt.WorktreeError):
                wt.set_retention(self.mission, bad)

    def test_pin_and_age_controls_persist_across_dialogs(self):
        try:
            from PySide6 import QtWidgets as W
        except ModuleNotFoundError:
            self.skipTest("PySide6 is unavailable")
        from kazeni.studio_patch_dialog import WorktreeDialog
        app = W.QApplication.instance() or W.QApplication([])
        item = self.request()
        dialog = WorktreeDialog(None, self.mission)
        self.assertEqual(dialog.days.value(), 0)
        dialog.days.setValue(7)
        dialog.save_policy.click()
        dialog.pin_button.click()
        dialog.close()
        reopened = WorktreeDialog(None, self.mission)
        self.assertEqual(reopened.days.value(), 7)
        self.assertEqual(reopened.pin_button.text(), "Unpin")
        self.assertTrue(reopened.current().pinned)
        self.assertEqual(self.expire(item), [])
        reopened.close()
        app.processEvents()
