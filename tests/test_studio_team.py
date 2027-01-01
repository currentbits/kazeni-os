"""Opt-in communication, isolation, and reviewed follow-ups in Studio."""
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from kazeni import agent, ci, fleet, providers, team_chat
from kazeni.controller import Controller, read, record
from kazeni.mission import Mission
from tests.qt_cleanup import close_window
from tests.test_studio import Repo, StudioDialog

if StudioDialog:
    from kazeni.mission_ui import Launch, Window, application


class Project(Repo):
    def setUp(self):
        super().setUp()
        self.mission = Mission(self.repo, state_dir=self.root / "state")
        self.owner = self.mission._owner
        self.commit = ci.revision(self.repo, "HEAD")
        self.key = "a"*24
        self.children = ["b"*24, "c"*24]
        self.lead = self.owner.tasks / self.key
        self.child = self.owner.tasks / self.children[0]
        self.data = dict(mode="coding", state="running", team_chat=True, commit=self.commit,
                         fleet_id=self.key, expires_at=time.time()+180, created_at=time.time())
        for key in [self.key, *self.children]:
            directory = self.owner.tasks / key
            directory.mkdir()
            extra = dict(children=self.children) if key == self.key else dict(parent_id=self.key)
            record(directory, dict(self.data, id=key, **extra))
        (self.lead / "fleet.ready").touch()

    def export(self):
        record(self.child, read(self.child), state="closed", outcome="success")
        (self.child / "agent.json").write_text(json.dumps(dict(state="finished", events=[], prompt="Private")))
        (self.child / "report.patch").write_bytes(b"reviewed patch")
        return dict(title="Review", lease=900, source_id=self.child.name, commit=self.commit,
                    reviewed_patch=b"reviewed patch", prompt="Check it", model="reviewer", provider="local")

    def team_agent(self, key, *, limit=2):
        info = dict(team_chat=True, conversation=True, step=0, limit=limit, provider="local",
                    model="trial", prompt="Private task", events=[], state="waiting")
        (self.owner.path(key) / "agent.json").write_text(json.dumps(info))
        return info


