#!/usr/bin/env python3
"""Interrupt one disposable VM before its first action and verify the replacement."""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kazeni import vm
from kazeni.agent_memory import MemoryLibrary
from kazeni.controller import IMAGE
from kazeni.mission import Mission


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(request)
        if len(self.server.calls) == 1:
            self.server.waiting.set()
            if not self.server.release.wait(60):
                self.send_error(504)
                return
            name, args = "guest_exec", {"command": "grep -qx original note && echo recovered >> note"}
        else:
            name, args = "finish", {"summary": "Verified the original snapshot"}
        call = dict(type="function", function=dict(name=name, arguments=json.dumps(args)))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(dict(choices=[dict(message=dict(tool_calls=[call]))])).encode())


def trial(root, image, model):
    from unittest.mock import patch
    from PySide6.QtCore import Qt
    from kazeni.memory_editor import MemoryEditor
    from kazeni.mission_ui import Launch, Window, application

    repo = root / "repo"
    subprocess.run(["git", "init", "-q", repo], check=True)
    (repo / "note").write_text("original\n")
    subprocess.run(["git", "-C", repo, "add", "note"], check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
                    "commit", "-qm", "seed"], check=True)
    subprocess.run(["git", "-C", repo, "branch", "trial/source"], check=True)
    original = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()
    (repo / "note").write_text("new primary revision\n")
    subprocess.run(["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
                    "commit", "-qam", "Advance primary"], check=True)
    primary = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()
    assert primary != original
    mission = Mission(repo, state_dir=root / "state", image=image)
    library = MemoryLibrary(repo, mission.state_dir)
    selected = library.create("Note format", "Keep each line lowercase.", "Local source label")
    library.create("Separate project note", "Unselected detail")
    context = library.render([selected.id])
    app = application()
    window = Window(mission)
    window.timer.stop()
    dialog = Launch(window)
    dialog.prompt.setPlainText("Verify the note and add one line.")
    dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
    dialog.endpoint.setText(f"http://127.0.0.1:{model.server_port}/v1")
    dialog.model.setEditText("trial")
    dialog.limit.setValue(2)
    dialog.automatic_recovery.setChecked(True)
    dialog.automatic_worktree.setChecked(True)

    def choose(picker):
        picker.search.setText("Note format")
        picker.entries.item(0).setCheckState(Qt.Checked)
        assert picker.preview.toPlainText() == context
        picker.use.click()
        return picker.result()

    with patch.object(MemoryEditor, "exec", choose):
        dialog.choose_memories()
    with patch.object(Launch, "confirm_memory", return_value=True) as review:
        dialog.accept()
        review.assert_called_once_with(context)
    assert dialog.result(), dialog.problem.text()
    task = mission.launch_agent("Recovery trial", 900, source_branch="trial/source",
                                expected_commit=original, **dialog.settings)
    path = mission._owner.path(task["id"])
    interrupted = False
    try:
        until = time.monotonic() + 870
        while time.monotonic() < until:
            app.processEvents()
            status, = mission.tasks()
            assert status["id"] == task["id"] and status["expires_at"] == task["expires_at"]
            assert status["source_branch"] == "trial/source" and status["commit"] == original
            if status["state"] == "closed":
                if status["outcome"] != "success":
                    raise RuntimeError(status.get("error") or status["outcome"])
                if status["agent"]["state"] == "finished":
                    break
            if status["agent"]["state"] in ("failed", "stopped"):
                raise RuntimeError(status["agent"]["events"][-1])
            if not interrupted and model.waiting.is_set() and status["state"] == "running":
                assert status["automatic_recovery"] and len(model.calls) == 1
                prompt = model.calls[0]["messages"][1]["content"]
                assert prompt.endswith(context) and "Unselected detail" not in prompt and "Local source label" not in prompt
                (repo / "note").write_text("host draft\n")
                # Only this test's private guest monitor is ever opened.
                with vm.monitor(path / "vm") as stream:
                    vm.qmp_command(stream, "quit")
                interrupted = True
                print("Closed the trial guest during the first model request.", flush=True)
            if status.get("recovery_attempt") and not model.release.is_set():
                assert status["recovery_attempt"] == 1
                model.release.set()
                print("Replacement started with the original deadline and task ID.", flush=True)
            time.sleep(.1)
        else:
            raise TimeoutError("Agent recovery did not finish")
        assert interrupted and status["boot_attempt"] == 2 and status["recovery_attempt"] == 1
        assert len(model.calls) == status["agent"]["step"] == 2
        assert b"+recovered\n" in mission.patch(task["id"])
        from kazeni.studio_worktrees import list_worktrees, automatic_result
        window.refresh()
        until = time.monotonic() + 30
        while not automatic_result(path) and time.monotonic() < until:
            app.processEvents()
            time.sleep(.05)
        assert (automatic_result(path) or "").startswith("Prepared "), automatic_result(path)
        item, = list_worktrees(mission)
        assert item.automatic and item.commit == original and item.state == "prepared"
        assert (item.path / "note").read_text() == "original\nrecovered\n"
        print("Mission Control prepared the agent worktree on the original branch revision.")
        assert (repo / "note").read_text() == "host draft\n"
        assert subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip() == primary
        assert not (path / "vm").exists() and status["cleanup"] == "complete"
        print("Verified branch pin, selected memory, two original turns, patch export, untouched draft and cleanup.")
    finally:
        model.release.set()
        if mission._owner.status(task["id"])["state"] != "closed":
            mission.cancel(task["id"])
            until = time.monotonic() + 30
            while mission._owner.status(task["id"])["state"] != "closed" and time.monotonic() < until:
                time.sleep(.1)
        window.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", type=Path, default=IMAGE)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Model) as model:
        model.calls = []
        model.waiting = threading.Event()
        model.release = threading.Event()
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            trial(Path(tmp), args.image, model)
        finally:
            model.shutdown()
