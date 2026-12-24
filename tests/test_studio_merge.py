"""Three-way merge of an agent export onto an advanced clean checkout, against real local Git."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kazeni.controller import git_env, record
from kazeni.mission import Mission
from kazeni.studio_patch import PatchError as PatchErrorBase
from kazeni import studio_merge
from kazeni.studio_merge import (
    MergeError, apply_merge, choose, final_changes, final_diff, merge_text, prepare_merge,
)


class MergeTextTests(unittest.TestCase):
    def test_separate_changes_merge_and_overlaps_conflict(self):
        self.assertEqual(merge_text("a\nb\nc\nd\ne\n", "A\nb\nc\nd\ne\n", "a\nb\nc\nd\nE\n"),
                         ["A\nb\nc\nd\nE\n"])
        self.assertEqual(merge_text("a\nb\nc\n", "a\nX\nc\n", "a\nY\nc\n"),
                         ["a\n", ("b\n", "X\n", "Y\n", 1), "c\n"])
        # Identical changes on both sides are not a conflict.
        self.assertEqual(merge_text("a\nb\n", "a\nB\n", "a\nB\n"), ["a\nB\n"])

    def test_shared_lines_are_trimmed_from_conflicts(self):
        parts = merge_text("1\n2\n3\n", "1\nx\nsame\ncur\n3\n", "1\nx\nsame\ninc\n3\n")
        self.assertEqual(parts, ["1\nx\nsame\n", ("2\n", "cur\n", "inc\n", 3), "3\n"])

    def test_line_ends_and_missing_final_newline_are_exact(self):
        self.assertEqual(merge_text("a\r\nm\r\nb\r\n", "a\r\nm\r\nB\r\n", "A\r\nm\r\nb\r\n"),
                         ["A\r\nm\r\nB\r\n"])
        # Changes to adjacent lines conflict, as in Git.
        self.assertEqual(merge_text("a\nb\n", "a\nB\n", "A\nb\n"), [("a\nb\n", "a\nB\n", "A\nb\n", 0)])
        self.assertEqual(merge_text("a\nb", "a\nb\n", "a\nb"), ["a\nb\n"])
        self.assertEqual(merge_text("a\n", "a\nx", "a\ny"), ["a\n", ("", "x", "y", 1)])
        # U+2028 is not a line break for merging.
        self.assertEqual(merge_text("a\u2028b\n", "a\u2028B\n", "a\u2028C\n"),
                         [("a\u2028b\n", "a\u2028B\n", "a\u2028C\n", 0)])

    def test_large_changed_region_is_refused(self):
        with patch.object(studio_merge, "MAX_MERGE_LINES", 3):
            with self.assertRaisesRegex(MergeError, "longer than 3 lines"):
                merge_text("", "1\n2\n3\n4\n", "5\n6\n7\n8\n")
            # Long files with a small changed region still merge.
            shared = "".join(f"{n}\n" for n in range(50))
            self.assertEqual(merge_text(shared + "a\n", shared + "b\n", shared + "a\n"), [shared + "b\n"])


class MergeRepo(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "host"
        self.repo.mkdir()
        self.git("init", "--quiet", "-b", "main")
        self.write({"notes.txt": "one\ntwo\nthree\nfour\nfive\nsix\nseven\n",
                    "other.txt": "Other\n", "remove.txt": "Remove me\n", "keep.txt": "Keep\n",
                    ".gitignore": "ignored\n"})
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.rev()
        self.mission = Mission(self.repo, state_dir=self.root / "state")
        self.task = "b" * 24
        self.task_dir = self.mission._owner.tasks / self.task
        self.task_dir.mkdir()
        self.status = dict(id=self.task, commit=self.base, mode="coding", state="closed", outcome="success")
        record(self.task_dir, self.status)
        self.artifact = self.task_dir / "report.patch"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=t",
                                        "-c", "user.email=t@example.invalid", *args], env=git_env())

    def rev(self):
        return self.git("rev-parse", "HEAD").strip().decode()

    def write(self, files):
        for name, data in files.items():
            path = self.repo / name
            if data is None or path.is_symlink():
                path.unlink()
            if data is None:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.encode() if isinstance(data, str) else data)

    def export(self, files):
        """Record the agent's patch against the session commit, then restore the base."""
        self.write(files)
        self.git("add", "-f", "-A")
        exported = self.git("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv",
                            "--no-color", "--no-renames")
        self.artifact.write_bytes(exported)
        self.git("reset", "-q", "--hard", "HEAD")
        return exported

    def advance(self, files, message="owner work"):
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.rev()

    def read(self, name):
        return (self.repo / name).read_bytes()

    def snapshot(self):
        return self.rev(), (self.repo / ".git/index").read_bytes(), self.git("for-each-ref")


