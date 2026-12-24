import json
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

from kazeni import agent, budget, peers, providers, shared_model, usage
from kazeni.mission import Mission


class SharedModel(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = self.root / "project"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.worker = Mission(repo, state_dir=self.root / "worker")
        self.controller = Mission(repo, state_dir=self.root / "controller")
        client_cert, client_pin = peers.identity(self.controller)
        self.worker_cert, self.worker_pin = peers.identity(self.worker)
        self.listener = self.serve(peers.server(self.worker, port=0, loopback=True))
        self.register_worker()
        peers.register(self.worker, "laptop", client_cert, client_pin,
                       scopes=["view", "manage", "approve", "control"])

        self.requests = []
        self.entered, self.release = Event(), Event()
        self.blocked = self.trickle = False
        self.status = 200
        self.answer = {"choices": [{"message": {"content": "Answer"}}],
                       "usage": {"prompt_tokens": 2, "completion_tokens": 1}}
        test = self

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.requests.append((self.path, dict(self.headers), body))
                test.entered.set()
                if test.blocked:
                    test.release.wait(3)
                raw = json.dumps(test.answer).encode()
                self.send_response(test.status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    if test.trickle:
                        for byte in raw:
                            self.wfile.write(bytes([byte]))
                            time.sleep(0.02)
                    else:
                        self.wfile.write(raw)
                except OSError:
                    pass

        model = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), Model))
        self.endpoint = f"http://127.0.0.1:{model.server_port}/v1"

    def serve(self, server):
        self.enterContext(server)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def register_worker(self, name="builder", listener=None):
        port = (listener or self.listener).server_address[1]
        peers.register(self.controller, name, self.worker_cert, self.worker_pin,
                       address="127.0.0.1", port=port, loopback=True)

    def grant(self, **options):
        settings = {"endpoint": self.endpoint, **options}
        return shared_model.grant(self.worker, "laptop", "model", **settings)

    def ask(self, name="builder", model="model", prompt="Private request"):
        return shared_model.ask(self.controller, name, model, prompt)

    def test_explicit_inbound_grant_only(self):
        self.assertEqual(shared_model.list_grants(self.worker), {})
        with self.assertRaises(providers.ProviderError):
            self.ask()
        with self.assertRaises(ValueError):
            shared_model.grant(self.controller, "builder", "model")
        for endpoint in ("https://127.0.0.1/v1", "http://example.org/v1", "http://127.0.0.1@other/v1"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                self.grant(endpoint=endpoint)
        self.assertEqual(self.requests, [])
        grant = self.grant()
        self.assertEqual(shared_model.list_grants(self.worker), {"laptop": grant})
        with self.assertRaises(providers.ProviderError):
            self.ask(model="arbitrary")
        request = {"op": shared_model.OP, "model": "model",
                   "messages": [{"role": "user", "content": "Hello"}], "tools": []}
        for field in ("key", "endpoint", "headers"):
            with self.subTest(field=field):
                self.assertFalse(peers.call(self.controller, "builder", {**request, field: "private"})["ok"])
        self.assertEqual(self.requests, [])

    def test_prompt_usage_and_privacy_over_pinned_tls(self):
        self.grant()
        # Deep enough to exceed the ordinary peer request limit.
        prompt = "非公開" * 1500
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            reply = self.ask(prompt=prompt)
        self.assertEqual(reply["text"], "Answer")
        self.assertEqual(reply["usage"], {"input": 2, "output": 1, "pricing": {"input": 2, "output": 1}})
        self.assertEqual(len(self.requests), 1)
        path, headers, body = self.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(body, {"model": "model", "max_tokens": providers.MAX_OUTPUT_TOKENS,
                                "messages": [{"role": "user", "content": prompt}]})
        for file in self.worker.state_dir.rglob("*"):
            if file.is_file():
                self.assertNotIn(prompt.encode(), file.read_bytes())
                self.assertNotIn(b"Answer", file.read_bytes())

    def test_cli_grant_ask_list_and_revoke(self):
        def run(mission, *args, stdin=b""):
            return subprocess.run(
                [sys.executable, "-m", "kazeni", "--repo", str(mission.repo), "shared-model",
                 "--state-dir", str(mission.state_dir), *args],
                input=stdin, capture_output=True, timeout=5,
            )

        result = run(self.worker, "grant", "laptop", "--model", "model", "--endpoint", self.endpoint)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run(self.worker, "list")
        self.assertEqual(json.loads(result.stdout)["laptop"]["model"], "model")
        result = run(self.controller, "ask", "builder", "--model", "model", "--prompt-file", "-",
                     stdin=b"prompt from stdin")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["text"], "Answer")
        self.assertEqual(self.requests[0][2]["messages"][0]["content"], "prompt from stdin")
        result = run(self.worker, "revoke", "laptop")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run(self.controller, "ask", "builder", "--model", "model", "--prompt-file", "-", stdin=b"new prompt")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(len(self.requests), 1)

    def test_candidate_certificate_is_pinned_before_prompt(self):
        self.grant()
        peers.revoke(self.controller, "builder")
        other_cert, other_pin = peers.identity(self.controller)
        peers.register(self.controller, "builder", other_cert, other_pin, address="127.0.0.1",
                       port=self.listener.server_address[1], loopback=True)
        with self.assertRaises(providers.ProviderError):
            self.ask()
        self.assertEqual(self.requests, [])

    def test_concurrency_and_revoke_while_generating(self):
        self.grant()
        other_listener = self.serve(peers.server(self.worker, port=0, loopback=True))
        self.register_worker("alternate", other_listener)
        self.blocked = True
        with ThreadPoolExecutor() as pool:
            pending = pool.submit(self.ask)
            self.assertTrue(self.entered.wait(2))
            with self.assertRaises(providers.TransientProviderError) as caught:
                self.ask(name="alternate")
            self.assertTrue(caught.exception.rejected)
            shared_model.revoke(self.worker, "laptop")
            self.assertEqual(shared_model.list_grants(self.worker), {})
            self.grant()
            self.release.set()
            with self.assertRaises(providers.ProviderError):
                pending.result(timeout=3)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.ask()["text"], "Answer")

    def test_backend_failures_and_bounded_requests(self):
        self.grant()
        owner = self.controller._owner
        binding = shared_model.bind(owner, "builder")
        with self.assertRaisesRegex(providers.ProviderError, "size limit"):
            shared_model.complete(owner, "builder", "model",
                                  [{"role": "user", "content": "x" * shared_model.REQUEST_LIMIT}], [], binding)
        self.assertEqual(self.requests, [])
        self.status = 302
        self.answer = {"error": "private backend diagnostic"}
        with self.assertRaises(providers.ProviderError) as caught:
            self.ask()
        self.assertNotIn("private backend diagnostic", str(caught.exception))
        self.assertEqual(len(self.requests), 1)
        self.status = 200
        self.answer = {"choices": [{"message": {"content": "a" * shared_model.RESULT_LIMIT}}]}
        with self.assertRaises(providers.ProviderError):
            self.ask()

    def test_backend_slow_bytes_hit_wall_clock_deadline(self):
        self.grant()
        self.trickle = True
        started = time.monotonic()
        with patch.object(shared_model, "LOCAL_TIMEOUT", 0.25), self.assertRaises(providers.ProviderError):
            self.ask()
        self.assertLess(time.monotonic() - started, 2)
        self.trickle = False
        self.assertEqual(self.ask()["text"], "Answer")

    def test_agent_launch_pins_identity_and_tracks_usage_from_tool_turn(self):
        self.grant()
        owner = self.controller._owner
        reviewed = peers.destination(self.controller, "builder")
        task = owner.tasks / ("a" * 24)
        task.mkdir()
        (task / "status.json").write_text("{}")
        with patch.object(agent, "_spawn") as spawn:
            with self.assertRaises(PermissionError):
                agent.start(owner, task.name, "Task", "peer", "model", endpoint="builder",
                            expected_peer=(self.worker_pin, ("127.0.0.1", 1, True)))
            agent.start(owner, task.name, "Task", "peer", "model", endpoint="builder", expected_peer=reviewed)
        *_, info, connection = spawn.call_args.args
        self.answer["choices"][0]["message"] = {"tool_calls": [
            {"type": "function", "function": {"name": "finish", "arguments": '{"summary":"Done"}'}}]}
        usage.save_prices(self.controller, "peer", "model", {"input": "1", "output": "1"})
        budget.set_limit(owner, "1")
        worker = agent.Agent(owner, task.name, info, connection)
        with patch.object(worker, "ready"):
            result = worker.infer("peer", connection, timeout=5)
        self.assertEqual(result["calls"], [{"name": "finish", "arguments": {"summary": "Done"}}])
        self.assertEqual(result["usage"]["input"], 2)
        self.assertEqual(self.requests[0][2]["tools"][0]["function"]["name"], "guest_exec")
        peers.revoke(self.controller, "builder")
        self.register_worker()
        with self.assertRaisesRegex(providers.ProviderError, "registration changed"):
            worker.infer("peer", connection, timeout=5)
        self.assertEqual(budget.status(owner).unknown, 0)
        self.assertEqual(len(self.requests), 1)


if __name__ == "__main__":
    unittest.main()
