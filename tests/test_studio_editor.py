"""Studio's multi-file editor buffers and the docked guest terminal."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window, delete_widget
from tests.test_studio import Repo

try:
    from PySide6 import QtCore as C, QtGui as G, QtTest as T, QtWidgets as W
    from kazeni.studio import StudioDialog
    from kazeni.studio_editor import DIRTY_MARK, MAX_BUFFERS
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    StudioDialog = None


def tab_texts(dialog):
    return [dialog.file_tabs.tabText(index) for index in range(dialog.file_tabs.count())]


@unittest.skipIf(StudioDialog is None, "PySide6 unavailable")
class BufferTests(Repo):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])

    def dialog(self):
        dialog = StudioDialog(None, SimpleNamespace(repo=str(self.repo)))
        self.addCleanup(delete_widget, dialog)
        return dialog

    def edit(self, dialog, path, text, at_end=False):
        self.assertTrue(dialog.open_path(path))
        if at_end:
            dialog.editor.moveCursor(G.QTextCursor.End)
        dialog.editor.insertPlainText(text)

    def test_independent_buffers_keep_undo_cursor_and_dirty_markers(self):
        dialog = self.dialog()
        self.edit(dialog, "README.md", "one ")
        self.edit(dialog, "src/app.py", "# two\n", at_end=True)
        app_cursor = dialog.editor.textCursor().position()
        self.assertEqual(dialog.tabs.tabText(0), "Files · 2 unsaved")
        self.assertTrue(all(text.startswith(DIRTY_MARK) for text in tab_texts(dialog)))
        self.assertTrue(dialog.save_all_button.isEnabled())
        self.assertTrue(dialog.open_path("README.md"))
        self.assertEqual(dialog.editor.toPlainText(), "one # Demo\n")
        self.assertEqual(dialog.editor.textCursor().position(), 4)
        dialog.editor.undo()
        self.assertEqual(dialog.editor.toPlainText(), "# Demo\n")
        self.assertFalse(dialog.editor.document().isModified())
        self.assertFalse(tab_texts(dialog)[0].startswith(DIRTY_MARK))
        self.assertEqual(dialog.tabs.tabText(0), "Files · 1 unsaved")
        self.assertTrue(dialog.open_path("src/app.py"))
        self.assertTrue(dialog.editor.toPlainText().endswith("# two\n"))
        self.assertEqual(dialog.editor.textCursor().position(), app_cursor)
        self.assertEqual(dialog.editor.highlighter.lang, "py")
        self.assertTrue(dialog.save_all())
        self.assertTrue((self.repo / "src/app.py").read_text().endswith("# two\n"))
        self.assertEqual((self.repo / "README.md").read_text(), "# Demo\n")
        self.assertEqual(dialog.tabs.tabText(0), "Files")
        self.assertEqual(dialog.dirty_paths(), [])
        self.assertIn("Saved 1 file", dialog.message.text())

    def test_same_names_are_disambiguated_and_paths_normalized(self):
        (self.repo / "docs").mkdir()
        (self.repo / "docs/app.py").write_text("x = 1\n")
        dialog = self.dialog()
        dialog.open_path("src/app.py")
        dialog.open_path("docs/app.py")
        self.assertTrue(dialog.open_path("src/./app.py"))
        self.assertEqual(dialog.file_tabs.count(), 2)
        self.assertEqual(tab_texts(dialog), ["app.py — src", "app.py — docs"])
        self.assertEqual(dialog.path, "src/app.py")

    def test_close_tab_prompts_only_for_its_own_edits(self):
        dialog = self.dialog()
        self.edit(dialog, "README.md", "mine ")
        dialog.open_path("src/app.py")
        with patch.object(dialog, "_ask", side_effect=AssertionError("clean tab must close silently")):
            self.assertTrue(dialog.close_current())
        self.assertEqual(dialog.path, "README.md")
        with patch.object(dialog, "_ask", return_value=W.QMessageBox.Cancel):
            self.assertFalse(dialog.close_current())
        self.assertEqual(dialog.file_tabs.count(), 1)
        with patch.object(dialog, "_ask", return_value=W.QMessageBox.Save):
            self.assertTrue(dialog.close_current())
        self.assertEqual((self.repo / "README.md").read_text(), "mine # Demo\n")
        self.assertIsNone(dialog.path)
        self.assertTrue(dialog.editor.isReadOnly())
        self.assertEqual(dialog.file_label.text(), "No file open")
        self.assertTrue(dialog.file_tabs.isHidden())

    def test_close_dialog_asks_once_for_every_dirty_file(self):
        dialog = self.dialog()
        self.edit(dialog, "README.md", "a")
        self.edit(dialog, "src/app.py", "b")
        with patch.object(dialog, "_ask", return_value=W.QMessageBox.Cancel) as ask:
            dialog.reject()
        ask.assert_called_once()
        self.assertIn("2 files", ask.call_args.args[1])
        self.assertIn("README.md", ask.call_args.args[1])
        self.assertIn("src/app.py", ask.call_args.args[1])
        self.assertEqual(dialog.dirty_paths(), ["README.md", "src/app.py"])
        (self.repo / "README.md").write_text("theirs\n")
        with patch.object(dialog, "_ask", return_value=W.QMessageBox.SaveAll):
            self.assertFalse(dialog.confirm_discard())
        self.assertEqual(dialog.dirty_paths(), ["README.md"])
        self.assertEqual(dialog.path, "README.md")
        self.assertIn("changed on disk", dialog.message.text())
        self.assertEqual((self.repo / "README.md").read_text(), "theirs\n")
        self.assertTrue((self.repo / "src/app.py").read_text().startswith("b"))
        with patch.object(dialog, "_ask", return_value=W.QMessageBox.Discard):
            dialog.reject()
        self.assertEqual(dialog.result(), W.QDialog.Rejected)
        self.assertEqual((self.repo / "README.md").read_text(), "theirs\n")

    def test_external_changes_reload_clean_and_protect_dirty_buffers(self):
        dialog = self.dialog()
        dialog.open_path("src/app.py")
        self.edit(dialog, "README.md", "mine ")
        (self.repo / "src/app.py").write_text("print('agent')\n")
        (self.repo / "README.md").write_text("# Theirs\n")
        note = dialog.check_disk()
        self.assertIn("Reloaded src/app.py", note)
        self.assertIn("README.md changed on disk", note)
        self.assertEqual(dialog.editor.toPlainText(), "mine # Demo\n")
        self.assertTrue(tab_texts(dialog)[1].endswith("!"))
        self.assertIn("changed on disk", dialog.file_label.text())
        self.assertFalse(dialog.save())
        self.assertEqual((self.repo / "README.md").read_text(), "# Theirs\n")
        self.assertTrue(dialog.open_path("src/app.py"))
        self.assertEqual(dialog.editor.toPlainText(), "print('agent')\n")
        self.assertFalse(dialog.editor.document().isModified())
        dialog.open_path("README.md")
        with patch.object(dialog, "_ask", return_value=W.QMessageBox.Discard):
            self.assertTrue(dialog.reload())
        self.assertEqual(dialog.editor.toPlainText(), "# Theirs\n")
        self.assertNotIn("!", tab_texts(dialog)[1])

    def test_switching_to_a_buffer_checks_its_file(self):
        dialog = self.dialog()
        dialog.open_path("src/app.py")
        dialog.open_path("README.md")
        (self.repo / "src/app.py").write_text("changed = True\n")
        dialog.file_tabs.setCurrentIndex(0)
        self.assertEqual(dialog.path, "src/app.py")
        self.assertEqual(dialog.editor.toPlainText(), "changed = True\n")

    def test_deleted_file_is_marked_and_save_recreates_it(self):
        dialog = self.dialog()
        self.edit(dialog, "README.md", "keep ")
        (self.repo / "README.md").unlink()
        dialog.check_disk()
        self.assertIn("deleted on disk", dialog.file_label.text())
        self.assertTrue(dialog.save())
        self.assertEqual((self.repo / "README.md").read_text(), "keep # Demo\n")
        dialog.open_path("src/app.py")
        (self.repo / "src/app.py").unlink()
        dialog.check_disk(close_missing=True)
        self.assertEqual(list(dialog.buffers), ["README.md"])
        self.assertEqual(dialog.path, "README.md")

    def test_keyboard_moves_between_open_files(self):
        dialog = self.dialog()
        for path in ("README.md", "src/app.py"):
            dialog.open_path(path)
        dialog.show()
        dialog.activateWindow()
        T.QTest.qWaitForWindowActive(dialog)
        dialog.editor.setFocus()
        T.QTest.keyClick(dialog.editor, C.Qt.Key_Tab, C.Qt.ControlModifier)
        self.assertEqual(dialog.path, "README.md")
        T.QTest.keyClick(dialog.editor, C.Qt.Key_PageDown, C.Qt.ControlModifier)
        self.assertEqual(dialog.path, "src/app.py")
        T.QTest.keyClick(dialog.editor, C.Qt.Key_1, C.Qt.AltModifier)
        self.assertEqual(dialog.path, "README.md")
        self.assertIs(dialog.focusWidget(), dialog.editor)
        T.QTest.keyClick(dialog.editor, C.Qt.Key_W, C.Qt.ControlModifier)
        self.assertEqual(list(dialog.buffers), ["src/app.py"])
        dialog.editor.insertPlainText("z")
        T.QTest.keyClick(dialog.editor, C.Qt.Key_S, C.Qt.ControlModifier | C.Qt.ShiftModifier)
        self.assertTrue((self.repo / "src/app.py").read_text().startswith("z"))
        dialog.hide()

    def test_buffer_limit_keeps_unsaved_files(self):
        for number in range(MAX_BUFFERS + 1):
            (self.repo / f"f{number}.txt").write_text(f"{number}\n")
        dialog = self.dialog()
        for number in range(MAX_BUFFERS):
            self.edit(dialog, f"f{number}.txt", "dirty ")
        self.assertFalse(dialog.open_path(f"f{MAX_BUFFERS}.txt"))
        self.assertIn("up to", dialog.message.text())
        dialog.buffers["f3.txt"].document.undo()
        self.assertTrue(dialog.open_path(f"f{MAX_BUFFERS}.txt"))
        self.assertNotIn("f3.txt", dialog.buffers)
        self.assertEqual(len(dialog.buffers), MAX_BUFFERS)
        for buffer in dialog.buffers.values():
            buffer.document.setModified(False)


if StudioDialog is not None:
    from tests.test_studio_agents import Project
else:  # pragma: no cover - PySide6 missing
    Project = Repo


@unittest.skipIf(StudioDialog is None, "PySide6 unavailable")
class DockTests(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from kazeni.mission_ui import application
        cls.app = application()

    def setUp(self):
        super().setUp()
        from kazeni import workspaces
        from kazeni.mission_ui import Window
        self.workspace = workspaces.create(self.mission, "Editor")["id"]
        workspaces.select(self.mission, self.workspace)
        self.win = Window(self.mission)
        self.win.timer.stop()
        self.addCleanup(close_window, self.win)
        self.dialog = StudioDialog(self.win, self.mission)
        self.win.studio = self.dialog
        self.addCleanup(self.dialog.deleteLater)

    def test_one_terminal_moves_between_tab_and_dock(self):
        dialog, terminal = self.dialog, self.dialog.terminal
        terminal.command.setText("make test")
        self.assertTrue(dialog.terminal_page.holds(terminal))
        self.assertTrue(dialog.dock.isHidden())
        dialog.open_path("hello")
        dialog.show()
        dialog.activateWindow()
        T.QTest.qWaitForWindowActive(dialog)
        T.QTest.keyClick(dialog, C.Qt.Key_J, C.Qt.ControlModifier)
        self.assertFalse(dialog.dock.isHidden())
        self.assertTrue(dialog.dock.host.holds(terminal))
        self.assertTrue(dialog.terminal_button.isChecked())
        self.assertTrue(dialog.editor.isVisible() and terminal.isVisible())
        self.assertEqual(dialog.tabs.currentIndex(), 0)
        self.assertEqual(len(dialog.findChildren(type(terminal))), 1)
        self.assertEqual(terminal.command.text(), "make test")
        sizes = dialog.editor_split.sizes()
        self.assertTrue(all(size > 0 for size in sizes), sizes)
        dialog.editor_split.setSizes([sizes[0] + 40, sizes[1] - 40])
        T.QTest.keyClick(dialog, C.Qt.Key_QuoteLeft, C.Qt.ControlModifier)
        self.assertTrue(dialog.terminal_page.holds(terminal))
        self.assertIs(dialog.tabs.currentWidget(), terminal)
        dialog.tabs.setCurrentIndex(0)
        self.assertTrue(dialog.dock.host.holds(terminal))
        sizes = dialog.editor_split.sizes()
        dialog.hide_terminal_dock()
        self.assertTrue(dialog.dock.isHidden())
        self.assertFalse(dialog.terminal_button.isChecked())
        dialog.tabs.setCurrentWidget(terminal)  # Mission Control's focus path
        self.assertIs(W.QTabWidget.currentWidget(dialog.tabs), dialog.terminal_page)
        self.assertTrue(dialog.terminal_page.holds(terminal))
        self.assertEqual(dialog.tabs.indexOf(terminal), dialog.tabs.indexOf(dialog.terminal_page))
        dialog.terminal_button.click()
        self.assertFalse(dialog.dock.isHidden())
        self.assertEqual(dialog.editor_split.sizes(), sizes)
        self.assertEqual(terminal.command.text(), "make test")
        dialog.reject()

    def test_dock_returns_focus_to_editor(self):
        dialog = self.dialog
        dialog.open_path("hello")
        dialog.show()
        dialog.activateWindow()
        T.QTest.qWaitForWindowActive(dialog)
        dialog.show_terminal_dock()
        button = dialog.terminal.new_button
        button.setFocus()
        self.assertIs(dialog.focusWidget(), button)
        T.QTest.keyClick(button, C.Qt.Key_Tab, C.Qt.ControlModifier)
        self.assertIs(dialog.focusWidget(), dialog.editor)
        self.assertEqual(dialog.tabs.currentIndex(), 0)
        button.setFocus()
        self.assertIs(dialog.focusWidget(), button)
        T.QTest.keyClick(button, C.Qt.Key_J, C.Qt.ControlModifier)
        self.assertTrue(dialog.dock.isHidden())
        self.assertIs(dialog.focusWidget(), dialog.editor)
        dialog.reject()

    def test_commit_review_asks_about_unsaved_files(self):
        dialog = self.dialog
        self.assertIn("hello", (dialog.open_path("hello") and dialog.path))
        dialog.editor.insertPlainText("draft ")
        with patch.object(dialog.git, "_review_commit") as review, \
                patch.object(dialog, "_ask", return_value=W.QMessageBox.Cancel):
            dialog.git.commit_button.setEnabled(True)
            self.assertEqual(dialog.git.commit_button.receivers(C.SIGNAL("clicked(bool)")), 1)
            dialog.git.commit_button.click()
            review.assert_not_called()
        self.assertTrue(dialog.editor.document().isModified())
        with patch.object(dialog.git, "_review_commit") as review, \
                patch.object(dialog, "_ask", return_value=W.QMessageBox.Save):
            dialog.git.commit_button.click()
            review.assert_called_once_with()
        self.assertEqual((self.repo / "hello").read_text(), "draft private greeting\n")

    def test_branch_switch_protects_background_drafts_and_refreshes_open_files(self):
        dialog = self.dialog
        dialog.open_path("hello")
        dialog.editor.insertPlainText("draft ")
        dialog.open_path("notes")
        with patch.object(W.QMessageBox, "exec", return_value=W.QMessageBox.Ok) as notice:
            self.assertFalse(dialog.git.before_switch())
            notice.assert_called_once()
        self.assertEqual(dialog.dirty_paths(), ["hello"])
        self.assertEqual(dialog.buffers["hello"].document.toPlainText(), "draft private greeting\n")
        self.assertTrue(dialog.save_all())
        self.assertTrue(dialog.git.before_switch())
        (self.repo / "notes").unlink()
        (self.repo / "hello").write_text("switched\n")
        dialog.git.switched.emit()
        self.assertEqual(list(dialog.buffers), ["hello"])
        self.assertEqual(dialog.editor.toPlainText(), "switched\n")

    def test_restores_every_open_file_with_its_cursor(self):
        dialog = self.dialog
        dialog.open_path("notes")
        cursor = dialog.editor.textCursor()
        cursor.setPosition(3)
        dialog.editor.setTextCursor(cursor)
        dialog.open_path("hello")
        dialog.reject()
        restored = StudioDialog(self.win, self.mission)
        self.addCleanup(restored.deleteLater)
        self.assertEqual(list(restored.buffers), ["notes", "hello"])
        self.assertEqual(restored.path, "hello")
        restored.file_tabs.setCurrentIndex(0)
        self.assertEqual(restored.editor.textCursor().position(), 3)
        restored.reject()


if __name__ == "__main__":
    unittest.main()