class StudioMergeTests(MergeRepo):
    def test_separate_changes_merge_without_conflicts_and_keep_head_and_index(self):
        self.export({"notes.txt": "ONE\ntwo\nthree\nfour\nfive\nsix\nseven\n", "added.txt": "New\n",
                     "remove.txt": None})
        self.advance({"notes.txt": "one\ntwo\nthree\nfour\nfive\nsix\nSEVEN\n", "keep.txt": "Kept by owner\n"})
        before = self.snapshot()
        plan = prepare_merge(self.mission, self.task)
        self.assertTrue(plan.contains_base)
        self.assertEqual(plan.branch, "main")
        self.assertEqual({item.path: item.status for item in plan.files},
                         {"notes.txt": "merged", "added.txt": "incoming", "remove.txt": "incoming"})
        self.assertEqual(plan.conflicts, ())
        diff = final_diff(plan)
        self.assertIn("-one\n+ONE\n", diff)
        self.assertIn("new file mode 100644\n", diff)
        self.assertIn("deleted file mode 100644\n", diff)
        apply_merge(self.mission, plan)
        self.assertEqual(self.read("notes.txt"), b"ONE\ntwo\nthree\nfour\nfive\nsix\nSEVEN\n")
        self.assertEqual(self.read("added.txt"), b"New\n")
        self.assertFalse((self.repo / "remove.txt").exists())
        self.assertEqual(self.read("keep.txt"), b"Kept by owner\n")
        self.assertEqual(self.snapshot(), before)

    def test_each_resolution_writes_the_exact_text(self):
        self.export({"notes.txt": "one\nagent\nthree\nfour\nfive\nsix\nseven\n"})
        self.advance({"notes.txt": "one\nowner\nthree\nfour\nfive\nsix\nseven\n"})
        plan = prepare_merge(self.mission, self.task)
        (conflict,) = plan.conflicts
        self.assertEqual((conflict.base, conflict.current, conflict.incoming, conflict.line),
                         ("two\n", "owner\n", "agent\n", 2))
        with self.assertRaisesRegex(MergeError, "Resolve every conflict"):
            apply_merge(self.mission, plan, {})
        expected = {"current": None, "incoming": "agent\n", "both": "owner\nagent\n", "edited": "mine\n"}
        for choice, text in expected.items():
            resolution = choose(conflict, choice, "mine" if choice == "edited" else None)
            changes = final_changes(plan, {conflict.key: resolution})
            if text is None:
                self.assertEqual(changes, [])
                continue
            self.assertEqual(changes[0].after, f"one\n{text}three\nfour\nfive\nsix\nseven\n".encode())
        resolutions = {conflict.key: choose(conflict, "edited", "combined")}
        self.assertIn("-owner\n+combined\n", final_diff(plan, resolutions))
        with self.assertRaisesRegex(MergeError, "nothing to apply"):
            apply_merge(self.mission, plan, {conflict.key: choose(conflict, "current")})
        apply_merge(self.mission, plan, resolutions)
        self.assertEqual(self.read("notes.txt"), b"one\ncombined\nthree\nfour\nfive\nsix\nseven\n")
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_delete_and_modify_conflicts_cover_the_whole_file(self):
        self.export({"remove.txt": "Agent edit\n", "other.txt": None})
        self.advance({"remove.txt": None, "other.txt": "Owner edit\n"})
        plan = prepare_merge(self.mission, self.task)
        found = {conflict.path: conflict for conflict in plan.conflicts}
        deleted_at_head, deleted_by_agent = found["remove.txt"], found["other.txt"]
        self.assertTrue(deleted_at_head.whole_file and deleted_at_head.current is None)
        self.assertTrue(deleted_by_agent.whole_file and deleted_by_agent.incoming is None)
        with self.assertRaises(MergeError):
            choose(deleted_at_head, "both")
        resolutions = {deleted_at_head.key: choose(deleted_at_head, "incoming"),
                       deleted_by_agent.key: choose(deleted_by_agent, "incoming")}
        apply_merge(self.mission, plan, resolutions)
        self.assertEqual(self.read("remove.txt"), b"Agent edit\n")
        self.assertFalse((self.repo / "other.txt").exists())

    def test_added_on_both_sides_and_changes_already_in_head(self):
        self.export({"shared.txt": "first\nagent\n", "keep.txt": "Kept by agent\n"})
        self.advance({"shared.txt": "first\nowner\n", "keep.txt": "Kept by agent\n"})
        plan = prepare_merge(self.mission, self.task)
        statuses = {item.path: item.status for item in plan.files}
        self.assertEqual(statuses, {"shared.txt": "conflict", "keep.txt": "present"})
        (conflict,) = plan.conflicts
        self.assertEqual(conflict.base, "")  # Added on both sides: no common base text.
        self.assertEqual((conflict.current, conflict.incoming), ("owner\n", "agent\n"))
        resolutions = {conflict.key: choose(conflict, "both")}
        self.assertEqual([c.path for c in final_changes(plan, resolutions)], ["shared.txt"])
        apply_merge(self.mission, plan, resolutions)
        self.assertEqual(self.read("shared.txt"), b"first\nowner\nagent\n")

    def test_head_that_already_contains_everything_is_unchanged(self):
        self.export({"other.txt": "Changed\n"})
        self.advance({"other.txt": "Changed\n"})
        plan = prepare_merge(self.mission, self.task)
        self.assertTrue(plan.unchanged)
        self.assertEqual(final_changes(plan), [])

    def test_edited_text_without_final_newline_keeps_following_lines_separate(self):
        self.export({"notes.txt": "one\nagent\nthree\nfour\nfive\nsix\nseven\n"})
        self.advance({"notes.txt": "one\nowner\nthree\nfour\nfive\nsix\nseven\n"})
        plan = prepare_merge(self.mission, self.task)
        (conflict,) = plan.conflicts
        (change,) = final_changes(plan, {conflict.key: choose(conflict, "edited", "joined")})
        self.assertTrue(change.after.startswith(b"one\njoined\nthree\n"))

    def test_checkout_and_export_are_revalidated_before_writing(self):
        self.export({"notes.txt": "ONE\ntwo\nthree\nfour\nfive\nsix\nseven\n"})
        self.advance({"keep.txt": "Owner\n"})
        plan = prepare_merge(self.mission, self.task)
        cases = [
            ("local edits", lambda: self.write({"keep.txt": "Unsaved\n"}),
             lambda: self.git("checkout", "-q", "--", "keep.txt")),
            ("untracked", lambda: self.write({"draft.txt": "Draft\n"}),
             lambda: (self.repo / "draft.txt").unlink()),
            ("staged", lambda: (self.write({"keep.txt": "Staged\n"}), self.git("add", "keep.txt")),
             lambda: self.git("reset", "-q", "--hard", "HEAD")),
        ]
        for message, damage, repair in cases:
            with self.subTest(message):
                damage()
                with self.assertRaisesRegex(PatchErrorBase, message):
                    apply_merge(self.mission, plan)
                repair()
        original = self.artifact.read_bytes()
        self.artifact.write_bytes(original.replace(b"ONE", b"UNEXPECTED"))
        with self.assertRaisesRegex(MergeError, "changed"):
            apply_merge(self.mission, plan)
        self.artifact.write_bytes(original)
        head = self.rev()
        self.advance({"keep.txt": "Moved\n"})
        with self.assertRaisesRegex(MergeError, "HEAD changed"):
            apply_merge(self.mission, plan)
        self.git("reset", "-q", "--hard", head)
        self.git("checkout", "-q", "-b", "other")
        with self.assertRaisesRegex(MergeError, "branch changed"):
            apply_merge(self.mission, plan)
        self.git("checkout", "-q", "main")
        self.assertEqual(self.read("notes.txt"), b"one\ntwo\nthree\nfour\nfive\nsix\nseven\n")
        apply_merge(self.mission, plan)
        self.assertTrue(self.read("notes.txt").startswith(b"ONE\n"))

    def test_file_changed_after_the_clean_check_is_not_overwritten(self):
        self.export({"notes.txt": "ONE\ntwo\nthree\nfour\nfive\nsix\nseven\n"})
        self.advance({"keep.txt": "Owner\n"})
        plan = prepare_merge(self.mission, self.task)
        real = studio_merge._gather

        def racing(*args):
            result = real(*args)
            self.write({"notes.txt": "Raced\n"})
            return result

        with patch.object(studio_merge, "_gather", racing):
            with self.assertRaisesRegex(PatchErrorBase, "changed"):
                apply_merge(self.mission, plan)
        self.assertEqual(self.read("notes.txt"), b"Raced\n")

    def test_git_operations_index_flags_and_path_structure_are_refused(self):
        self.export({"other.txt": "Agent\n", "folder/new.txt": "New\n"})
        self.advance({"keep.txt": "Owner\n"})
        (self.repo / ".git/MERGE_HEAD").write_text(self.base)
        with self.assertRaisesRegex(PatchErrorBase, "operation"):
            prepare_merge(self.mission, self.task)
        (self.repo / ".git/MERGE_HEAD").unlink()
        self.git("update-index", "--skip-worktree", "keep.txt")
        with self.assertRaisesRegex(PatchErrorBase, "excluded"):
            prepare_merge(self.mission, self.task)
        self.git("update-index", "--no-skip-worktree", "keep.txt")
        self.advance({"folder": "A file where the agent made a folder\n"})
        with self.assertRaisesRegex(MergeError, "folder"):
            prepare_merge(self.mission, self.task)

    def test_symlink_at_head_and_size_limits_are_refused(self):
        self.export({"other.txt": "Agent\n"})
        (self.repo / "other.txt").unlink()
        (self.repo / "other.txt").symlink_to("keep.txt")
        self.git("add", "-A")
        self.git("commit", "-qm", "link")
        with self.assertRaisesRegex(MergeError, "link or special"):
            prepare_merge(self.mission, self.task)
        self.advance({"other.txt": "Owner\n"})
        with patch.object(studio_merge, "MAX_FILE_BYTES", 4):
            with self.assertRaisesRegex(MergeError, "size limit"):
                prepare_merge(self.mission, self.task)
        with patch.object(studio_merge, "MAX_CONFLICTS", 0):
            with self.assertRaisesRegex(MergeError, "more than 0 conflicts"):
                prepare_merge(self.mission, self.task)

    def test_repository_configuration_and_hooks_are_not_used(self):
        self.export({"notes.txt": "ONE\ntwo\nthree\nfour\nfive\nsix\nseven\n"})
        self.advance({"keep.txt": "Owner\n"})
        marker = self.root / "executed"
        program = self.root / "driver"
        program.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
        program.chmod(0o755)
        (self.repo / ".git/info/attributes").write_text("*.txt filter=external merge=external\n")
        for key in ("filter.external.clean", "filter.external.smudge", "filter.external.process",
                    "merge.external.driver", "core.fsmonitor"):
            self.git("config", key, str(program))
        hooks = self.root / "hooks"
        hooks.mkdir()
        self.git("config", "core.hooksPath", str(hooks))
        for name in ("post-index-change", "post-merge", "post-checkout"):
            (hooks / name).symlink_to(program)
        # Local status settings must not hide untracked files from the clean check.
        self.git("config", "status.showUntrackedFiles", "no")
        (self.repo / "draft.txt").write_text("Draft\n")
        with self.assertRaisesRegex(MergeError, "untracked"):
            prepare_merge(self.mission, self.task)
        (self.repo / "draft.txt").unlink()
        plan = prepare_merge(self.mission, self.task)
        apply_merge(self.mission, plan)
        self.assertFalse(marker.exists())
        self.assertTrue(self.read("notes.txt").startswith(b"ONE\n"))

    def test_diverged_head_is_reported(self):
        self.export({"other.txt": "Agent\n"})
        self.git("checkout", "-q", "--orphan", "fresh")
        self.git("rm", "-rqf", ".")
        self.write({"other.txt": "Fresh\n"})
        self.git("add", "-A")
        self.git("commit", "-qm", "unrelated")
        plan = prepare_merge(self.mission, self.task)
        self.assertFalse(plan.contains_base)
        self.assertEqual(plan.branch, "fresh")

