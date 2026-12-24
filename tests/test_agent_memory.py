import json
import os
from pathlib import Path
import tempfile
import unittest

from kazeni.agent_memory import FILENAME, MemoryLibrary

try:
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtCore import Qt
    from kazeni.memory_editor import MemoryEditor
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    MemoryEditor = None


class AgentMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.state = root / "state"
        self.library = MemoryLibrary(self.repo, self.state)

    def test_project_private_crud_and_preview(self):
        saved = self.library.create("Build output", "Run make to build.", "Session 41")
        other = MemoryLibrary(self.repo.parent / "other", self.state)
        self.assertEqual(other.list(), [])
        reopened = MemoryLibrary(self.repo, self.state)
        self.assertEqual(reopened.list("MAKE"), [saved])
        self.assertEqual(reopened.list("session 41"), [saved])
        self.assertEqual(reopened.render([]), "")
        self.assertEqual(reopened.render([saved.id, saved.id]),
                         "Owner-selected project memory:\n\nBuild output\nRun make to build.")
        updated = reopened.update(saved.id, "Build", "Run make test.", expected=saved)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.library.delete(saved.id, expected=saved)
        path = self.state / self.library.project / FILENAME
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        reopened.delete(saved.id, expected=updated)
        self.assertEqual(self.library.list(), [])
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.library.render([saved.id])

    def test_credential_and_checkout_storage_rejected(self):
        for title, body, source in (
            ("Build", "sk-proj-" + "X" * 24, ""),
            ("Build", "make", "Authorization: Bearer mytoken"),
            ("API_KEY=example", "make", ""),
        ):
            with self.assertRaisesRegex(ValueError, "credential"):
                self.library.create(title, body, source)
        self.assertFalse(self.state.exists())
        with self.assertRaisesRegex(ValueError, "outside"):
            MemoryLibrary(self.repo, self.repo / "private").create("Build", "make")

    def test_pins_are_explicit_persistent_and_checkout_scoped(self):
        private = self.library.create("Draft", "A private note")
        pinned = self.library.create("Build", "make", pinned=True)
        reopened = MemoryLibrary(self.repo, self.state)
        self.assertEqual(reopened.defaults(), (pinned,))
        self.assertEqual(MemoryLibrary(self.repo.parent / "other", self.state).defaults(), ())
        updated = reopened.update(pinned.id, "Build", "make test", expected=pinned)
        self.assertTrue(updated.pinned)
        reopened.update(updated.id, updated.title, updated.text, expected=updated, pinned=False)
        self.assertEqual(self.library.defaults(), ())
        self.assertIn(private, self.library.list())

    def test_version_one_records_start_unpinned(self):
        saved = self.library.create("Old note", "Old text", "Old source")
        path = self.state / self.library.project / FILENAME
        path.write_text(json.dumps({"version": 1, "entries": [
            {"id": saved.id, "title": saved.title, "text": saved.text, "source": saved.source}
        ]}))
        self.assertEqual(self.library.list(), [saved])
        self.assertEqual(self.library.defaults(), ())
        updated = self.library.update(saved.id, saved.title, saved.text, expected=saved, pinned=True)
        self.assertEqual(self.library.defaults(), (updated,))
        self.assertEqual(json.loads(path.read_text())["version"], 2)

    def test_launch_review_detects_edited_and_deleted_memories(self):
        saved = self.library.create("Build", "make", pinned=True)
        entries, context = self.library.review([saved.id])
        self.assertEqual(entries, (saved,))
        self.assertEqual(self.library.render([saved.id], expected=entries), context)
        updated = self.library.update(saved.id, "Build", "make release", expected=saved)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.library.render([saved.id], expected=entries)
        self.library.delete(saved.id, expected=updated)
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.library.render([saved.id], expected=entries)

    def test_rejects_nonprivate_or_symlinked_file(self):
        self.library.create("Build", "make")
        file = self.state / self.library.project / FILENAME
        file.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.library.list()
        moved = file.with_name("elsewhere")
        file.rename(moved)
        os.symlink(moved, file)
        with self.assertRaises(OSError):
            self.library.list()

    @unittest.skipIf(MemoryEditor is None, "PySide6 is not installed")
    def test_picker_search_and_accepted_snapshot(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = application()
        first = self.library.create("Build", "make")
        self.library.create("Tests", "run unittest")
        dialog = MemoryEditor(self.library, selected_ids=[])
        self.assertEqual(dialog.preview.toPlainText(), "")
        dialog.entries.item(0).setCheckState(Qt.Checked)
        dialog.search.setText("unittest")
        self.assertEqual(dialog.entries.count(), 1)
        self.assertIn("Build\nmake", dialog.preview.toPlainText())
        approved_text = dialog.preview.toPlainText()
        self.library.update(first.id, "Build", "make release")
        dialog.use.click()
        self.assertEqual(dialog.selected_ids, (first.id,))
        self.assertEqual(dialog.selected_entries, (first,))
        self.assertEqual(dialog.context, approved_text)
        self.assertNotEqual(dialog.context, self.library.render([first.id]))
        dialog.deleteLater()
        app.processEvents()

    @unittest.skipIf(MemoryEditor is None, "PySide6 is not installed")
    def test_pinned_preselection_can_be_removed_for_one_launch(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = application()
        pinned = self.library.create("Build", "make", pinned=True)
        dialog = MemoryEditor(self.library, selected_ids=[pinned.id])
        item = dialog.entries.item(0)
        self.assertIn("Pinned", item.text())
        self.assertEqual(item.checkState(), Qt.Checked)
        item.setCheckState(Qt.Unchecked)
        dialog.use.click()
        self.assertEqual(dialog.selected_entries, ())
        self.assertEqual(dialog.context, "")
        self.assertEqual(self.library.defaults(), (pinned,))
        dialog.deleteLater()
        app.processEvents()

    @unittest.skipIf(MemoryEditor is None, "PySide6 is not installed")
    def test_summary_draft_saves_only_reviewed_text(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = application()
        dialog = MemoryEditor(self.library, draft="Agent summary", source="Studio session 42",
                              draft_title="Build findings")
        self.assertEqual(self.library.list(), [])

        def review():
            form = app.activeModalWidget()
            body = form.findChild(W.QPlainTextEdit)
            pin = form.findChild(W.QCheckBox)
            seen.update(draft=body.toPlainText(), pinned=pin.isChecked())
            body.setPlainText("Reviewed summary")
            form.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Save).click()

        seen = {}
        C.QTimer.singleShot(0, review)
        dialog.exec()
        self.assertEqual(seen, {"draft": "Agent summary", "pinned": False})
        saved, = self.library.list()
        self.assertEqual((saved.title, saved.text, saved.source),
                         ("Build findings", "Reviewed summary", "Studio session 42"))
        self.assertEqual(self.library.defaults(), ())
        dialog.deleteLater()
        app.processEvents()
