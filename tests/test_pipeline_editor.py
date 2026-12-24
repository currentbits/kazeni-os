"""Working-tree workflow drafts and the offscreen visual pipeline editor."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

try:
    import yaml  # noqa: F401
    from kazeni import editor_store as store
    from kazeni.workflow import parse
except ModuleNotFoundError as exc:
    if exc.name != "yaml":
        raise
    store = None

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from kazeni.mission_ui import application
    from kazeni.pipeline_editor import Editor
except ModuleNotFoundError as exc:
    if exc.name not in ("PySide6", "yaml"):
        raise
    Editor = None

VERIFY = """version: 1
name: Checks
triggers: [manual]
# keep this comment when editing as text
jobs:
  build:
    runs_on: linux-x64
    steps:
      - name: Build
        run: echo build
  test:
    runs_on: linux-x64
    needs: [build]
    matrix:
      module: [one, two]
    steps:
      - name: "Test ${{ matrix.module }}"
        run: |
          echo ${{ matrix.module }}
          echo done
    artifacts:
      - name: "${{ matrix.module }}.txt"
        path: out.txt
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           *args], check=True, capture_output=True).stdout


class Repo:
    def make(self, commit=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.flows = self.repo / ".kazeni/workflows"
        self.flows.mkdir(parents=True)
        (self.flows / "verify.yml").write_text(VERIFY)
        git(self.repo, "init", "-q")
        if commit:
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-qm", "init")
        return store.WorkflowStore(self.repo)


@unittest.skipIf(store is None, "Install PyYAML to run the editor model tests")
class StoreTests(Repo, unittest.TestCase):
    def test_read_save_round_trip_and_conflict(self):
        drafts = self.make()
        text, stamp = drafts.read("verify.yml")
        self.assertEqual(text, VERIFY)
        stamp2 = drafts.save("verify.yml", text + "\n", stamp)
        self.assertNotEqual(stamp, stamp2)
        (self.flows / "verify.yml").write_text(VERIFY.replace("Checks", "Edited elsewhere"))
        with self.assertRaises(store.Conflict):
            drafts.save("verify.yml", text, stamp2)
        self.assertIn("Edited elsewhere", (self.flows / "verify.yml").read_text())
        with self.assertRaises(store.Conflict):
            drafts.save("verify.yml", text, None)   # creating over an existing file
        self.assertEqual([p.name for p in self.flows.iterdir() if p.name.startswith(".")], [])

    def test_new_file_creates_directories_and_keeps_mode(self):
        drafts = self.make()
        os.chmod(self.flows / "verify.yml", 0o755)
        _, stamp = drafts.read("verify.yml")
        drafts.save("verify.yml", VERIFY, stamp)
        self.assertEqual((self.flows / "verify.yml").stat().st_mode & 0o777, 0o755)
        (self.flows / "verify.yml").unlink()
        self.flows.rmdir()
        (self.repo / ".kazeni").rmdir()
        self.assertEqual(drafts.list(), [])
        drafts.save("new.yaml", "version: 1\n", None)
        self.assertEqual(drafts.list(), ["new.yaml"])

    def test_refuses_traversal_links_and_special_files(self):
        drafts = self.make()
        for name in ("../x.yml", "a/b.yml", ".hidden.yml", "x.txt", "", "x.yml\n"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                drafts.save(name, "version: 1\n", None)
        outside = self.repo / "outside.yml"
        outside.write_text("secret")
        (self.flows / "link.yml").symlink_to(outside)
        self.assertNotIn("link.yml", drafts.list())
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            drafts.read("link.yml")
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            drafts.save("link.yml", "version: 1\n", None)
        self.assertEqual(outside.read_text(), "secret")
        os.mkfifo(self.flows / "pipe.yml")
        with self.assertRaisesRegex(ValueError, "regular file"):
            drafts.read("pipe.yml")
        (self.flows / "big.yml").write_bytes(b"#" * (store.workflow.MAX_WORKFLOW_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "limit"):
            drafts.read("big.yml")

    def test_refuses_linked_workflow_directory(self):
        drafts = self.make()
        elsewhere = tempfile.TemporaryDirectory()
        self.addCleanup(elsewhere.cleanup)
        os.rename(self.flows, Path(elsewhere.name) / "workflows")
        self.flows.symlink_to(Path(elsewhere.name) / "workflows")
        with self.assertRaisesRegex(ValueError, "real directory"):
            drafts.list()
        with self.assertRaisesRegex(ValueError, "real directory"):
            drafts.save("verify.yml", "x: 1\n", None)

    def test_committed_reports_head_content(self):
        drafts = self.make()
        commit, blob = drafts.committed("verify.yml")
        self.assertEqual(len(commit), 40)
        self.assertEqual(blob.decode(), VERIFY)
        self.assertEqual(drafts.committed("missing.yml")[1], None)
        self.assertEqual(self.make(commit=False).committed("verify.yml"), (None, None))

    def test_graph_edits_preserve_advanced_fields_and_validate(self):
        document = store.load_document(VERIFY)
        store.rename_job(document, "build", "compile")
        self.assertEqual(document["jobs"]["test"]["needs"], ["compile"])
        with self.assertRaises(ValueError):
            store.rename_job(document, "compile", "test")
        with self.assertRaises(ValueError):
            store.rename_job(document, "compile", "bad id")
        with self.assertRaisesRegex(ValueError, "cycle"):
            store.toggle_need(document, "compile", "test")
        added = store.add_job(document, after="test")
        self.assertEqual(document["jobs"][added]["needs"], ["test"])
        text = store.dump_document(document)
        plan = parse(text.encode())
        self.assertEqual(list(plan["jobs"]), ["compile", "test-1", "test-2", added])
        self.assertEqual(plan["jobs"]["test-2"]["steps"][0]["run"], "echo two\necho done\n")
        self.assertEqual(plan["jobs"]["test-1"]["artifacts"], [{"name": "one.txt", "path": "out.txt"}])
        self.assertIn("triggers: [manual]", text)
        store.remove_job(document, "test")
        self.assertNotIn("needs", document["jobs"][added])
        self.assertTrue(store.validate(store.dump_document(document))[0])
        ok, message, _ = store.validate("version: 1\nname: x\ntriggers: [manual]\njobs: {}\n")
        self.assertFalse(ok)
        self.assertIn("jobs", message)

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_edits_preserve_services_and_the_review_shows_them(self):
        from kazeni.ci_panel import describe
        services = """    services:
      db:
        image: postgres:17
        env: {POSTGRES_PASSWORD: hunter22, POSTGRES_DB: shop}
        ports: ["5433:5432"]
        health: {command: pg_isready, retries: 5}
"""
        document = store.load_document(VERIFY.replace("  build:\n", "  build:\n" + services, 1))
        store.rename_job(document, "build", "compile")
        text = store.dump_document(document)
        flow = parse(text.encode())
        self.assertEqual(flow["jobs"]["compile"]["services"]["db"]["ports"], [[5433, 5432]])
        shown = describe(dict(workflow=flow, commit="c" * 40))
        for line in ("Service  db  ·  docker.io/library/postgres:17", "localhost:5433 → 5432", "pg_isready",
                     "POSTGRES_DB='shop'", "5 attempts"):
            self.assertIn(line, shown)
        self.assertNotIn("hunter22", shown)

    def test_renaming_a_producer_updates_job_inputs(self):
        document = store.load_document(VERIFY)
        added = store.add_job(document, after="test")
        document["jobs"][added]["inputs"] = [dict(job="test-1", name="one.txt", path="in/one"), "draft",
                                             dict(job="test-1x", name="a", path="b")]
        store.rename_job(document, "test", "check")
        self.assertEqual([entry["job"] for entry in document["jobs"][added]["inputs"] if entry != "draft"],
                         ["check-1", "test-1x"])
        document["jobs"][added]["inputs"] = [{"job": "check-${{ matrix.index }}"}, {"job": "checked-${{ matrix.index }}"}]
        store.rename_job(document, "check", "verify")
        self.assertEqual([entry["job"] for entry in document["jobs"][added]["inputs"]],
                         ["verify-${{ matrix.index }}", "checked-${{ matrix.index }}"])
        store.rename_job(document, "verify", "check")
        other = "check-extra-${{ matrix.index }}"
        document["jobs"][added]["inputs"] = [{"job": job} for job in (other, "check-1", "check-${{\tmatrix.index }}")]
        store.rename_job(document, "check", "verify")
        self.assertEqual([entry["job"] for entry in document["jobs"][added]["inputs"]],
                         [other, "verify-1", "verify-${{\tmatrix.index }}"])
        store.rename_job(document, "verify", "check")
        del document["jobs"][added]["inputs"]
        self.assertTrue(store.validate(store.dump_document(document))[0])

    def test_layers_tolerate_cycles_and_unknown_needs(self):
        jobs = {"a": {"needs": ["b"]}, "b": {"needs": ["a"]}, "c": {"needs": ["missing", "a"]}, "d": {}}
        place, cyclic = store.layers(jobs)
        self.assertEqual(cyclic, {"a", "b"})
        self.assertEqual(set(place), set(jobs))
        self.assertEqual(store.layers({"x": {}, "y": {"needs": ["x"]}})[0], {"x": (0, 0), "y": (1, 0)})

    def test_loader_rejects_aliases_like_the_parser(self):
        with self.assertRaises(ValueError):
            store.load_document("a: &x 1\nb: *x\n")
        with self.assertRaises(ValueError):
            store.load_document("- 1\n")


@unittest.skipIf(Editor is None or store is None, "Install PySide6 and PyYAML to run the editor window tests")
class EditorTests(Repo, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def editor(self, name="verify.yml"):
        dialog = Editor(None, self.repo, name)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(lambda: setattr(dialog, "saved_text", dialog.text))
        dialog.show()
        return dialog

    def test_visual_edit_save_and_draft_banner(self):
        self.make()
        dialog = self.editor()
        self.assertIn("Matches HEAD", dialog.banner.text())
        self.assertEqual(set(dialog.graph.nodes), {"build", "test"})
        self.assertTrue(dialog.status.text().startswith("✓"))
        dialog.choose("test")
        self.assertIn("matrix", dialog.advanced.text())
        dialog.step_run.setPlainText("make check")
        self.assertTrue(dialog.dirty())
        self.assertIn("Unsaved changes", dialog.banner.text())
        self.assertIn("comments", dialog.notice.text())
        dialog.add_job()
        new = dialog.job
        dialog.job_id.setText("deploy")
        dialog.rename()
        self.assertIn("deploy", dialog.graph.nodes)
        self.assertTrue(dialog.save())
        saved = (self.flows / "verify.yml").read_text()
        plan = parse(saved.encode())
        self.assertEqual(plan["jobs"]["deploy"]["needs"], ["test-1", "test-2"])
        self.assertEqual(plan["jobs"]["test-1"]["steps"][0]["run"], "make check")
        self.assertIn("Differs from HEAD", dialog.banner.text())
        self.assertIn("Saved draft", dialog.banner.text())
        self.assertNotEqual(new, "deploy")
        self.assertEqual(git(self.repo, "status", "--porcelain").decode().split(), ["M", ".kazeni/workflows/verify.yml"])
        self.assertEqual(len(git(self.repo, "log", "--oneline").splitlines()), 1)

    def test_yaml_text_edits_are_saved_exactly_and_feed_the_graph(self):
        self.make()
        dialog = self.editor()
        dialog.tabs.setCurrentIndex(1)
        text = VERIFY.replace("  test:\n", "  lint:\n    runs_on: linux-x64\n    steps:\n      - run: ruff\n  test:\n")
        dialog.source.setPlainText(text)
        self.assertIn("lint", dialog.graph.nodes)
        self.assertTrue(dialog.save())
        self.assertEqual((self.flows / "verify.yml").read_text(), text)   # comments kept
        dialog.source.setPlainText("jobs: [")
        self.assertTrue(dialog.status.text().startswith("✕"))
        dialog.tabs.setCurrentIndex(0)
        self.assertEqual(dialog.tabs.currentIndex(), 1)   # stays on YAML until it parses
        self.assertIn("Fix the YAML", dialog.notice.text())

    def test_drag_connect_and_keyboard_delete(self):
        self.make()
        dialog = self.editor()
        dialog.add_job()
        third = dialog.job
        self.assertEqual(dialog.jobs()[third]["needs"], ["build"])   # added after the selected job
        dialog.link(third, "build")   # toggles the edge off
        self.assertNotIn("needs", dialog.jobs()[third])
        view = dialog.graph
        start = view.mapFromScene(view.nodes["build"].center())
        end = view.mapFromScene(view.nodes[third].center())
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(view.viewport(), start + QPoint(40, 0))
        QTest.mouseMove(view.viewport(), end)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, end)
        self.assertEqual(dialog.jobs()[third]["needs"], ["build"])
        dialog.link("build", "test")
        self.assertIn("cycle", dialog.notice.text())
        dialog.choose(third)
        view.setFocus()
        QTest.keyClick(view, Qt.Key_Delete)
        self.assertNotIn(third, dialog.jobs())
        QTest.keyClick(view, Qt.Key_Down)
        self.assertEqual(dialog.job, "test")

    def test_incomplete_yaml_survives_reselection_and_graph_shortcut(self):
        self.make()
        dialog = self.editor()
        dialog.tabs.setCurrentIndex(1)
        dialog.source.setPlainText("jobs: [")
        dialog.open(dialog.filename)
        dialog.add_job()
        self.assertEqual(dialog.tabs.currentIndex(), 1)
        self.assertEqual(dialog.text, "jobs: [")
        self.assertTrue(dialog.dirty())
        self.assertEqual((self.flows / "verify.yml").read_text(), VERIFY)

    def test_external_change_is_not_clobbered(self):
        self.make()
        dialog = self.editor()
        dialog.name.setText("Mine")
        dialog.edit_workflow()
        (self.flows / "verify.yml").write_text("version: 1\n# theirs\n")
        self.assertFalse(dialog.save())
        self.assertIn("changed on disk", dialog.notice.text())
        self.assertEqual((self.flows / "verify.yml").read_text(), "version: 1\n# theirs\n")

    def test_invalid_draft_needs_confirmation_and_new_file(self):
        self.make()
        (self.flows / "verify.yml").unlink()
        dialog = self.editor("fresh.yml")
        self.assertEqual(dialog.filename, "fresh.yml")
        self.assertIn("New file", dialog.banner.text())
        dialog.delete_job("build")
        with patch("kazeni.pipeline_editor.W.QMessageBox.question", return_value=QMessageBox.Cancel):
            self.assertFalse(dialog.save())
        self.assertFalse((self.flows / "fresh.yml").exists())
        with patch("kazeni.pipeline_editor.W.QMessageBox.question", return_value=QMessageBox.Save):
            self.assertTrue(dialog.save())
        self.assertIn("Not in HEAD", dialog.banner.text())

    def test_ci_panel_opens_editor_and_explains_committed_runs(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QWidget
        from kazeni.ci_panel import Pipeline
        self.make()
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        parent.mission = SimpleNamespace(repo=self.repo, image=Path("/image"), state_dir=None)
        with patch("kazeni.ci_panel.CI") as engine:
            engine.return_value.list.return_value = []
            engine.return_value.owner.repo = self.repo
            panel = Pipeline(parent)
        self.addCleanup(panel.deleteLater)
        panel.timer.stop()
        panel.filename.setText("matrix.yml")

        def run(editor):
            self.assertEqual(editor.filename, "matrix.yml")
            self.assertIn("New file", editor.banner.text())
            self.assertTrue(editor.save())
            return 0
        with patch("kazeni.pipeline_editor.Editor.exec", run):
            panel.open_editor()
        self.assertTrue((self.flows / "matrix.yml").is_file())
        self.assertIn("commit the draft first", panel.info.text())

    def test_ci_panel_retries_failed_jobs_and_shows_new_fields(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QWidget
        from kazeni.ci_panel import Pipeline, describe
        self.make()
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        parent.mission = SimpleNamespace(repo=self.repo, image=Path("/image"), state_dir=None)
        flow = parse(VERIFY.replace("jobs:", "env: {MODE: fast}\njobs:", 1).replace("        run: echo build", """        run: echo build
        if: always
        env: {LEVEL: step}
        timeout_minutes: 4
        working_directory: src
        continue_on_error: true""").encode())
        text = describe(dict(workflow=flow, commit="c" * 40))
        for line in ("Environment  MODE='fast'", "Runs on always", "In src", "At most 4 min",
                     "Failure does not fail the job", "Environment LEVEL='step'"):
            self.assertIn(line, text)
        jobs = {"build": dict(state="success", steps=[], artifacts=[], task_id=None, reused_from="a" * 24),
                "test-1": dict(state="failed", steps=[], artifacts=[], task_id=None)}
        run = dict(id="b" * 24, state="failed", commit="c" * 40, event=None, created_at=1, jobs=jobs, workflow=flow)
        with patch("kazeni.ci_panel.CI") as engine:
            engine.return_value.list.return_value = [run]
            engine.return_value.status.return_value = run
            engine.return_value.logs.return_value = []
            engine.return_value.owner = SimpleNamespace(repo=self.repo, image=Path("/image"), tasks=self.repo / "s/tasks")
            panel = Pipeline(parent)
            self.addCleanup(panel.deleteLater)
            panel.timer.stop()
            self.assertIn("Reused", panel.jobs.item(0).text())
            self.assertNotIn("Reused", panel.jobs.item(1).text())
            self.assertFalse(panel.retry.isHidden())
            with patch("kazeni.ci_panel.subprocess.Popen") as launch:
                panel.retry.click()
            command = launch.call_args.args[0]
            self.assertEqual(command[-5:], ["retry", run["id"], "--failed", "--image", "/image"])
            self.assertFalse(panel.retry.isEnabled())
            panel.launch = None
            for state, origin, hidden in (("success", None, True), ("running", None, True), ("cancelled", None, False),
                                          ("failed", dict(kind="objective"), True)):
                run.update(state=state, origin=origin)
                panel.refresh()
                self.assertEqual(panel.retry.isHidden(), hidden, (state, origin))


if __name__ == "__main__":
    unittest.main()
