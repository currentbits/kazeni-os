"""Studio messages stay scoped to an owner, a VM and one model turn."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import agent, conversation, providers
from kazeni.controller import Controller


def call(name, **args):
    return {"text": "", "calls": [{"name": name, "arguments": args}]}


class ConversationTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (base / "repo").mkdir()
        self.owner = Controller(base / "repo", state_dir=base / "state", allow_input=True)
        self.key = "a" * 24
        self.task = self.owner.tasks / self.key
        self.task.mkdir()
        (self.task / "status.json").touch()
        self.status = dict(state="running", expires_at=time.time() + 180)
        self.owner.status = Mock(return_value=self.status)
        self.info = dict(conversation=True, model="trial", prompt="Fix the greeting", provider="local",
                         step=0, limit=3, state="waiting", events=[])
        self.runner = agent.Agent(self.owner, self.key, self.info, {})
        self.complete = self.enterContext(patch.object(providers, "complete"))
        self.action = self.enterContext(patch.object(agent.coding, "action", return_value={"ok": True}))

    def test_wait_for_answer_with_original_deadline_and_turn_budget(self):
        self.complete.side_effect = [call("ask_owner", question="Which greeting?"), call("finish", summary="Done")]
        thread = threading.Thread(target=self.runner.run)
        thread.start()
        try:
            end = time.monotonic() + 4
            while time.monotonic() < end:
                record = self.task / "agent.json"
                if record.exists() and json.loads(record.read_bytes())["state"] == "question":
                    break
                time.sleep(.02)
            self.assertEqual(self.info["state"], "question")
            self.assertEqual(self.complete.call_count, 1)
            self.action.assert_not_called()
            turn = self.info["reply_id"]
            conversation.send(self.owner, self.key, turn, "Hello please")
            thread.join(4)
            self.assertEqual(self.info["state"], "finished")
            self.assertEqual(self.complete.call_args.args[2][-2:], [
                dict(role="assistant", content="Which greeting?"), dict(role="user", content="Hello please")])
            self.assertEqual(self.info["step"], 2)
            self.assertNotIn("reply_id", self.info)
            self.assertFalse((self.task / "conversation.reply").exists())
            with self.assertRaises(ValueError):
                conversation.send(self.owner, self.key, turn, "replay")
        finally:
            (self.task / "agent.stop").touch()
            thread.join(4)

    def test_direction_during_inference_supersedes_proposed_action(self):
        def answer(*args, **kwargs):
            if self.complete.call_count == 1:
                turn = self.info["reply_id"]
                conversation.send(self.owner, self.key, turn, "Only explain")
                with self.assertRaises(ValueError):
                    conversation.send(self.owner, self.key, turn, "Another message")
                return call("guest_exec", command="echo unwanted")
            self.assertEqual(args[2][-1], {"role": "user", "content": "Only explain"})
            return call("finish", summary="Explained")
        self.complete.side_effect = answer
        self.runner.run()
        self.assertEqual(self.info["state"], "finished")
        self.action.assert_called_once_with(self.owner, self.key, "finish")
        self.assertEqual(self.info["events"][0]["kind"], "owner")

    def test_text_response_waits_and_stops_without_another_request(self):
        self.complete.return_value = {"text": "Please clarify", "calls": []}
        with patch.object(agent.time, "sleep", side_effect=lambda _: (self.task / "agent.stop").touch()):
            self.runner.run()
        self.assertEqual(self.info["state"], "stopped")
        self.assertEqual(self.info["events"][0]["kind"], "question")
        self.assertEqual(self.complete.call_count, 1)
        self.action.assert_not_called()

    def test_malformed_stale_scoped_paused_and_expired_messages_are_refused(self):
        conversation.begin(self.runner, "A question")
        turn = self.info["reply_id"]
        for bad in ("", " ", "\0", "💡" * 1025):
            with self.assertRaises(ValueError):
                conversation.send(self.owner, self.key, turn, bad)
        with self.assertRaises(ValueError):
            conversation.send(self.owner, self.key, "stale", "Example")
        with self.assertRaises(LookupError):
            conversation.send(self.owner, "b" * 24, turn, "Example")
        with patch.object(self.owner, "task_id", self.key), self.assertRaises(PermissionError):
            conversation.send(self.owner, self.key, turn, "Example")
        for status in ({"paused": True}, {"expires_at": 1}, {"state": "closed"}):
            with patch.dict(self.status, status), self.assertRaises(ValueError):
                conversation.send(self.owner, self.key, turn, "Example")
        self.assertFalse((self.task / "conversation.reply").exists())

    def test_final_turn_cannot_ask_for_unfunded_followup(self):
        self.info["limit"] = 1
        self.complete.return_value = call("ask_owner", question="Again?")
        self.runner.run()
        self.assertEqual(self.info["state"], "stopped")
        self.assertNotIn(agent.ASK, self.complete.call_args.args[3])
        self.assertNotIn("reply_id", json.loads((self.task / "agent.json").read_bytes()))