class TeamTests(Project):
    def test_explicit_opt_in_only(self):
        settings = dict(title="Trial", lease=900, children=["A", "B"], prompt="Check", model="m", provider="local")
        with patch.object(Controller, "prepare", return_value=self.commit), patch.object(Controller, "_spawn"), \
                patch.object(agent, "start") as start:
            usual = fleet.launch(self.owner, **settings)
            self.assertNotIn("team_chat", usual)
            self.assertTrue(all(not call.kwargs.get("team_chat") for call in start.call_args_list))
            start.reset_mock()
            shared = fleet.launch(self.owner, team_chat=True, **settings)
            self.assertTrue(shared["team_chat"])
            self.assertEqual(len(start.call_args_list), 3)
            self.assertTrue(all(call.kwargs["team_chat"] for call in start.call_args_list))
        with self.assertRaises(ValueError):
            fleet.launch(self.owner, team_chat="yes", **settings)

    def test_scoped_team_notes_seen_next_turn_including_last(self):
        self.mission.broadcast(self.key, "Check the docs")
        self.owner.status = lambda _: self.data
        info = dict(team_chat=True, conversation=True, step=0, limit=2, provider="local",
                    model="trial", prompt="Private task", events=[], state="waiting")
        runner = agent.Agent(self.owner, self.child.name, info, {})
        replies = [dict(text="", calls=[dict(name="team_note", arguments={"message": "Readme checked"})]),
                   dict(text="", calls=[dict(name="finish", arguments={"summary": "done"})])]
        with patch.object(providers, "complete", side_effect=replies) as complete, \
                patch.object(agent.coding, "action", return_value={"ok": True}) as action:
            runner.run()
        self.assertEqual(info["state"], "finished")
        action.assert_called_once_with(self.owner, self.child.name, "finish")
        first, last = complete.call_args_list
        self.assertIn(agent.NOTE, first.args[3])
        self.assertNotIn(agent.NOTE, last.args[3])
        self.assertIn("Check the docs", first.args[2][-1]["content"])
        self.assertIn("Readme checked", last.args[2][-1]["content"])
        self.assertNotIn("Check the docs", runner.messages[1]["content"])
        lead = team_chat.context(self.lead, [dict(role="user", content="lead")])[-1]["content"]
        self.assertIn("Agent 1", lead)
        self.assertIn("Readme checked", lead)
        self.assertNotIn("Private task", lead)
        self.assertEqual(len(team_chat.history(self.lead)), 2)

    def test_broadcast_cannot_answer_or_grant_approval(self):
        for invalid in ["", "a\x00b", "💡"*513, None]:
            with self.assertRaises(ValueError):
                self.mission.broadcast(self.key, invalid)
        with patch.object(self.owner, "task_id", self.key), self.assertRaises(PermissionError):
            self.mission.broadcast(self.key, "hello")
        with self.assertRaises(ValueError):
            self.mission.broadcast(self.child.name, "hello")
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda i: self.mission.broadcast(self.key, f"Note {i}."), range(12)))
        history = team_chat.history(self.lead)
        self.assertEqual(len(history), 12)
        context = team_chat.context(self.child, [{"content": "Go"}])[0]["content"]
        self.assertIn(history[-1]["text"], context)
        self.assertNotIn(history[0]["text"], context)
        self.assertEqual({p.name for p in self.child.iterdir()}, {"status.json"})
        (self.lead / "fleet.cancel").touch()
        with self.assertRaises(ValueError):
            self.mission.broadcast(self.key, "too late")

    def test_addressed_posts_have_fleet_scope_and_one_reply_per_question(self):
        second = self.owner.path(self.children[1])
        for key in [self.key, *self.children]:
            self.team_agent(key)
        record(second, read(second), state="queued")
        team_chat.post(self.child, "Queued for the next assignment", recipient="Agent 2")
        with self.assertRaisesRegex(ValueError, "must be running"):
            team_chat.post(self.child, "Do you have time?", recipient="Agent 2", question=True)
        record(second, read(second), state="running")
        self.team_agent(second.name, limit=1)
        with self.assertRaisesRegex(ValueError, "turn available to reply"):
            team_chat.post(self.child, "Do you have time?", recipient="Agent 2", question=True)
        self.team_agent(second.name)
        for address in ("Agent 1", "Agent 3", self.children[1], "../Lead"):
            with self.assertRaisesRegex(ValueError, "listed role"):
                team_chat.post(self.child, "Invalid destination", recipient=address)
        record(second, read(second), parent_id="d"*24)
        with self.assertRaisesRegex(ValueError, "can no longer receive"):
            team_chat.post(self.child, "Outside the fleet", recipient="Agent 2")
        record(second, read(second), parent_id=self.key)

        question = team_chat.post(self.child, "Which fixture?", recipient="Agent 2", question=True)
        with self.assertRaisesRegex(ValueError, "addressed to you"):
            team_chat.post(self.lead, "Wrong sender", reply_to=question["id"])

        def answer(i):
            try:
                return team_chat.post(second, f"Use the sample file {i}", reply_to=question["id"])
            except ValueError as exc:
                self.assertEqual(str(exc), "This question already has a reply.")
                return None

        with ThreadPoolExecutor(4) as pool:
            reply, = [row for row in pool.map(answer, range(4)) if row]
        self.assertEqual((reply["sender"], reply["recipient"], reply["kind"], reply["reply_to"]),
                         ("Agent 2", "Agent 1", "reply", question["id"]))
        for i in range(10):
            self.mission.broadcast(self.key, f"Common update {i}")
        for task in (self.child, second, self.lead):
            context = team_chat.context(task, [{"content": "Go"}])[0]["content"]
            self.assertIn("Common update 9", context)
            self.assertNotIn("Common update 0", context)
            for value in (question["text"], reply["text"], "Queued for the next assignment"):
                self.assertEqual(value in context, task != self.lead)
        self.assertEqual(len(team_chat.history(self.lead)), 13)

        for i in range(5):
            team_chat.post(second, f"Lead handoff {i}", recipient="Lead")
        context = team_chat.context(self.child, [{"content": "Go"}])[0]["content"]
        self.assertIn(reply["text"], context)
        self.assertNotIn("Lead handoff", context)
        context = team_chat.context(self.lead, [{"content": "Go"}])[0]["content"]
        self.assertIn("Lead handoff 4", context)
        self.assertNotIn("Lead handoff 0", context)

        (second / "agent.stop").touch()
        with self.assertRaisesRegex(ValueError, "can no longer receive"):
            team_chat.post(self.child, "Already stopped", recipient="Agent 2")
        with self.assertRaisesRegex(ValueError, "can no longer post"):
            team_chat.post(second, "Already stopped")

    def test_peer_question_and_reply_use_only_the_scheduled_model_turns(self):
        self.owner.status = lambda _: self.data
        asking = agent.Agent(self.owner, self.child.name, self.team_agent(self.child.name), {})
        answering = agent.Agent(self.owner, self.children[1], self.team_agent(self.children[1]), {})

        def call(name, **args):
            return dict(text="", calls=[dict(name=name, arguments=args)])

        def complete(_provider, _model, messages, tools, **_kwargs):
            suffix = messages[-1]["content"]
            names = {tool["name"] for tool in tools}
            if len(messages) == 4:
                self.assertFalse(agent.TEAM_TOOLS.keys() & names)
                if "Your team role is Agent 1" in suffix:
                    self.assertIn("fixtures/sample.txt", suffix)
                return call("finish", summary="Done")
            self.assertTrue(agent.TEAM_TOOLS.keys() <= names)
            if "Your team role is Agent 2" in suffix:
                self.assertIn("What is the fixture?", suffix)
                return call("team_reply", question_id="Q1", message="fixtures/sample.txt")
            return call("team_ask", recipient="Agent 2", question="What is the fixture?")

        # Schedule the responding agent between the asking agent's turns.
        original_ready = asking.ready

        def ready():
            if len(asking.messages) == 4 and answering.info["state"] == "waiting":
                answering.run()
            return original_ready()

        with patch.object(asking, "ready", side_effect=ready), \
                patch.object(providers, "complete", side_effect=complete) as request, \
                patch.object(agent.coding, "action", return_value={"ok": True}):
            asking.run()
        self.assertEqual((asking.info["state"], answering.info["state"]), ("finished", "finished"))
        self.assertEqual(request.call_count, 4)
        self.assertNotIn("fixtures/sample.txt", repr(asking.messages))

    def test_other_project_and_corrupt_membership_fail_closed(self):
        for change in (dict(team_chat=False), dict(fleet_id="../bad"), dict(parent_id="f"*24),
                       dict(commit="0"*40), dict(expires_at=0)):
            record(self.child, dict(self.data, parent_id=self.key, id=self.child.name), **change)
            with self.assertRaises(ValueError):
                team_chat.post(self.child, "private")
        self.assertFalse((self.lead / "team.json").exists())
        record(self.lead, read(self.lead), state="closed")
        with self.assertRaises(ValueError):
            self.mission.broadcast(self.key, "late")

    def test_handoff_copies_exact_export_and_only_new_instructions(self):
        settings = self.export()
        with patch.object(Controller, "prepare", return_value=self.commit) as prepare, \
                patch.object(Controller, "_spawn"), patch.object(agent, "start") as start:
            successor = self.mission.handoff(**settings)
        prepare.assert_called_once_with(self.commit)
        self.assertEqual(successor["restored_from"], self.child.name)
        self.assertEqual(successor["commit"], self.commit)
        self.assertEqual((self.owner.path(successor["id"]) / "restore.patch").read_bytes(), b"reviewed patch")
        self.assertTrue(start.call_args.kwargs["chat"])
        self.assertNotIn("Private", repr(start.call_args))
        self.assertNotIn("team_chat", successor)
        self.assertFalse(ci.git(self.repo, "diff"))

    def test_stale_handoffs_and_unavailable_commit_never_start(self):
        settings = self.export()
        with patch.object(Controller, "prepare", return_value="b"*40), patch.object(Controller, "_start") as start:
            for changes in (dict(reviewed_patch=b"other"), dict(commit="a"*40), {}, dict(reviewed_patch=b"")):
                with self.assertRaises(ValueError):
                    self.mission.handoff(**dict(settings, **changes))
            record(self.child, read(self.child), outcome="failed")
            with self.assertRaises(ValueError):
                self.mission.handoff(**settings)
            start.assert_not_called()


