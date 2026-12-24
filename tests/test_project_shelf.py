"""Private project bookmarks and the explicit reopen flow."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni.project_shelf import FILENAME, ProjectShelf

try:
    from PySide6 import QtWidgets as W
    from kazeni.mission_ui import application
    from kazeni.project_shelf_panel import ProjectShelfDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    ProjectShelfDialog = None


class ProjectShelfTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = self.root / "state"
        self.shelf = ProjectShelf(self.state)
        self.project = self.checkout("project")

    def checkout(self, name):
        repo = self.root / name
        repo.mkdir()
        (repo / ".git").mkdir()
        return SimpleNamespace(repo=repo)

    def test_opt_in_and_forget_are_private_and_scoped(self):
        self.assertEqual(self.shelf.list(), [])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.shelf.remember(self.project), self.project.repo)
        reopened = ProjectShelf(self.state)
        self.assertEqual(reopened.list(), [self.project.repo])
        self.assertEqual(reopened.reopen(self.project.repo), self.project.repo)
        self.assertEqual(ProjectShelf(self.root / "other-state").list(), [])
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.state / FILENAME).stat().st_mode & 0o777, 0o600)
        reopened.forget(self.project.repo)
        reopened.forget(self.project.repo)
        self.assertEqual(self.shelf.list(), [])
        self.assertTrue((self.project.repo / ".git").is_dir())
        with self.assertRaises(LookupError):
            self.shelf.reopen(self.project.repo)

    def test_changed_checkout_can_be_forgotten_without_resolving_it(self):
        path = self.shelf.remember(self.project)
        self.project.repo.rename(self.root / "moved")
        replacement = self.checkout("replacement")
        path.symlink_to(replacement.repo, target_is_directory=True)
        with patch.object(Path, "resolve", side_effect=AssertionError("checkout access")):
            self.assertEqual(self.shelf.list(), [path])
        with self.assertRaisesRegex(ValueError, "saved checkout"):
            self.shelf.reopen(path)
        path.unlink()
        self.checkout("project")
        with self.assertRaisesRegex(ValueError, "saved checkout"):
            self.shelf.reopen(path)
        self.shelf.forget(path)
        self.assertEqual(self.shelf.list(), [])

    def test_concurrent_updates_keep_both_projects(self):
        another = self.checkout("other")
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.shelf.remember, [self.project, another]))
        self.assertEqual(self.shelf.list(), [another.repo, self.project.repo])

    def test_refuses_shelf_in_checkout_and_links_in_private_state(self):
        inside = ProjectShelf(self.project.repo / "state")
        with self.assertRaisesRegex(ValueError, "outside the project checkout"):
            inside.remember(self.project)
        self.assertFalse(inside.directory.exists())
        external = self.root / "external"
        external.mkdir(mode=0o700)
        self.state.symlink_to(external, target_is_directory=True)
        with self.assertRaises(OSError):
            self.shelf.remember(self.project)
        self.assertFalse(list(external.iterdir()))
        self.state.unlink()
        self.state.mkdir(mode=0o700)
        outside = external / FILENAME
        outside.write_text("{}")
        outside.chmod(0o600)
        (self.state / FILENAME).symlink_to(outside)
        with self.assertRaises(OSError):
            self.shelf.remember(self.project)
        self.assertEqual(outside.read_text(), "{}")


@unittest.skipIf(ProjectShelfDialog is None, "Install PySide6 to run the project shelf dialog tests")
class ProjectShelfDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.repo = root / "trusted-project"
        self.repo.mkdir()
        (self.repo / ".git").mkdir()
        self.shelf = ProjectShelf(root / "state")

    def dialog(self, current=None):
        dialog = ProjectShelfDialog(self.shelf, current=current)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog

    def test_remember_reopen_and_forget_require_explicit_actions(self):
        first = self.dialog(SimpleNamespace(repo=self.repo))
        self.assertEqual(first.projects.count(), 0)
        first.remember_button.click()
        self.assertEqual(first.projects.count(), 1)
        self.assertIsNone(first.selected_project)
        reopened = self.dialog()
        self.assertIsNone(reopened.selected_project)
        self.assertFalse(reopened.open_button.isEnabled())
        reopened.projects.setCurrentRow(0)
        self.assertIsNone(reopened.selected_project)
        reopened.open_button.click()
        self.assertEqual(reopened.selected_project, self.repo)

        forget = self.dialog()
        forget.projects.setCurrentRow(0)
        forget.forget_button.click()
        self.assertIsNone(forget.selected_project)
        self.assertEqual(forget.projects.count(), 0)
        self.assertTrue(self.repo.is_dir())

    def test_browse_does_not_save_checkout(self):
        dialog = self.dialog()
        with patch.object(W.QFileDialog, "getExistingDirectory", return_value=str(self.repo)):
            dialog._browse()
        self.assertEqual(dialog.selected_project, self.repo)
        self.assertEqual(self.shelf.list(), [])
