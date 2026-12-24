"""Live conversation boundaries over the real pinned loopback peer channel."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import time
import unittest

if __package__:
    from . import test_agent_dispatch as fixture
else:
    import test_agent_dispatch as fixture
from kazeni import agent, agent_dispatch, conversation, peers
from kazeni.mission import Mission


class RemoteChat(unittest.TestCase):
    setUp = fixture.Dispatch.setUp
    grant = fixture.Dispatch.grant
    send = fixture.Dispatch.send

    def start_chat(self):
        self.grant(chat=True)
        record = self.send()
        self.assertTrue(record["chat"])
        self.assertTrue(self.sessions.launched[-1]["chat"])
        task_id = record["task"]
        path = self.worker._owner.tasks / task_id
        path.mkdir()
        self.sessions.states[task_id].update(expires_at=time.time() + 60)
        (path / "status.json").write_text(json.dumps(self.sessions.states[task_id]))
        lock = self.enterContext((path / "agent.lock").open("xb"))
        fcntl.flock(lock, fcntl.LOCK_EX)
        info = dict(prompt="Fix the README", conversation=True, step=1, limit=3, state="thinking", events=[])
        runner = agent.Agent(self.worker._owner, task_id, info, {})
        return record, runner

    def test_questions_replies_and_terminal_history(self):
        record, runner = self.start_chat()
        dispatch_id = record["id"]
        runner.update("working", "command", "hidden shell command")
        runner.update("working", "output", "raw guest output")
        runner.update("working", "error", "private provider error")
        question = "<img src='file:///etc/passwd'> Which branch? 日本語"
        conversation.begin(runner, question)

        view = agent_dispatch.chat_state(self.controller, dispatch_id)
        self.assertEqual((view["state"], view["step"], view["limit"]), ("question", 1, 3))
        self.assertEqual(view["events"], [dict(kind="question", text=question)])
        self.assertEqual(view["question"], question)
        self.assertFalse(view["queued"])
        with self.assertRaises(PermissionError):
            agent_dispatch.chat_send(self.controller, dispatch_id, "Stale", question_id="f" * 32)
        self.assertEqual(agent_dispatch.chat_send(self.controller, dispatch_id, "Use main",
                                                 question_id=view["turn"]), {"queued": True})
        pending = agent_dispatch.chat_state(self.controller, dispatch_id)
        self.assertTrue(pending["queued"])
        self.assertIsNone(pending["turn"])
        with self.assertRaises(PermissionError):
            agent_dispatch.chat_send(self.controller, dispatch_id, "Again", question_id=view["turn"])
        self.assertTrue(conversation.receive(runner, wait=True))
        self.assertEqual(runner.messages[-1], dict(role="user", content="Use main"))
        runner.update("finished", "finish", "Updated README.")
        final = agent_dispatch.chat_state(self.controller, dispatch_id)
        self.assertEqual(final["state"], "finished")
        self.assertIsNone(final["turn"])
        self.assertEqual(final["events"][-2:], [dict(kind="owner", text="Use main"),
                                              dict(kind="finish", text="Updated README.")])
        access_log = (self.worker._owner.tasks / "access.jsonl").read_text()
        self.assertIn("agent_chat_send", access_log)
        self.assertNotIn("Use main", access_log)
        self.assertNotIn("Which branch", access_log)

    def test_one_concurrent_reply_and_no_reply_in_final_turn(self):
        record, runner = self.start_chat()
        conversation.begin(runner)
        dispatch_id = record["id"]
        turn = agent_dispatch.chat_state(self.controller, dispatch_id)["turn"]

        def reply(text):
            try:
                agent_dispatch.chat_send(self.controller, dispatch_id, text, question_id=turn)
            except PermissionError:
                return None
            return text

        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted = [text for text in pool.map(reply, ("First", "Second")) if text]
        self.assertEqual(len(accepted), 1)
        self.assertTrue(conversation.receive(runner, wait=True))
        self.assertEqual(runner.messages[-1]["content"], accepted[0])
        runner.info["step"] = runner.info["limit"]
        runner.update("thinking")
        self.assertIsNone(agent_dispatch.chat_state(self.controller, dispatch_id)["turn"])

    def test_default_off_and_removing_current_grant_closes_access(self):
        self.grant()
        submission = dict(op="agent_submit", dispatch="b" * 32,
                          project=agent_dispatch.project_identity(self.controller_repo),
                          commit=self.commit, prompt="Try to enable chat", title="", chat=True)
        refused = peers.call(self.controller, "builder", submission)
        self.assertTrue(refused["refused"])
        self.assertEqual(self.sessions.launched, [])
        record = self.send()
        self.assertFalse(record["chat"])
        self.assertFalse(self.sessions.launched[-1]["chat"])
        request = dict(op="agent_chat_state", dispatch=record["id"])
        self.assertFalse(peers.call(self.controller, "builder", request)["ok"])
        self.grant(chat=True)
        self.assertFalse(peers.call(self.controller, "builder", request)["ok"])
        self.sessions.finish(record["task"])
        record, runner = self.start_chat()
        conversation.begin(runner)
        self.grant(chat=False)
        with self.assertRaises(PermissionError):
            agent_dispatch.chat_state(self.controller, record["id"])
        with self.assertRaises(PermissionError):
            agent_dispatch.chat_send(self.controller, record["id"], "No access",
                                     question_id=runner.info["reply_id"])
        self.assertFalse((runner.task / "conversation.reply").exists())

    def test_another_pinned_controller_cannot_read_or_send(self):
        record, runner = self.start_chat()
        conversation.begin(runner, "Private question")
        other = Mission(self.controller_repo, image=self.root / "image", state_dir=self.root / "other-state")
        cert, pin = peers.identity(other)
        peers.register(self.worker, "other", cert, pin, scopes=["view", "manage", "approve", "control"])
        peers.grant_agents(self.worker, "other", provider="local", model="m", commits=[self.commit], chat=True)
        worker_cert, _ = peers.identity(self.worker)
        peers.register(other, "builder", worker_cert, self.worker_pin, address="127.0.0.1",
                       port=self.listener.server_address[1], loopback=True)
        requests = [dict(op="agent_chat_state", dispatch=record["id"]),
                    dict(op="agent_chat_send", dispatch=record["id"], turn=runner.info["reply_id"], text="Other")]
        for request in requests:
            self.assertEqual(peers.call(other, "builder", request),
                             dict(ok=False, refused=True, error="Unknown dispatch"))
        self.assertFalse((runner.task / "conversation.reply").exists())

    def test_malformed_and_oversized_replies_leave_turn_open(self):
        record, runner = self.start_chat()
        conversation.begin(runner, "Question")
        request = dict(op="agent_chat_send", dispatch=record["id"], turn=runner.info["reply_id"])
        for text in ("", " 	 ", "字" * 1400, "escape\x1b", ["text"]):
            with self.subTest(text=type(text)):
                self.assertFalse(peers.call(self.controller, "builder", dict(request, text=text))["ok"])
        reply = peers.call(self.controller, "builder", dict(request, text="Okay", task=record["task"]))
        self.assertEqual(reply["error"], "Invalid request")
        self.assertFalse((runner.task / "conversation.reply").exists())


if __name__ == "__main__":
    unittest.main()
