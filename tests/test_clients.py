"""Verify client exports with Kazeni's real stdio servers and no VM."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import fcntl
import io
import json
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from kazeni import clients, compute_pool
from kazeni.controller import Controller, record
from kazeni.mission import Mission


class ClientTests(unittest.TestCase):
    def setUp(self):
        checkout = tempfile.TemporaryDirectory()
        self.addCleanup(checkout.cleanup)
        self.root = Path(checkout.name)
        self.repo = self.root / "project with 'quotes' and spaces"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.state = self.root / "private state"
        self.owner = Controller(self.repo, state_dir=self.state)
        self.mission = Mission(self.repo, state_dir=self.state)
        self.task = "a" * 24
        self.other = "b" * 24
        self.report = "c" * 24
        for task_id, mode in ((self.task, "coding"), (self.other, "coding"), (self.report, "report")):
            directory = self.owner.tasks / task_id
            directory.mkdir()
            record(directory, {"id": task_id, "mode": mode, "state": "closed",
                               "outcome": "success", "created_at": 1})

    def call(self, server, method, params=None):
        request = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            request["params"] = params
        result = subprocess.run(
            [server["command"], *server["args"]], cwd=self.root, timeout=5, check=True,
            input=json.dumps(request) + "\n", text=True, capture_output=True,
        )
        return json.loads(result.stdout)["result"]

    def open_session(self, state="running"):
        directory = self.owner.tasks / self.task
        lock = (directory / "owner").open("wb")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record(directory, {"id": self.task, "mode": "coding", "state": state, "created_at": 1})

    def test_t3_server_is_bound_to_the_selected_task(self):
        servers = json.loads(clients.config(self.mission, self.task, "t3"))["mcpServers"]
        self.assertEqual(list(servers), ["kazeni"])
        spec = servers["kazeni"]
        self.assertNotIn("--allow-input", spec["args"])
        tools = self.call(spec, "tools/list")["tools"]
        self.assertIn("guest_exec", {tool["name"] for tool in tools})
        self.assertNotIn("desktop_click", {tool["name"] for tool in tools})
        tasks = self.call(spec, "tools/call", {"name": "list_tasks", "arguments": {}})
        self.assertIn(self.task, json.dumps(tasks))
        self.assertNotIn(self.other, json.dumps(tasks))

    def test_solenta_fields_and_read_only_ci(self):
        coding, ci = json.loads(clients.config(self.mission, self.task, "solenta",
                                               allow_input=True, with_ci=True))
        self.assertEqual((coding["name"], coding["transport"]), ("kazeni", "stdio"))
        self.assertIn("--allow-input", coding["args"])
        self.assertEqual((ci["name"], ci["transport"]), ("kazeni-ci", "stdio"))
        tools = self.call(ci, "tools/list")["tools"]
        self.assertEqual({tool["name"] for tool in tools},
                         {"ci_plan", "ci_import", "ci_list", "ci_images", "ci_caches", "ci_containers", "ci_status",
                          "ci_logs", "ci_artifact"})

    def commit(self):
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                        "commit", "-q", "--allow-empty", "-m", "New revision"], check=True)
        return subprocess.check_output(["git", "-C", self.repo, "rev-parse", "HEAD"], text=True).strip()

    def test_pool_check_exports_only_preview_without_contacting_workers(self):
        commit = self.commit()
        (self.repo / "private-note").write_text("private draft")
        parser = argparse.ArgumentParser()
        parser.add_argument("--repo", type=Path)
        compute_pool.configure(parser.add_subparsers())
        args = parser.parse_args(["--repo", str(self.repo), "pool", "--state-dir", str(self.state), "check-client"])
        output = io.StringIO()
        with redirect_stdout(output), patch.object(compute_pool, "_probe", side_effect=AssertionError):
            self.assertEqual(compute_pool.main(args), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["commit"], commit)
        self.assertEqual(result["tools"], ["kazeni_pool_preview"])
        self.assertIn("uncommitted", " ".join(result["next_steps"]))
        self.assertNotIn("private-note", output.getvalue())
        server = result["configuration"]["mcpServers"]["kazeni-pool"]
        self.assertNotIn("--tasks", server["args"])
        self.assertIn(str(self.state), server["args"])
        preview = self.call(server, "tools/call", {"name": "kazeni_pool_preview", "arguments": {}})
        self.assertEqual(preview["structuredContent"]["commit"], commit)
        self.assertTrue(preview["structuredContent"]["dirty"])
        self.assertFalse(compute_pool.status(self.mission)["enabled"])

    def test_pool_task_check_needs_current_approval_and_never_resumes_work(self):
        self.commit()
        with self.assertRaisesRegex(clients.PreflightError, "controller model"):
            clients.check_pool_client(self.mission, tasks=True)
        policy = compute_pool.review(self.mission, [], local_model="private-model")
        compute_pool.enable(self.mission, policy["review"])
        result = clients.check_pool_client(self.mission, tasks=True)
        spec = result["configuration"]["mcpServers"]["kazeni-pool"]
        self.assertIn("--tasks", spec["args"])
        self.assertEqual(set(result["tools"]), {"kazeni_pool_" + action for action in
                                                ("preview", "submit", "status", "list", "cancel", "patch")})
        self.assertFalse((self.owner.tasks / "pool-jobs").exists())
        self.assertNotIn(policy["review"], str(result))
        self.assertNotIn("private-model", str(result))
        self.commit()
        with self.assertRaisesRegex(clients.PreflightError, "this commit"):
            clients.check_pool_client(self.mission, tasks=True)
        self.assertIn("changed", " ".join(clients.check_pool_client(self.mission)["next_steps"]))

    def test_pool_check_rejects_unexpected_permissions(self):
        with patch.object(clients, "_inspect_server", return_value=({"kazeni_pool_preview", "guest_exec"}, None)):
            with self.assertRaisesRegex(clients.PreflightError, "permissions"):
                clients.check_pool_client(self.mission)

    def test_terminal_exports_preserve_argument_boundaries(self):
        self.mission.repo = self.root / '🦊 "quoted" \\ tab\t\x7f'
        with patch.object(self.mission, "mcp_config", return_value=json.dumps(
                {"mcpServers": {"kazeni": {"command": "/bin/bash", "args": [str(self.mission.repo)]}}})):
            codex = tomllib.loads(clients.config(self.mission, self.task, "codex", with_ci=True))
            claude = json.loads(clients.config(self.mission, self.task, "claude", with_ci=True))
        self.assertEqual(codex["mcp_servers"], claude["mcpServers"])
        self.assertEqual(codex["mcp_servers"]["kazeni"]["args"], [str(self.mission.repo)])

    def test_terminal_launcher_uses_an_argument_vector(self):
        with patch("shutil.which", side_effect=lambda name: "/opt/my tools/" + name):
            self.assertEqual(clients.launcher("codex"), ("/opt/my tools/foot", ("-e", "/opt/my tools/codex")))
        with patch("shutil.which", return_value=None):
            self.assertIsNone(clients.launcher("claude"))

    def test_invalid_export_does_not_create_new_session(self):
        for task_id, client, error in ((self.report, "t3", ValueError),
                                       (self.task, "unknown", ValueError),
                                       ("d" * 24, "solenta", LookupError)):
            with self.subTest(task=task_id, client=client), self.assertRaises(error):
                clients.config(self.mission, task_id, client)

    def test_preflight_checks_real_servers_and_the_selected_permissions(self):
        self.open_session()
        for client, allow_input, with_ci in (("t3", False, False), ("solenta", True, True),
                                             ("codex", False, True), ("claude", True, False)):
            with self.subTest(client=client):
                self.assertEqual(clients.preflight(self.mission, self.task, client, allow_input=allow_input,
                                                   with_ci=with_ci), "running")

    def test_preflight_rejects_closed_or_differently_scoped_sessions(self):
        rendered = clients.config(self.mission, self.task, "t3")
        with self.assertRaisesRegex(clients.PreflightError, "no longer open"):
            clients.preflight(self.mission, self.task, "t3")
        self.open_session("provisioning")
        self.assertEqual(clients.preflight(self.mission, self.task, "t3"), "provisioning")
        with patch.object(clients, "config", return_value=rendered):
            with self.assertRaisesRegex(clients.PreflightError, "selected coding session"):
                clients.preflight(self.mission, self.other, "t3")

    def test_preflight_rejects_tools_exceeding_selected_grants(self):
        self.open_session()
        rendered = clients.config(self.mission, self.task, "t3", allow_input=True)
        with patch.object(clients, "config", return_value=rendered):
            with self.assertRaisesRegex(clients.PreflightError, "selected permissions"):
                clients.preflight(self.mission, self.task, "t3")
        coding, ci = json.loads(clients.config(self.mission, self.task, "solenta", with_ci=True))
        ci["args"].append("--allow-run")
        with patch.object(clients, "config", return_value=json.dumps([coding, ci])):
            with self.assertRaisesRegex(clients.PreflightError, "read-only CI access"):
                clients.preflight(self.mission, self.task, "solenta", with_ci=True)

    def test_preflight_times_out_and_strips_provider_credentials(self):
        spec = {
            "command": "/bin/bash",
            "args": ["-c", 'if [[ -v OPENAI_API_KEY ]]; then exit 1; fi; exec /bin/sleep 30'],
        }
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}):
            with self.assertRaisesRegex(clients.PreflightError, "timed out"):
                clients._inspect_server("kazeni", spec, self.task, timeout=0.1)

    def test_cli_parser_and_error_output(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--repo", type=Path)
        clients.configure(parser.add_subparsers())
        argv = ["--repo", str(self.repo), "clients", "t3"]
        flags = ["--state-dir", str(self.state), "--with-ci"]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(clients.main(parser.parse_args([*argv, self.task, *flags])), 0)
        self.assertIn("kazeni-ci", json.loads(output.getvalue())["mcpServers"])
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(clients.main(parser.parse_args([*argv, self.report, *flags])), 1)
        self.assertIn("Expected a coding task", errors.getvalue())


class LauncherTests(unittest.TestCase):
    def test_detects_desktop_entry_without_parsing_its_command(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "applications"
            directory.mkdir()
            entry = directory / "t3-code.desktop"
            entry.write_text("[Desktop Entry]\nName=T3 Code\nExec=t3-code\n")
            with patch.dict("os.environ", {"XDG_DATA_HOME": root}), patch(
                "kazeni.clients.shutil.which", return_value="/usr/bin/gio"
            ):
                self.assertEqual(clients.launcher("t3"), ("/usr/bin/gio", ("launch", str(entry))))

    def test_executable_detection_does_not_use_t3_cli(self):
        with patch("kazeni.clients.shutil.which", side_effect=lambda name: "/bin/t3" if name == "t3" else None):
            self.assertIsNone(clients.launcher("t3"))
