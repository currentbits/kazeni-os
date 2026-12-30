#!/usr/bin/env python3
"""Exercise the Qt owner window and its generated MCP server against a real VM."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QPushButton

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni import clients
from kazeni.mission_ui import Connect, Mission, Window, application


def tool(config, task, name, **args):
    messages = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
            "capabilities": {}, "clientInfo": {"name": "mission-test", "version": "1"}}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/call", "params": {"name": name, "arguments": (dict(task_id=task, **args) if task else args)}},
    ]
    wire = "".join(json.dumps(dict(r, jsonrpc="2.0")) + "\n" for r in messages)
    response = subprocess.check_output([config["command"], *config["args"]], input=wire, text=True, timeout=70)
    reply = json.loads(response.splitlines()[-1])["result"]
    if reply["isError"]:
        raise RuntimeError(reply["content"])
    return reply["structuredContent"]


def exercise(repo):
    repo.mkdir()
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q"], check=True)
    source = repo / "duration.py"
    source.write_text('def duration(seconds):\n    return str(seconds) + "s"\n')
    subprocess.run([*git, "add", "duration.py"], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid",
                    "commit", "-qm", "seed"], check=True)
    source.write_text("uncommitted content\n")
    app = application()
    mission = Mission(repo)
    window = Window(mission)
    window.show()

    def wait(predicate, seconds=70):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            QTest.qWait(100)
            if isinstance(app.activeModalWidget(), QMessageBox):
                raise RuntimeError(app.activeModalWidget().text())
            if predicate():
                return
        raise TimeoutError(window.tasks)

    def launch():
        dialog = app.activeModalWidget()
        dialog.mode.setCurrentIndex(dialog.mode.findData("coding"))
        dialog.title.setText("Fix duration formatting")
        dialog.accept()

    def capture(name):
        QTest.qWait(250)
        if not window.grab().save(str(output / (name + ".png"))):
            raise OSError("Could not save capture")

    def key(chord):
        window.shortcut.setCurrentIndex(window.shortcut.findData(chord))
        window.send_key.click()
        wait(lambda: not window.jobs)

    try:
        QTimer.singleShot(100, launch)
        window.new.click()
        wait(lambda: isinstance(app.activeModalWidget(), Connect), 15)
        dialog = app.activeModalWidget()
        config = json.loads(dialog.code.toPlainText())["mcpServers"]["kazeni"]
        dialog.reject()
        task = window.current
        output = ROOT / "out" / task
        output.mkdir()
        print("Mission Control session", task, flush=True)
        wait(lambda: window.tasks[task]["state"] in ("running", "closed"), 300)
        if window.tasks[task]["state"] != "running":
            raise RuntimeError(window.tasks[task])
        wait(lambda: not window.screen.frame.isNull())
        info = tool(config, None, "kazeni_help", topic="commands")
        if not info["permissions"]["task_bound"] or "Local models" not in info["markdown"]:
            raise RuntimeError("Missing versioned help or task scope")
        for client in clients.NAMES:
            window.open_command("agents")
            hub = window.agents_hub
            wait(lambda: task in hub._rows)
            if client == "t3":
                capture("agents")
            action = f"Open {clients.NAMES[client]} setup"
            next(button for button in hub.findChildren(QPushButton) if button.text() == action).click()
            if window.pages.currentWidget() is not window.clients_panel:
                raise RuntimeError("Agents did not open the client setup page")
            capture("clients-" + client)
            window.clients_panel.connect_buttons[client].click()
            wait(lambda: isinstance(app.activeModalWidget(), Connect), 15)
            setup = app.activeModalWidget()
            if setup.client.currentData() != client or setup.task_id != task:
                raise RuntimeError("Client handoff selected the wrong session")
            setup.ci.setChecked(True)
            setup.check_button.click()
            wait(lambda: not setup.checking, 30)
            if ("Local MCP handshake and tool scope verified · VM running." not in setup.status.text()
                    or "Read-only project CI verified" not in setup.status.text()
                    or "External client verification is a separate step" not in setup.status.text()):
                raise RuntimeError(setup.status.text())
            if not setup.grab().save(str(output / ("mcp-" + client + ".png"))):
                raise OSError("Could not save client check")
            setup.reject()
        window.show_fleet()
        wait(lambda: task in window.preview_frames)
        capture("mission-dashboard")
        window.select(task)
        wait(lambda: not window.screen.frame.isNull())
        window.interact.click()
        key("super+2")
        key("super+k")
        window.interact.click()
        window.open_command("agents")
        tool(config, task, "request_package", package="ripgrep")
        wait(lambda: "1 awaiting approval" in hub._summary.text())
        hub._rows[task].button.click()
        wait(window.deny.isVisible)
        window.deny.click()
        wait(lambda: window.tasks[task].get("decision") == "denied" and not window.jobs)
        tool(config, task, "request_package", package="tree")
        wait(window.approve.isVisible)
        QTest.qWait(1800)
        capture("mission-control")
        window.approve.click()
        wait(lambda: window.tasks[task].get("decision") == "installed" and not window.jobs)
        command = """set -e
test -x /usr/bin/tree && ! command -v rg || exit 1
grep -q 'def duration' duration.py
cat > duration.py <<'END'
def duration(seconds):
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = [(hours, "h"), (minutes, "m"), (seconds, "s")]
    return " ".join(f"{n}{unit}" for n, unit in parts if n) or "0s"
END"""
        result = tool(config, task, "guest_exec", command=command)
        if result["exit_code"]:
            raise RuntimeError(result)
        window.tabs.setCurrentIndex(2)
        window.command.setText("python -B -c 'from duration import duration; "
                               "assert duration(3661) == \"1h 1m 1s\" and duration(0) == \"0s\"' && git diff --stat")
        window.run_button.click()
        wait(lambda: "Exit 0" in window.output.toPlainText())
        window.tabs.setCurrentIndex(0)
        window.finish.click()
        wait(lambda: window.tasks[task]["state"] == "closed")
        record = window.tasks[task]
        if record["cleanup"] != "complete" or record["outcome"] != "success":
            raise RuntimeError(record)
        window.tabs.setCurrentIndex(1)
        capture("mission-review")
        if b"duration.py" not in window.review.patch or source.read_text() != "uncommitted content\n":
            raise RuntimeError("Missing review patch or modified host checkout")
        subprocess.run([*git, "apply", "--cached", "--check", "-"], input=window.review.patch, check=True)
        print("Passed. Captures in", output)
    finally:
        for record in mission.tasks():
            if record["state"] != "closed":
                mission.cancel(record["id"])
                wait(lambda: all(t["state"] == "closed" for t in mission.tasks()))
        window.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp) / "time-tools")
