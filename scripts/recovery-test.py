#!/usr/bin/env python3
"""Interrupt one scheduled KVM guest, then review and restore its checkout."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import agent_workflows, background, coding, schedules, usage, vm
from kazeni.mission_ui import Mission, Window, application


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "recovery-test"
        self.server.calls += 1
        if self.server.calls == 1:
            name, args = "guest_exec", {"command": "echo checkpoint > change.txt"}
        else:
            name, args = "request_package", {"package": "tree"}
        result = {"choices": [{"message": {"tool_calls": [
            {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
        result["usage"] = {"prompt_tokens": 128, "completion_tokens": 16}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


def wait_for(predicate, seconds=830):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        QApplication.processEvents()
        time.sleep(0.1)
    raise TimeoutError("Timed out waiting for the workflow")


def exercise(base, server, background_mode):
    repo = base / "daylight"
    git = ["git", "-C", repo]
    subprocess.run(["git", "init", "-q", repo], check=True)

    def commit(message):
        subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid",
                        "commit", "-qm", message, "--allow-empty"], check=True)

    commit("Baseline")
    mission = Mission(repo, state_dir=base / "state")
    key, stamp = agent_workflows.Templates(mission).create(dict(
        title="Review a change", children=["Write a change", "Inspect it"], needs=[[], [0]],
        prompt="Review both tasks", minutes=15, limit=12))
    store = schedules.Schedules(mission)
    due = int(time.time()) + 2
    store.create("Morning checks", key, stamp, first_at=due, interval_seconds=3600,
                 provider="local", endpoint=f"http://127.0.0.1:{server.server_port}/v1",
                 model="recovery-test", authorized=True)
    app = application()
    window = None
    try:
        if background_mode:
            registry = base / "registry"
            background.Projects(registry).enable(mission)
            wait_for(lambda: time.time() >= due)
            subprocess.run([sys.executable, "-m", "kazeni.background", "--registry", str(registry),
                            "run", "--once"], check=True, timeout=30, cwd=ROOT)
            assert store.list()[0]["outcome"] == "started"
        window = Window(mission)
        window.show()
        wait_for(lambda: time.time() >= due)
        window.check_schedules()
        wait_for(lambda: not window.jobs, 20)
        launch = store.list()[0]
        assert launch["outcome"] == "started", launch["detail"]
        assert launch["next_at"] == due + 3600 and not schedules.tick(mission)
        status = mission._owner.status
        lead = status(launch["task_id"])
        output = ROOT / "out" / lead["id"]
        output.mkdir()
        first, second = lead["children"]
        print("Scheduled workflow started", lead["id"], flush=True)

        def checkpoint_ready():
            current = status(first)
            if current["state"] == "closed":
                raise RuntimeError(current)
            return current.get("checkpoint_bytes") and current.get("pending_package") == "tree"

        wait_for(checkpoint_ready)
        assert status(second)["state"] == "queued"
        _, totals = usage.summarize(mission.tasks(), {})
        assert totals["input"] == 256 and totals["output"] == 32 and totals["cost"] is None
        from kazeni.usage_ui import UsageDialog
        usage_dialog = UsageDialog(window, mission)
        usage_dialog.show()
        app.processEvents()
        usage_dialog.grab().save(str(output / "usage.png"))
        usage_dialog.close()
        print("Verified observed model usage and unknown prices", flush=True)
        print("Snapshot saved, interrupting the disposable test VM", flush=True)
        with vm.monitor(mission._owner.path(first) / "vm") as stream:
            vm.qmp_command(stream, "quit")
        wait_for(lambda: all(t["state"] == "closed" for t in mission.tasks()), 90)
        assert status(first)["outcome"] == "failed"
        assert status(second)["outcome"] == "failed" and not status(second).get("vm_pid")
        assert status(lead["id"])["outcome"] == "failed"
        patch = mission.recovery_patch(first)
        assert b"+checkpoint" in patch
        commit("Move HEAD during recovery")
        window.refresh()
        window.select(first)
        assert window.restore.isVisible()

        def approve():
            dialog = app.activeModalWidget()
            dialog.grab().save(str(output / "restore.png"))
            dialog.accept()

        QTimer.singleShot(200, approve)
        window.restore.click()
        wait_for(lambda: not window.jobs, 20)
        restored = next(t for t in mission.tasks() if t.get("restored_from") == first)
        assert restored["commit"] == lead["commit"]
        assert not any(restored.get(field) for field in ("agent", "pending_package", "fleet_id", "operator"))
        task_id = restored["id"]
        print("Starting manual recovery VM", task_id, flush=True)
        wait_for(lambda: status(task_id)["state"] in ("running", "closed"))
        assert status(task_id)["state"] == "running", status(task_id)
        reply = mission.execute(task_id, "grep -qx checkpoint change.txt")
        assert reply["ok"] and reply["exit_code"] == 0
        assert coding.action(mission._owner, task_id, "request", package="tree")["ok"]
        window.refresh()
        window.show_centre()
        chat = window.centre.chat
        chat.ask(f"/deny {task_id} tree")
        preview = chat.bubbles()[-1]
        assert "Confirm" in preview.text() and status(task_id)["pending_package"] == "tree"
        wait_for(lambda: window.centre.resources is not None, 15)
        app.processEvents()
        window.grab().save(str(output / "confirmation.png"))
        preview.buttons[0].click()
        wait_for(lambda: "Denied" in chat.bubbles()[-1].text(), 20)
        assert status(task_id)["decision"] == "denied"
        print("Confirmed an exact package denial in Kitsu", flush=True)
        assert mission.finish(task_id)["ok"]
        wait_for(lambda: status(task_id)["state"] == "closed", 90)
        assert mission.patch(task_id) == patch
        assert server.calls == 2 and not (repo / "change.txt").exists()
        assert all(t["cleanup"] == "complete" and not (mission._owner.path(t["id"]) / "vm").exists()
                   for t in mission.tasks())
        mission.discard_checkpoint(first)
        assert not (mission._owner.path(first) / "checkpoint.patch").exists()
        print("Passed. Verified patch, original commit, fresh permissions, no replay and cleanup.", flush=True)
    finally:
        if window is not None:
            window.close()
        for task in mission.tasks():
            if task["state"] != "closed":
                mission.cancel(task["id"])
        wait_for(lambda: all(t["state"] == "closed" for t in mission.tasks()), 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--background", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        server.calls = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(Path(tmp), server, args.background)
        finally:
            server.shutdown()
