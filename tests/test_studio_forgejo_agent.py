"""Verify that Studio publishes the reviewed managed export without editing the host checkout."""
import json
from pathlib import Path
from unittest import skipIf
from unittest.mock import patch

from kazeni import studio_forgejo as F
from kazeni import studio_forgejo_agent as A
from kazeni import studio_forgejo_publish as P
from kazeni.controller import record
from kazeni.mission import Mission

from tests.test_studio_forgejo_publish import BASE, Fixture, ForgejoPanel, READ, WRITE, commit_all, git


class AgentExport(Fixture):
    def setUp(self):
        super().setUp()
        self.mission = Mission(self.repo, state_dir=Path(self.tmp.name) / "state")
        self.task_id = "a" * 24
        self.task_dir = self.mission._owner.tasks / self.task_id
        self.task_dir.mkdir()
        self.artifact = self.task_dir / "report.patch"
        self.status = dict(id=self.task_id, mode="coding", state="closed", outcome="success", commit=self.base_sha)
        record(self.task_dir, self.status)
        (self.task_dir / "agent.json").write_text(json.dumps({
            "state": "finished", "events": [{"kind": "finish", "text": "Updated docs.\nAll tests passed."}]
        }))
        (self.task_dir / "title").write_text("Update the docs\n")
        (self.repo / "README.md").write_text("hello\nworld\N{NO-BREAK SPACE}\\test\n")
        (self.repo / "new.txt").write_text("new\n")
        (self.repo / "old.txt").unlink()
        new_commit = commit_all(self.repo, "Agent change")
        self.tree = git(self.repo, "rev-parse", f"{new_commit}^{{tree}}")
        content = git(self.repo, "diff", "--no-renames", self.base_sha, new_commit)
        self.artifact.write_text(content + "\n")
        git(self.repo, "reset", "--hard", self.base_sha)

    def draft(self):
        return A.open_draft(self.mission, self.task_id)

    def prepare(self, draft):
        return A.prepare_agent(self.read, self.mission, draft, "main", draft.branch, draft.title, draft.body, (READ,))

    def test_requires_completed_managed_agent(self):
        (self.task_dir / "agent.json").unlink()
        with self.assertRaisesRegex(P.PublishError, "managed agent"):
            self.draft()
        self.assertFalse(self.server.requests)

    def test_requires_matching_base_and_unused_head(self):
        draft = self.draft()
        moved = self.server_branch("ahead", {"ahead.txt": "new\n"})
        git(self.bare, "update-ref", "refs/heads/main", moved)
        with self.assertRaisesRegex(P.PublishError, "original commit"):
            self.prepare(draft)
        git(self.bare, "update-ref", "refs/heads/main", self.base_sha)
        git(self.bare, "update-ref", f"refs/heads/{draft.branch}", self.base_sha)
        with self.assertRaisesRegex(P.PublishError, "already exists"):
            self.prepare(draft)
        self.assertFalse(self.server.writes())

    def test_changed_export_before_write_is_refused(self):
        plan = self.prepare(self.draft())
        original_open = self.server.open

        def mutate(request, **kwargs):
            if request.get_header("Authorization") == f"token {WRITE}":
                self.artifact.write_bytes(self.artifact.read_bytes().replace(b"+new\n", b"+altered\n"))
            return original_open(request, **kwargs)

        with patch.object(self.server, "open", side_effect=mutate), self.assertRaisesRegex(
                P.PublishError, "exported patch changed"):
            A.publish_agent(plan, self.write_client(), self.mission)
        self.assertFalse(self.server.writes())

    def test_refuses_write_token_in_export(self):
        self.artifact.write_bytes(self.artifact.read_bytes().replace(b"+new\n", b"+" + WRITE.encode() + b"\n"))
        plan = self.prepare(self.draft())
        with self.assertRaisesRegex(P.PublishError, "contains the write token"):
            A.publish_agent(plan, self.write_client(), self.mission)
        self.assertFalse(self.server.writes())

    @skipIf(ForgejoPanel is None, "PySide6 unavailable")
    def test_dialog_publishes_exact_export_and_leaves_host_changes(self):
        from PySide6 import QtWidgets as W

        self.app = W.QApplication.instance() or W.QApplication([])
        (self.repo / "README.md").write_text("separate owner commit\n")
        commit_all(self.repo, "Owner change")
        (self.repo / "README.md").write_text("staged owner change\n")
        git(self.repo, "add", "README.md")
        (self.repo / "README.md").write_text("working owner change\n")
        dotgit = self.repo / ".git"
        index, refs = (dotgit / "index").read_bytes(), git(self.repo, "show-ref")
        objects = set((dotgit / "objects").rglob("*"))

        panel = ForgejoPanel(opener=self.server, repo=self.repo, background=False)
        self.addCleanup(panel.deleteLater)
        self.assertIsNone(panel.agent_publish_dialog(self.mission, self.task_id))
        panel.address.setText(BASE)
        panel.repository.setText("team/app")
        panel.token.setText(READ)
        with patch.object(F.Client, "list_page", return_value=F.Page("issues", "open", 1, [], False, 0)):
            panel.load()
        created = []
        panel.pull_request_created.connect(created.append)
        dialog = panel.agent_publish_dialog(self.mission, self.task_id)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(self.server.requests)
        self.assertEqual(dialog.title.text(), "Update the docs")
        self.assertIn("Studio has not verified", dialog.body.toPlainText())
        self.assertIn("    All tests passed.", dialog.body.toPlainText())
        dialog.load()
        dialog.prepare()
        self.assertIn("+world\\u00a0\\\\test", dialog.review.toPlainText())
        self.assertIn("Export SHA-256:", dialog.review.toPlainText())
        dialog.token.setText(WRITE)
        dialog.title.setText("Publish the reviewed docs")
        dialog.body.setPlainText("Owner-approved description.")
        self.assertEqual(dialog.token.text(), "")
        self.assertFalse(dialog.create())
        self.assertFalse(self.server.writes())
        dialog.prepare()
        self.assertEqual(dialog.plan.commits[0].tree, self.tree)
        dialog.token.setText(WRITE)
        self.assertTrue(dialog.create())
        self.assertEqual(dialog.token.text(), "")
        self.assertEqual(dialog.result["kind"], "agent")
        self.assertEqual(created, [dialog.result])
        head = self.server.heads()[dialog.draft.branch]
        self.assertEqual(git(self.bare, "rev-parse", head + "^"), self.base_sha)
        self.assertEqual(git(self.bare, "rev-parse", head + "^{tree}"), self.tree)
        self.assertEqual(self.server.pulls[0]["body"], "Owner-approved description.")
        self.assertEqual((dotgit / "index").read_bytes(), index)
        self.assertEqual(git(self.repo, "show-ref"), refs)
        self.assertEqual(set((dotgit / "objects").rglob("*")), objects)
        self.assertEqual((self.repo / "README.md").read_text(), "working owner change\n")
