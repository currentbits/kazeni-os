"""Exercise the Mission Control API without launching a VM."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kazeni import agent, workspaces
from kazeni.controller import Controller, record
from kazeni.mission import Mission, PATCH_LIMIT


class MissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "project with spaces"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.state = self.root / "state"
        self.records = Controller(self.repo, state_dir=self.state)
        self.mission = Mission(self.repo, state_dir=self.state)

    def task(self, task_id="a" * 24, **changes):
        path = self.records.tasks / task_id
        path.mkdir()
        data = {"id": task_id, "state": "closed", "outcome": "success",
                "mode": "coding", "created_at": 1}
        record(path, data, **changes)
        return path, data

    def test_requires_worktree_and_resolves_subdirectory(self):
        nested = self.repo / "subdirectory"
        nested.mkdir()
        self.assertEqual(Mission(nested, state_dir=self.state).repo, self.repo)
        with self.assertRaises(ValueError):
            Mission(self.root, state_dir=self.state)

    def test_history_refresh_reuses_only_unchanged_closed_snapshots(self):
        path, data = self.task()
        (path / "title").write_text("First")
        history = path / "agent.json"
        history.write_text(json.dumps(dict(state="finished", events=[{"text": "original"}])))
        with patch.object(agent, "snapshot", wraps=agent.snapshot) as snapshot:
            self.mission.tasks()[0]["agent"]["events"][0]["text"] = "Changed in UI"
            self.assertEqual(self.mission.tasks()[0]["agent"]["events"][0]["text"], "original")
            self.assertEqual(snapshot.call_count, 1)
            (path / "title").write_text("Updated")
            self.assertEqual(self.mission.tasks()[0]["title"], "Updated")
            history.write_text(json.dumps(dict(state="stopped", events=[])))
            self.assertEqual(self.mission.tasks()[0]["agent"]["state"], "stopped")
            history.unlink()
            self.assertNotIn("agent", self.mission.tasks()[0])
            self.assertEqual(snapshot.call_count, 4)
            (path / "status.json").unlink()
            self.assertEqual(self.mission.tasks(), [])
            self.assertFalse(self.mission._closed)

    def test_cached_status_invalidates_on_replacement_and_isolated_from_ui_edits(self):
        path, data = self.task(children=["original"])
        self.task("b"*24, mode="ci")
        owner = self.mission._owner
        with patch.object(owner, "status", wraps=owner.status) as status:
            first, = self.mission.tasks()
            first["children"].clear()
            refreshed, = self.mission.tasks()
            self.assertEqual(refreshed["children"], ["original"])
            self.assertEqual(status.call_count, 2)
            record(path, data, outcome="failed")
            refreshed, = self.mission.tasks()
            self.assertEqual(refreshed["outcome"], "failed")
            self.assertEqual(status.call_count, 3)
            (path / "status.json").unlink()
            self.assertEqual(self.mission.tasks(), [])
            self.assertNotIn(path.name, self.mission._history)

    def test_only_send_reviewed_notes_to_the_selected_workspace(self):
        ws = workspaces.create(self.mission, "Roadmap")
        ws = workspaces.save_memory(self.mission, ws["id"], "Only for this task", ws["revision"])
        settings = dict(prompt="Write a plan", provider="local", model="demo", workspace_id=ws["id"])
        with patch.object(self.mission, "launch", return_value={"id": "a"*24}) as launch, \
                patch.object(agent, "start") as start:
            self.mission.launch_agent("", 600, **settings)
            self.assertEqual(start.call_args.kwargs["prompt"], settings["prompt"])
            self.mission.launch_agent("", 600, **settings, memory=ws["memory"])
            self.assertTrue(start.call_args.kwargs["prompt"].endswith(ws["memory"]))
            self.assertNotIn("memory", start.call_args.kwargs)
            self.assertEqual(launch.call_args.kwargs["workspace_id"], ws["id"])
            workspaces.save_memory(self.mission, ws["id"], "Changed", ws["revision"])
            with self.assertRaisesRegex(ValueError, "changed"):
                self.mission.launch_agent("", 600, **settings, memory=ws["memory"])
            with self.assertRaisesRegex(ValueError, "changed"):
                self.mission.launch_fleet("", 600, ["A", "B"], **settings, memory=ws["memory"])
            self.assertEqual(launch.call_count, 2)

    def test_launches_multiple_independent_tasks_and_reloads_titles(self):
        controllers = []

        def submit(controller):
            self.assertIsNone(controller.task_id)
            controllers.append(controller)
            path, data = self.task(f"{len(controllers):024x}", created_at=len(controllers),
                                   mode="coding" if controller.coding else "report")
            if controller.coding:
                controller.task_id = path.name
            return data

        with patch.object(Controller, "submit", autospec=True, side_effect=submit):
            self.mission.launch("coding", "  First task  ", 60, window=True)
            self.mission.launch("coding", "", 120)
            self.mission.launch("report", "Git report", 90)
            with self.assertRaises(ValueError):
                self.mission.launch("unknown", "", 90)
            with self.assertRaises(ValueError):
                self.mission.launch("report", "", 0)
        self.assertEqual([(c.coding, c.lease, c.window) for c in controllers],
                         [(True, 60, True), (True, 120, False), (False, 90, False)])
        reopened = Mission(self.repo, state_dir=self.state)
        self.assertEqual([task.get("title") for task in reopened.tasks()],
                         ["Git report", None, "First task"])

    def test_routes_actions_to_owner_and_restricts_input_operations(self):
        path, _ = self.task()
        with patch("kazeni.mission.coding.action", return_value={"ok": True}) as action:
            for operation, args, expected, params in [
                (self.mission.decide, ("tree", True), "approve", {"package": "tree"}),
                (self.mission.decide, ("tree", False), "deny", {"package": "tree"}),
                (self.mission.finish, (), "finish", {}),
                (self.mission.input, ("key",), "key", {"key": "super+k"}),
                (self.mission.execute, ("git status",), "exec", {"command": "git status"}),
            ]:
                kwargs = params if expected == "key" else {}
                self.assertEqual(operation(path.name, *args, **kwargs), {"ok": True})
                owner = action.call_args.args[0]
                self.assertTrue(owner.allow_input)
                self.assertFalse(owner.coding)
                action.assert_called_with(owner, path.name, expected, **params)
            with self.assertRaises(ValueError):
                self.mission.input(path.name, "exec", command="true")
        self.assertEqual(self.mission.cancel(path.name)["state"], "closed")

    def test_artifacts_check_scope_and_bound_patch_reads(self):
        path, _ = self.task()
        self.assertIsNone(self.mission.screenshot(path.name))
        with self.assertRaises(LookupError):
            self.mission.screenshot("c" * 24)
        (path / "desktop.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertEqual(self.mission.screenshot(path.name), b"\x89PNG\r\n\x1a\n")
        artifact = path / "report.patch"
        artifact.write_bytes(b"x" * PATCH_LIMIT)
        self.assertEqual(self.mission.patch(path.name), artifact.read_bytes())
        artifact.write_bytes(b"x" * (PATCH_LIMIT + 1))
        with self.assertRaises(ValueError):
            self.mission.patch(path.name)
        failed, _ = self.task("b" * 24, outcome="failed")
        (failed / "report.patch").touch()
        with self.assertRaises(ValueError):
            self.mission.patch(failed.name)

    def test_restore_pins_reviewed_patch_original_commit_and_private_manual_session(self):
        commit = "d"*40
        path, data = self.task(outcome="failed", commit=commit, checkpoint_bytes=4, checkpoint_at=1,
                               pending_package="tree", workspace_id="7"*32, fleet_id="e"*24)
        saved = path / "checkpoint.patch"
        saved.write_bytes(b"edit")
        with patch.object(Controller, "prepare", return_value=commit) as prepare, \
                patch.object(Controller, "_start", autospec=True) as start:
            for wrong_commit, wrong_patch in [("a"*40, b"edit"), (commit, b"else")]:
                with self.assertRaisesRegex(ValueError, "changed"):
                    self.mission.recover(path.name, wrong_commit, wrong_patch)
            prepare.assert_not_called()
            self.mission.recover(path.name, commit, b"edit")
            prepare.assert_called_once_with(commit)
            control = start.call_args.args[0]
            self.assertTrue(control.coding)
            self.assertEqual(control.lease, 900)
            self.assertEqual(start.call_args.kwargs, dict(restore=b"edit", fleet={
                "workspace_id": "7"*32, "restored_from": path.name}))
        saved.unlink()
        saved.symlink_to(path / "status.json")
        with self.assertRaises(OSError):
            self.mission.recovery_patch(path.name)
        saved.unlink()
        saved.write_bytes(b"edit")
        self.mission.discard_checkpoint(path.name)
        self.assertFalse(saved.exists())
        self.assertNotIn("checkpoint_at", self.mission.tasks()[0])

    def test_live_preview_checks_timestamp_and_project(self):
        path, _ = self.task()
        frame = path / "desktop.png"
        data = b"capture"
        frame.write_bytes(data)
        captured = frame.stat().st_mtime
        self.assertEqual(self.mission.live_preview(path.name, captured), (captured, data))
        self.assertIsNone(self.mission.live_preview(path.name, captured + 1))

        second = self.root / "other-project"
        subprocess.run(["git", "init", "-q", second], check=True)
        other = Mission(second, state_dir=self.state)
        with self.assertRaises(LookupError):
            other.live_preview(path.name, captured)

    def test_mcp_configuration_is_scoped_and_input_is_opt_in(self):
        path, _ = self.task()
        config = json.loads(self.mission.mcp_config(path.name))["mcpServers"]["kazeni"]
        self.assertTrue(Path(config["command"]).is_file())
        self.assertEqual(config["args"],
                         [str(self.repo), "--allow-code", "--task", path.name,
                          "--state-dir", str(self.state)])
        self.assertIn("--allow-input", self.mission.mcp_config(path.name, allow_input=True))
        report, _ = self.task("b" * 24, mode="report")
        with self.assertRaises(ValueError):
            self.mission.mcp_config(report.name)
