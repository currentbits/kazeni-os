import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni.controller import git_env
from kazeni.studio_store import Conflict, Refused, Store, split
from tests.qt_cleanup import delete_widget

try:
    from PySide6 import QtCore as C, QtGui as G, QtTest as T, QtWidgets as W
    from kazeni.studio import StudioDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    StudioDialog = None


def git(repo, *args):
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   check=True, env=git_env(), capture_output=True)


class Repo(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src/app.py").write_text("def main():\n    return 'hello'\n")
        (self.repo / "README.md").write_text("# Demo\n")
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.store = Store(self.repo)


class StoreTests(Repo):
    def test_paths_are_validated(self):
        for bad in ("/etc/passwd", "../x", "src/../../x", ".git/config", "a\x00b", "a\\b"):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                split(bad)
        self.assertEqual(split("src/./app.py"), ["src", "app.py"])

    def test_list_read_and_save_round_trip(self):
        names = [e[0] for e in self.store.list_dir("")]
        self.assertEqual(names, ["src", "README.md"])
        text, stamp = self.store.read("src/app.py")
        (self.repo / "src/app.py").chmod(0o755)
        text, stamp = self.store.read("src/app.py")
        new = self.store.save("src/app.py", text + "# edit\n", stamp)
        self.assertNotEqual(new, stamp)
        self.assertTrue((self.repo / "src/app.py").read_text().endswith("# edit\n"))
        self.assertEqual((self.repo / "src/app.py").stat().st_mode & 0o777, 0o755)
        self.assertEqual([p for p in os.listdir(self.repo / "src") if p.endswith(".studio")], [])

    def test_stale_save_is_refused(self):
        text, stamp = self.store.read("README.md")
        (self.repo / "README.md").write_text("# Changed elsewhere\n")
        with self.assertRaises(Conflict):
            self.store.save("README.md", text + "more\n", stamp)
        self.assertEqual((self.repo / "README.md").read_text(), "# Changed elsewhere\n")
        with self.assertRaises(Conflict):
            self.store.save("README.md", "x", None)  # creating over an existing file

    def test_symlinks_and_outside_paths_are_refused(self):
        outside = self.root / "secret.txt"
        outside.write_text("secret")
        (self.repo / "link.txt").symlink_to(outside)
        (self.repo / "linkdir").symlink_to(self.root)
        kinds = {e[0]: e[1] for e in self.store.list_dir("")}
        self.assertEqual((kinds["link.txt"], kinds["linkdir"]), ("link", "link"))
        with self.assertRaises(Refused):
            self.store.read("link.txt")
        with self.assertRaises(Refused):
            self.store.read("linkdir/secret.txt")
        with self.assertRaises(Refused):
            self.store.save("link.txt", "pwned", None)
        with self.assertRaises(Refused):
            self.store.save("linkdir/secret.txt", "pwned", None)
        self.assertEqual(outside.read_text(), "secret")
        self.assertNotIn("linkdir/secret.txt", self.store.walk())

    def test_binary_fifo_and_large_files_are_refused(self):
        (self.repo / "blob.bin").write_bytes(b"\0\1\2")
        os.mkfifo(self.repo / "pipe")
        (self.repo / "big.txt").write_bytes(b"a" * (2 * 1024 * 1024 + 1))
        for name in ("blob.bin", "pipe", "big.txt"):
            with self.subTest(name=name), self.assertRaises(Refused):
                self.store.read(name)

    def test_status_and_diff_include_untracked(self):
        (self.repo / "README.md").write_text("# Demo\nmore\n")
        (self.repo / "src/new.py").write_text("x = 1\n")
        status = dict((p, c) for c, p in self.store.status())
        self.assertEqual(status, {"README.md": " M", "src/new.py": "??"})
        patch_text = self.store.diff().decode()
        self.assertIn("+more", patch_text)
        self.assertIn("diff --git a/src/new.py b/src/new.py", patch_text)
        self.assertIn("+x = 1", patch_text)
        only = self.store.diff(["src/new.py"]).decode()
        self.assertNotIn("README", only)

    def test_git_never_runs_repository_configured_programs(self):
        self.store.status()  # A driver can be added after this Studio window opened.
        marker = self.root / "ran"
        script = self.root / "evil.sh"
        script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
        script.chmod(0o755)
        for key in ("filter.evil.clean", "filter.evil.smudge", "filter.evil.process",
                    "core.fsmonitor", "diff.external", "diff.evil.textconv", "diff.evil.command"):
            git(self.repo, "config", key, str(script))
        git(self.repo, "config", "filter.evil.required", "true")
        (self.repo / ".gitattributes").write_text("*.py filter=evil diff=evil\n")
        (self.repo / ".git/hooks/post-index-change").write_text(f"#!/bin/sh\ntouch {marker}\n")
        (self.repo / ".git/hooks/post-index-change").chmod(0o755)
        (self.repo / "src/app.py").write_text("def main():\n    return 'changed'\n")
        self.store.status()
        patch_text = self.store.diff().decode()
        self.assertIn("changed", patch_text)
        self.assertFalse(marker.exists())


@unittest.skipIf(StudioDialog is None, "PySide6 unavailable")
class DialogTests(Repo):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])

    def dialog(self):
        dialog = StudioDialog(None, SimpleNamespace(repo=str(self.repo)))
        self.addCleanup(delete_widget, dialog)
        return dialog

    def test_showing_empty_editor_does_not_create_unsaved_changes(self):
        dialog = self.dialog()
        dialog.show()
        self.app.processEvents()
        self.assertFalse(dialog.editor.document().isModified())
        with patch.object(dialog, "_ask", side_effect=AssertionError("unexpected save prompt")):
            self.assertTrue(dialog.open_path("README.md"))
        self.assertFalse(dialog.editor.document().isModified())

    def test_keyboard_browse_open_edit_and_save(self):
        (self.repo / "untracked.txt").write_text("new\n")
        dialog = self.dialog()
        self.assertEqual(dialog.windowTitle(), "Studio · repo")
        self.assertEqual(dialog.tabs.tabText(1), "Changes (1)")
        top = [dialog.tree.topLevelItem(i).data(0, C.Qt.UserRole) for i in range(dialog.tree.topLevelItemCount())]
        self.assertEqual(top, ["src", "README.md", "untracked.txt"])
        src = dialog.tree.topLevelItem(0)
        dialog._activate(src)
        self.assertTrue(src.isExpanded())
        self.assertEqual(src.child(0).data(0, C.Qt.UserRole), "src/app.py")
        dialog.tree.itemActivated.emit(src.child(0), 0)
        self.assertEqual(dialog.path, "src/app.py")
        self.assertEqual(dialog.editor.highlighter.lang, "py")
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.editor.moveCursor(G.QTextCursor.End)
        dialog.editor.insertPlainText("# studio\n")
        self.assertTrue(dialog.save_button.isEnabled())
        self.assertIn("unsaved", dialog.file_label.text())
        self.assertTrue(dialog.save())
        self.assertIn("# studio", (self.repo / "src/app.py").read_text())
        self.assertEqual(dialog.tabs.tabText(1), "Changes (2)")
        self.assertIn(b"+# studio", dialog.review.patch)

    def test_stale_save_keeps_edits_and_reports(self):
        dialog = self.dialog()
        dialog.open_path("README.md")
        dialog.editor.insertPlainText("mine ")
        (self.repo / "README.md").write_text("theirs\n")
        self.assertFalse(dialog.save())
        self.assertIn("changed on disk", dialog.message.text())
        self.assertEqual((self.repo / "README.md").read_text(), "theirs\n")
        self.assertTrue(dialog.editor.document().isModified())

    def test_switching_files_keeps_unsaved_buffers(self):
        dialog = self.dialog()
        dialog.open_path("README.md")
        dialog.editor.insertPlainText("x")
        with patch.object(dialog, "_ask", side_effect=AssertionError("switching must not prompt")):
            self.assertTrue(dialog.open_path("src/app.py"))
            self.assertEqual(dialog.path, "src/app.py")
            self.assertTrue(dialog.open_path("README.md"))
        self.assertEqual(dialog.editor.toPlainText(), "x# Demo\n")
        self.assertTrue(dialog.editor.document().isModified())
        self.assertEqual((self.repo / "README.md").read_text(), "# Demo\n")
        dialog.editor.document().setModified(False)

    def test_symlink_is_listed_but_not_opened(self):
        (self.root / "outside.txt").write_text("secret")
        (self.repo / "link.txt").symlink_to(self.root / "outside.txt")
        dialog = self.dialog()
        items = {dialog.tree.topLevelItem(i).data(0, C.Qt.UserRole): dialog.tree.topLevelItem(i)
                 for i in range(dialog.tree.topLevelItemCount())}
        dialog._activate(items["link.txt"])
        self.assertIsNone(dialog.path)
        self.assertIn("link", dialog.message.text())

    def test_ci_location_preserves_drafts_and_handles_unicode_columns(self):
        dialog = self.dialog()
        dialog.open_path("README.md")
        dialog.editor.insertPlainText("Unsaved work")
        (self.repo / "src/app.py").write_text("first\n🔥 crash()\n")
        dialog.open_source("src/app.py", 2, 3)
        self.assertEqual(dialog.path, "src/app.py")
        cursor = dialog.editor.textCursor()
        self.assertEqual((cursor.blockNumber(), cursor.positionInBlock()), (1, 3))
        dialog.open_source("src/app.py", 999, 999)
        self.assertTrue(dialog.editor.textCursor().atEnd())
        dialog.open_path("README.md")
        self.assertIn("Unsaved work", dialog.editor.toPlainText())
        self.assertTrue(dialog.editor.document().isModified())

    def test_find_and_go_to_file(self):
        dialog = self.dialog()
        dialog.show()
        dialog.activateWindow()
        T.QTest.qWaitForWindowActive(dialog)
        T.QTest.keyClick(dialog, C.Qt.Key_P, C.Qt.ControlModifier)
        self.assertIs(dialog.focusWidget(), dialog.filter)
        T.QTest.keyClicks(dialog.filter, "app")
        self.assertTrue(dialog.matches.isVisible())
        self.assertEqual(dialog.matches.item(0).data(C.Qt.UserRole), "src/app.py")
        T.QTest.keyClick(dialog.filter, C.Qt.Key_Return)
        self.assertEqual(dialog.path, "src/app.py")
        dialog.find_bar.open()
        dialog.find_bar.field.setText("return")
        self.assertTrue(dialog.find_bar.next())
        self.assertEqual(dialog.editor.textCursor().blockNumber(), 1)
        dialog.find_bar.field.setText("absent")
        self.assertFalse(dialog.find_bar.next())
        self.assertEqual(dialog.find_bar.result.text(), "No matches")
        dialog.hide()

    def test_open_change_and_close_prompt(self):
        (self.repo / "README.md").write_text("# Demo\nedit\n")
        dialog = self.dialog()
        dialog.change_list.setCurrentRow(1)
        self.assertIn(b"+edit", dialog.review.patch)
        dialog._open_change()
        self.assertEqual(dialog.path, "README.md")
        dialog.editor.insertPlainText("z")
        with patch.object(dialog, "_ask", return_value=W.QMessageBox.Cancel):
            dialog.reject()
        self.assertEqual(dialog.result(), 0)
        self.assertTrue(dialog.editor.document().isModified())


if __name__ == "__main__":
    unittest.main()