try:
    from PySide6 import QtCore as C, QtTest as T, QtWidgets as W
    from kazeni.studio_merge_dialog import MergeDialog, review_merge
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    MergeDialog = None


@unittest.skipIf(MergeDialog is None, "PySide6 is not installed")
class StudioMergeDialogTests(MergeRepo):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def conflicting(self):
        self.export({"notes.txt": "one\nagent\nthree\nfour\nfive\nsix\nseven\n",
                     "other.txt": "Agent other\n", "added.txt": "Added\n"})
        self.advance({"notes.txt": "one\nowner\nthree\nfour\nfive\nsix\nseven\n",
                      "other.txt": "Owner other\n"})

    def click(self, button):
        T.QTest.mouseClick(button, C.Qt.LeftButton)

    def test_cancel_writes_nothing(self):
        self.conflicting()
        before = (self.snapshot(), self.read("notes.txt"))

        def cancel(dialog):
            self.assertFalse(dialog.review_button.isEnabled())
            self.assertFalse(dialog.apply_button.isVisible() and dialog.apply_button.isEnabled())
            self.assertTrue(dialog.cancel_button.isDefault())
            dialog.reject()
            return dialog.result()

        with patch.object(MergeDialog, "exec", cancel):
            self.assertFalse(review_merge(None, self.mission, self.task))
        self.assertEqual((self.snapshot(), self.read("notes.txt")), before)
        self.assertFalse((self.repo / "added.txt").exists())

    def test_resolve_each_conflict_review_exact_diff_then_apply(self):
        self.conflicting()

        def resolve(dialog):
            self.assertEqual(dialog.remaining(), 2)
            self.assertEqual(dialog.current_conflict.path, "notes.txt")
            self.assertEqual(dialog.current_view.toPlainText(), "owner\n")
            self.assertEqual(dialog.incoming_view.toPlainText(), "agent\n")
            self.assertTrue(dialog.current_view.isReadOnly() and dialog.incoming_view.isReadOnly())
            self.click(dialog.use_incoming)
            self.assertEqual(dialog.editor.toPlainText(), "agent\n")
            dialog.editor.setPlainText("agent and owner\n")  # The owner edits the incoming text.
            self.assertEqual(dialog.resolutions()[("notes.txt", 1)].choice, "edited")
            self.assertFalse(dialog.review_button.isEnabled())
            dialog.step_conflict(1)
            self.assertEqual(dialog.current_conflict.path, "other.txt")
            self.click(dialog.use_current)
            self.assertTrue(dialog.review_button.isEnabled())
            self.click(dialog.review_button)
            diff = dialog.diff.toPlainText()
            self.assertIn("-owner\n+agent and owner\n", diff)
            self.assertIn("+++ b/added.txt", diff)
            self.assertNotIn("other.txt", diff)
            self.assertTrue(dialog.diff.isReadOnly())
            self.assertEqual(self.read("notes.txt"), b"one\nowner\nthree\nfour\nfive\nsix\nseven\n")
            self.click(dialog.apply_button)
            return dialog.result()

        with patch.object(MergeDialog, "exec", resolve):
            self.assertTrue(review_merge(None, self.mission, self.task))
        self.assertEqual(self.read("notes.txt"), b"one\nagent and owner\nthree\nfour\nfive\nsix\nseven\n")
        self.assertEqual(self.read("other.txt"), b"Owner other\n")
        self.assertEqual(self.read("added.txt"), b"Added\n")
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_failed_revalidation_keeps_the_dialog_open(self):
        self.conflicting()
        warnings = []

        def resolve(dialog):
            for conflict in dialog.conflicts:
                dialog.show_conflict(conflict)
                self.click(dialog.use_incoming)
            self.click(dialog.review_button)
            self.write({"keep.txt": "Unsaved\n"})
            self.click(dialog.apply_button)
            self.assertEqual(dialog.result(), 0)
            self.assertEqual(dialog.pages.currentIndex(), 1)
            self.git("checkout", "-q", "--", "keep.txt")
            self.click(dialog.apply_button)
            return dialog.result()

        with patch("kazeni.studio_merge_dialog._warn", lambda *args: warnings.append(str(args[2]))):
            with patch.object(MergeDialog, "exec", resolve):
                self.assertTrue(review_merge(None, self.mission, self.task))
        self.assertEqual(len(warnings), 1)
        self.assertIn("local edits", warnings[0])
        self.assertEqual(self.read("other.txt"), b"Agent other\n")

    def test_control_characters_are_escaped_and_not_editable(self):
        self.export({"notes.txt": "one\nagent\u202e\nthree\nfour\nfive\nsix\nseven\n"})
        self.advance({"notes.txt": "one\nowner\r\nthree\nfour\nfive\nsix\nseven\n"})
        plan = studio_merge.prepare_merge(self.mission, self.task)
        dialog = MergeDialog(None, plan)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.current_view.toPlainText(), "owner\\r\n")
        self.assertEqual(dialog.incoming_view.toPlainText(), "agent\\u202e\n")
        self.assertTrue(dialog.editor.isReadOnly())
        self.click(dialog.use_current)
        self.click(dialog.review_button)
        self.assertFalse(dialog.apply_button.isEnabled())  # Current changes nothing.
        self.click(dialog.back_button)
        self.click(dialog.use_incoming)
        self.assertEqual(dialog.resolutions()[("notes.txt", 1)].text, "agent\u202e\n")
        self.click(dialog.review_button)
        self.assertIn("+agent\\u202e", dialog.diff.toPlainText())
        self.assertIn("-owner\\r", dialog.diff.toPlainText())

    def test_nothing_to_merge_is_reported_without_a_dialog(self):
        self.export({"other.txt": "Changed\n"})
        self.advance({"other.txt": "Changed\n"})
        shown = []
        with patch("kazeni.studio_merge_dialog._inform", lambda *args: shown.append(args[1])), \
                patch.object(MergeDialog, "exec", side_effect=AssertionError("no dialog")):
            self.assertFalse(review_merge(None, self.mission, self.task))
        self.assertEqual(shown, ["Nothing to merge"])


if __name__ == "__main__":
    unittest.main()
