"""Partial replies are display text only. Actions need one complete, valid stream."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import agent, agent_stream, conversation, providers
from kazeni.controller import Controller

TOOLS = [{"name": "inspect", "description": "Inspect", "parameters": {"type": "object"}}]
USAGE = {"prompt_tokens": 9, "completion_tokens": 4}


def chunk(content=None, *, finish=None, calls=None, **extra):
    delta = {"content": content}
    if calls is not None:
        delta["tool_calls"] = calls
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra}


def part(arguments=None, *, index=0, name=None, **extra):
    return {"index": index, "function": {"name": name, "arguments": arguments}, **extra}


def sse(*events, done=True):
    text = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return (text + ("data: [DONE]\n\n" if done else "")).encode()


class Server(unittest.TestCase):
    def setUp(self):
        self.requests, self.blocks = [], []
        self.disconnected = threading.Event()
        self.type, self.status, self.extra = "text/event-stream", 200, 0
        test = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.requests.append((self.headers, body))
                self.close_connection = True
                blocks = test.blocks
                self.send_response(test.status)
                self.send_header("Content-Type", test.type)
                self.send_header("Connection", "close")
                if isinstance(blocks, bytes):
                    self.send_header("Content-Length", str(len(blocks) + test.extra))
                    self.end_headers()
                    self.wfile.write(blocks)
                    return
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for block in blocks:
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(block), block))
                    if not test.extra:
                        self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    test.disconnected.set()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{server.server_port}/v1"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)


class StreamTests(Server):
    def complete(self, blocks=None, **kwargs):
        if blocks is not None:
            self.blocks = blocks
        self.pieces = []
        return providers.complete("local", "demo", [], TOOLS, endpoint=self.endpoint,
                                  **{"on_text": self.pieces.append, "timeout": 5, **kwargs})

    def fails(self, blocks, message, **kwargs):
        before = len(self.requests)
        with self.assertRaisesRegex(providers.ProviderError, message) as caught:
            self.complete(blocks, **kwargs)
        self.assertNotIsInstance(caught.exception, providers.TransientProviderError)
        self.assertEqual(len(self.requests), before + 1)
        return caught.exception

    def test_text_tools_and_usage_across_arbitrary_boundaries(self):
        raw = b": ping\r\n\r\n" + sse(
            chunk("Look "), chunk("🦊"),
            chunk(calls=[part("", name="inspect", id="a", type="function")]),
            chunk(calls=[part('{"id"')]), chunk(calls=[part(":1}"), part("{}", index=1, name="inspect", id="b")]),
            chunk("", finish="tool_calls"), {"choices": [], "usage": USAGE}).replace(b"\n", b"\r\n")
        for blocks in (raw, [raw[i:i + 1] for i in range(len(raw))]):
            reply = self.complete(blocks)
            self.assertEqual(reply["text"], "Look 🦊")
            self.assertEqual(reply["calls"], [{"name": "inspect", "arguments": {"id": 1}},
                                              {"name": "inspect", "arguments": {}}])
            self.assertEqual((reply["usage"]["input"], reply["usage"]["output"]), (9, 4))
            self.assertEqual("".join(self.pieces), "Look 🦊")
        headers, body = self.requests[0]
        self.assertIn("text/event-stream", headers["Accept"])
        self.assertTrue(body["stream"])
        self.assertEqual(body["stream_options"], {"include_usage": True})

    def test_text_is_delivered_before_the_reply_ends(self):
        seen = threading.Event()

        def blocks():
            yield sse(chunk("First"), done=False)
            self.assertTrue(seen.wait(4))
            yield sse(chunk(" last", finish="stop"))
        reply = self.complete(blocks(), on_text=lambda text: seen.set())
        self.assertEqual(reply, {"text": "First last", "calls": []})

    def test_json_fallback_and_plain_requests(self):
        self.type = "application/json"
        body = json.dumps({"choices": [{"message": {"content": "Whole"}}], "usage": USAGE}).encode()
        self.assertEqual(self.complete(body)["text"], "Whole")
        self.assertEqual(self.pieces, [])
        self.complete(on_text=None)
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("stream", self.requests[1][1])
        self.assertEqual(self.requests[1][0]["Accept"], "application/json")

    def test_done_is_optional_and_ends_without_waiting_for_close(self):
        end = chunk("Hi", finish="stop")
        self.assertEqual(self.complete(sse(end, done=False))["text"], "Hi")
        self.assertEqual(self.complete(sse(end, done=False).rstrip())["text"], "Hi")
        release = threading.Event()
        self.addCleanup(release.set)

        def blocks():
            yield sse(end)
            release.wait(10)
        started = time.monotonic()
        self.assertEqual(self.complete(blocks())["text"], "Hi")
        self.assertLess(time.monotonic() - started, 3)

    def test_incomplete_streams_never_return_an_action(self):
        call = chunk(calls=[part("{}", name="inspect", id="a")])
        end = chunk(finish="tool_calls")
        for blocks in (b"", sse(call), sse(call, done=False)):
            self.fails(blocks, "incomplete")
        self.extra = 1
        self.fails(sse(call, end, done=False), "incomplete")
        self.fails([sse(call, end, done=False)], "communicate")

    def test_invalid_streams_are_rejected_once(self):
        good = chunk(calls=[part("{}", name="inspect", id="a")])
        end = chunk(finish="tool_calls")
        for events in (
            ["text"], [{}], [{"choices": [chunk()["choices"][0]] * 2}],
            [{"choices": [{"index": 1, "delta": {"content": "x"}}]}],
            [chunk(5)], [chunk("x", finish="stop"), chunk("late")],
            [good, end, good], [end, chunk(finish="stop")],
            [good, chunk(calls=[part("{}", id="b")]), end],
            [good, chunk(calls=[part("", name="other")]), end],
            [chunk(calls=[part("{}", index=True, name="inspect")])],
            [chunk(calls=[part("{}", index=providers.MAX_TOOL_CALLS, name="inspect")])],
            [chunk(calls=[part({}, name="inspect")])],
            [chunk(calls=[part("{}", name="inspect", type="custom")])],
        ):
            with self.subTest(events=events):
                self.fails(sse(*events), "invalid stream")
        self.fails(b"data: \xff\n\n", "communicate|invalid")
        self.fails(b"data: {\n\n", "invalid stream")
        self.fails(sse(chunk(calls=[part("{}", index=1, name="inspect")]), end), "incomplete")
        for name, arguments in (("other", "{}"), ("inspect", "[]"), ("inspect", '{"a":'), ("inspect", '{"a":1e999}')):
            self.fails(sse(chunk(calls=[part(arguments, name=name)]), end), "invalid or incomplete")

    def test_provider_errors_do_not_leak_details(self):
        for blocks in (sse(chunk("x"), {"error": {"message": "secret"}}), b"event: error\ndata: secret\n\n"):
            self.assertNotIn("secret", str(self.fails(blocks, "reported an error")))

    def test_truncated_generation_keeps_final_usage_only(self):
        for reason in ("length", "content_filter", "abort"):
            error = self.fails(sse(chunk("x", finish=reason, usage=USAGE)), "incomplete")
            self.assertEqual(error.usage["output"], 4)
        self.assertIsNone(self.fails(sse(chunk("x", usage=USAGE)), "incomplete").usage)

    def test_limits_and_total_deadline(self):
        with patch.object(providers, "MAX_RESPONSE_BYTES", 5):
            self.fails(sse(chunk("abc"), chunk("def", finish="stop")), "size limit")
        with patch.object(providers, "MAX_STREAM_BYTES", 50):
            self.fails(b": wait\n" * 20, "size limit")

        def drip():
            for _ in range(40):
                yield b": wait\n\n"
                time.sleep(.05)
        started = time.monotonic()
        self.fails(drip(), "timed out", timeout=.3)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_http_rejection_is_not_resubmitted(self):
        for status, kind in ((400, providers.ProviderError), (429, providers.TransientProviderError)):
            self.status = status
            with self.assertRaisesRegex(kind, f"HTTP {status}"):
                self.complete(b"private")
        self.assertEqual(len(self.requests), 2)

    def test_other_transports_refuse_streaming(self):
        for provider, options in (("openai", {"key": "k"}), ("anthropic", {"key": "k"}), ("local", {"model_socket": "x"})):
            with self.assertRaisesRegex(ValueError, "Streaming"):
                providers.complete(provider, "demo", [], [], on_text=print, **options)


class PartialTests(unittest.TestCase):
    def setUp(self):
        self.task = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run_info = dict(provider="local", conversation=True, state="thinking", step=1, reply_id="a")
        self.path = self.task / agent_stream.NAME

    def read(self, **changes):
        return agent_stream.read(self.task, {**self.run_info, **changes})

    def test_scope_staleness_and_close(self):
        self.assertEqual(self.read(), "")
        self.assertEqual(agent_stream.read(self.task, None), "")
        stream = agent_stream.Publisher(self.task, self.run_info)
        stream("Hello")
        self.assertEqual(self.read(), "Hello")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        for changes in ({"step": 2}, {"reply_id": "b"}, {"state": "failed"}, {"state": "working"},
                        {"question": "Which?"}, {"provider": "peer"}, {"conversation": False}, {"stream": False}):
            self.assertEqual(self.read(**changes), "", changes)
        stream.close()
        self.assertEqual(self.read(), "")
        with self.assertRaises(providers.ProviderError):
            stream("late")
        self.assertEqual(list(self.task.iterdir()), [])

    def test_throttle_bound_and_later_event_flushes_tail(self):
        with patch.object(agent_stream, "time") as clock:
            clock.monotonic.return_value = 10
            stream = agent_stream.Publisher(self.task, self.run_info)
            stream("a")
            stream("b")
            self.assertEqual(self.read(), "a")
            clock.monotonic.return_value = 11
            stream("")
            self.assertEqual(self.read(), "ab")
            clock.monotonic.return_value = 12
            stream("🦊" * agent_stream.LIMIT)
            self.assertEqual(len(self.read()), agent_stream.LIMIT)
            clock.monotonic.return_value = 13
            stream("more")
            self.assertEqual(len(self.read()), agent_stream.LIMIT)

    def test_unsafe_and_damaged_files_are_ignored(self):
        valid = json.dumps([[1, "a"], "text"])
        for content in ("", "{}", "[]", "3", json.dumps([[1, "a"], 5]), " " * agent_stream.MAX_FILE_BYTES + valid):
            self.path.write_text(content)
            self.path.chmod(0o600)
            self.assertEqual(self.read(), "")
        self.path.write_text(valid)
        self.assertEqual(self.read(), "text")
        self.path.chmod(0o644)
        self.assertEqual(self.read(), "")
        self.path.chmod(0o600)
        target = self.task / "elsewhere"
        self.path.rename(target)
        self.path.symlink_to(target)
        self.assertEqual(self.read(), "")
        self.path.unlink()
        os.mkfifo(self.path, 0o600)
        self.assertEqual(self.read(), "")

    def test_write_failure_does_not_interrupt_the_reply(self):
        stream = agent_stream.Publisher(self.task, self.run_info)
        with patch.object(agent_stream.os, "open", side_effect=OSError):
            stream("Hello")
        self.assertEqual(self.read(), "")


class AgentStreamTests(Server):
    def setUp(self):
        super().setUp()
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (base / "repo").mkdir()
        self.owner = Controller(base / "repo", state_dir=base / "state", allow_input=True)
        self.key = "a" * 24
        self.task = self.owner.tasks / self.key
        self.task.mkdir()
        (self.task / "status.json").touch()
        self.owner.status = Mock(return_value=dict(state="running", expires_at=time.time() + 60))
        self.info = dict(conversation=True, model="demo", prompt="Fix it", provider="local",
                         step=0, limit=3, state="waiting", events=[])
        self.runner = agent.Agent(self.owner, self.key, self.info, {"key": "", "endpoint": self.endpoint})
        self.action = self.enterContext(patch.object(agent.coding, "action", return_value={"ok": True}))

    def partial(self, expected):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            run = json.loads((self.task / "agent.json").read_bytes())
            if agent_stream.read(self.task, run) == expected:
                return True
            time.sleep(.01)
        return False

    def finish(self):
        return sse(chunk(calls=[part('{"summary":"Done"}', name="finish")]), chunk(finish="tool_calls"))

    def test_partial_is_visible_and_action_waits_for_the_end(self):
        observed = []

        def blocks():
            yield sse(chunk("Finishing"), chunk(calls=[part('{"summary":"Done"}', name="finish")]), done=False)
            observed.append((self.partial("Finishing"), self.action.call_count))
            yield sse(chunk(finish="tool_calls"))
        self.blocks = blocks()
        self.runner.run()
        self.assertEqual(observed, [(True, 0)])
        self.assertEqual(self.info["state"], "finished")
        self.action.assert_called_once_with(self.owner, self.key, "finish")
        self.assertFalse((self.task / agent_stream.NAME).exists())
        self.assertEqual(len(self.requests), 1)

    def test_redirect_during_stream_discards_the_action(self):
        def blocks():
            yield sse(chunk("Wrong way"), done=False)
            self.partial("Wrong way")
            conversation.send(self.owner, self.key, self.info["reply_id"], "Stop there")
            self.blocks = self.finish()
            yield sse(chunk(calls=[part('{"command":"echo no"}', name="guest_exec")]), chunk(finish="tool_calls"))
        self.blocks = blocks()
        self.runner.run()
        self.action.assert_called_once_with(self.owner, self.key, "finish")
        self.assertEqual(self.requests[1][1]["messages"][-1]["content"], "Stop there")

    def test_broken_stream_fails_without_action_or_resubmission(self):
        self.blocks = sse(chunk("Trying", calls=[part('{"command":"echo no"}', name="guest_exec")]), done=False)
        self.runner.run()
        self.assertEqual(self.info["state"], "failed")
        self.action.assert_not_called()
        self.assertEqual(len(self.requests), 1)
        self.assertFalse((self.task / agent_stream.NAME).exists())

    def test_stop_clears_partial_and_aborts_the_request(self):
        def blocks():
            yield sse(chunk("Working"), done=False)
            self.partial("Working")
            (self.task / "agent.stop").touch()
            for _ in range(300):
                yield sse(chunk("x" * 1000), done=False)
                time.sleep(.01)
        self.blocks = blocks()
        self.runner.run()
        self.assertEqual(self.info["state"], "stopped")
        self.assertFalse((self.task / agent_stream.NAME).exists())
        self.assertTrue(self.disconnected.wait(2))
        self.assertFalse((self.task / agent_stream.NAME).exists())
        self.action.assert_not_called()

    def test_only_local_http_conversations_stream(self):
        with patch.object(providers, "complete", return_value={"text": "", "calls": [
                {"name": "finish", "arguments": {"summary": "Done"}}]}) as complete:
            for changes, expected in (({}, True), ({"conversation": False}, False), ({"stream": False}, False),
                                      ({"provider": "openai"}, False), ({"provider": "device"}, False)):
                self.info.update(dict(provider="local", conversation=True, stream=True, step=0) | changes)
                with patch.object(agent.device, "serve") as serve:
                    serve.return_value.__enter__.return_value = "model.sock"
                    self.runner.run()
                self.assertEqual("on_text" in complete.call_args.kwargs, expected, changes)


if __name__ == "__main__":
    unittest.main()