@unittest.skipIf(StudioDialog is None, "PySide6 is not installed")
class TeamUiTests(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        # Live records for the GUI are supplied by the test, not VM workers.
        self.enterContext(patch.object(self.mission, "tasks", return_value=[]))
        self.win = Window(self.mission)
        self.win.timer.stop()
        self.addCleanup(close_window, self.win)
        self.studio = self.win.studio = StudioDialog(self.win, self.mission)
        self.panel = self.studio.agents
        self.addCleanup(self.studio.deleteLater)

    def test_team_and_direct_costs_refresh_without_counting_other_sessions(self):
        from kazeni import usage
        observation = dict(input=1000, output=50, pricing=dict(input=1000, output=50))
        tasks = [read(self.owner.path(key)) for key in [self.key, *self.children]]
        for task in tasks:
            task["agent"] = dict(team_chat=True, conversation=True, step=1, limit=4, model="trial",
                                 prompt="Direct task", provider="local", state="thinking", events=[],
                                 model_usage=[observation])
        tasks.append(dict(tasks[1], id="d"*24, fleet_id="e"*24))
        self.panel.update_tasks(tasks, focus=self.key)
        strip = self.panel.usage
        self.assertIn("Unpriced", strip.amount.text())
        usage.save_prices(self.mission, "local", "trial", dict(input="2", output="20"))
        self.panel.update_tasks(tasks)
        self.assertEqual(strip.amount.text(), "Team  ·  $0.009 estimated")
        self.assertIn("3,000 in", strip.tokens.text())
        self.panel.direct_message(self.child.name)
        self.assertEqual(strip.amount.text(), "Agent  ·  $0.003 estimated")
        tasks[1]["agent"]["model_usage"].append(None)
        self.panel.update_tasks(tasks)
        self.assertIn("$0.003 partial estimate", strip.amount.text())
        self.assertIn("Incomplete", strip.tokens.text())
        tasks[1]["agent"]["model_usage"] = [None]
        self.panel.update_tasks(tasks)
        self.assertIn("Usage unreported", strip.amount.text())
        tasks[1]["agent"]["model_usage"] = []
        self.panel.update_tasks(tasks)
        self.assertIn("Awaiting usage", strip.amount.text())
        self.panel.update_tasks([])
        self.assertTrue(strip.isHidden())

    def test_six_step_goal_is_unsaved_until_review_and_survives_launch(self):
        from kazeni import task_planner
        from kazeni.agent_workflow_editor import WorkflowEditor
        draft = task_planner.offline_plan("Design; Implement; Test; Document; Package; Check", limit=7)
        editor = WorkflowEditor(self.studio, self.mission)
        self.addCleanup(editor.deleteLater)
        editor.draft(draft)
        self.assertIsNone(editor.current)
        self.assertTrue(editor.dirty())
        self.assertEqual(len(editor.template["children"]), 6)
        editor.review_launch()
        self.assertIsNotNone(editor.current)
        dialog = Launch(self.studio, team=True, workflow=editor.workflow)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(all(not field.isHidden() for field in dialog.assignments))
        self.assertEqual(dialog.limit.minimum(), 7)
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.model.setEditText("demo")
        dialog.accept()
        self.assertTrue(dialog.result(), dialog.problem.text())
        self.assertEqual(dialog.settings["children"], draft["children"])
        self.assertEqual(dialog.settings["needs"], [[], [0], [1], [2], [3], [4]])
        self.assertEqual(len(dialog.settings["overrides"]), 6)

    def test_team_thread_and_direct_replies_have_separate_drafts(self):
        self.mission.broadcast(self.key, "<b>message</b>")
        tasks = []
        for key in [self.key, *self.children]:
            self.team_agent(key)
            data = read(self.owner.path(key))
            data["agent"] = dict(team_chat=True, conversation=True, step=1, limit=4, model="trial",
                                 prompt="Direct task", provider="local", state="thinking", events=[])
            tasks.append(data)
        second = self.owner.path(self.children[1])
        question = team_chat.post(self.child, "How should I label this?", recipient="Agent 2", question=True)
        team_chat.post(second, "Use <sample>.", reply_to=question["id"])
        tasks[0]["team_posts"] = team_chat.history(self.lead)
        self.panel.update_tasks(tasks, focus=self.key)
        chat = self.panel.team
        self.assertIs(self.panel.views.currentWidget(), chat)
        self.assertEqual(chat.people.count(), 3)
        self.assertIn("<b>message</b>", chat.thread.toPlainText())
        self.assertIn(f"Agent 1 → Agent 2 · Question {question['id']}", chat.thread.toPlainText())
        self.assertIn(f"Agent 2 → Agent 1 · Reply to {question['id']}", chat.thread.toPlainText())
        self.assertIn("Use <sample>.", chat.thread.toPlainText())
        self.assertNotIn("Direct task", chat.thread.toPlainText())
        chat.entry.setPlainText("To all")
        chat.send.click()
        self.assertEqual(team_chat.history(self.lead)[-1]["text"], "To all")
        self.assertEqual(chat.entry.toPlainText(), "")
        chat.entry.setPlainText("Team draft")
        self.panel.direct_message(self.child.name)
        self.assertIs(self.panel.views.currentWidget(), self.panel.chat)
        self.assertEqual(self.panel.current, self.child.name)
        self.assertEqual(self.panel.chat.entry.toPlainText(), "")
        self.assertEqual(chat.entry.toPlainText(), "Team draft")
        tasks[0]["state"] = "closed"
        self.panel.update_tasks(tasks)
        self.assertFalse(chat.send.isEnabled())

    def test_owner_chooses_sharing_and_can_reopen_workflow_editor(self):
        with patch.object(self.win, "edit_workflow") as editor:
            self.studio.workflow_button.click()
            editor.assert_called_once_with(self.studio.workspace_id)
        dialog = Launch(self.studio, team=True)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.team_chat.isChecked())
        dialog.team_chat.setChecked(True)
        dialog.prompt.setPlainText("Combine")
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.model.setEditText("demo")
        for field in dialog.assignments[:2]:
            field.setText("Write docs")
        dialog.accept()
        self.assertTrue(dialog.result(), dialog.problem.text())
        self.assertTrue(dialog.settings["team_chat"])

    def test_handoff_requires_separate_review_and_uses_displayed_bytes(self):
        settings = self.export()
        data = read(self.child)
        data["agent"] = dict(state="finished", model="demo", provider="local", prompt="Private", events=[])
        self.panel.update_tasks([data])
        self.panel.views.setCurrentWidget(self.panel.review)
        self.assertFalse(self.panel.handoff_button.isHidden())

        def confirm(dialog):
            self.assertIn(self.commit, dialog.revision.text())
            self.assertEqual(dialog.prompt.toPlainText(), "")
            dialog.prompt.setPlainText("Check the diff")
            dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
            dialog.model.setEditText("demo")
            dialog.accept()
            return dialog.result()

        with patch.object(self.win, "launch") as launch:
            with patch.object(Launch, "exec", return_value=0):
                self.panel.handoff_button.click()
            launch.assert_not_called()
            with patch.object(Launch, "exec", confirm):
                self.panel.handoff_button.click()
            self.assertEqual(launch.call_args.args[0], "handoff")
            result = launch.call_args.args[3]
            self.assertEqual(result["reviewed_patch"], settings["reviewed_patch"])
            self.assertEqual(result["source_id"], self.child.name)
            self.assertEqual(result["prompt"], "Check the diff")
