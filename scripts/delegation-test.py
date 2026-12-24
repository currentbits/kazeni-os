#!/usr/bin/env python3
"""Exercise the owner approval flow in two real VMs, sharing a single slot."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni.mission_ui import Launch, Mission, Window, application

PROMPT = "Check the generated release notes and write a summary."
SOURCE = [
    ("guest_exec", {"command": "test ! -e private.txt && echo Daylight > NOTES"}),
    ("request_delegation", {"prompt": PROMPT}),
    ("request_package", {"package": "tree"}),
    ("finish", {"summary": "Wrote release notes."}),
]
REVIEW = [
    ("guest_exec", {"command": "test ! -e private.txt && grep -qx Daylight NOTES && cp NOTES SUMMARY"}),
    ("finish", {"summary": "Checked the inherited release notes."}),
]


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        turn = (len(body["messages"])-2)//2
        steps = {"notes-writer": SOURCE, "notes-reviewer": REVIEW}[body["model"]]
        tools = {item["function"]["name"] for item in body["tools"]}
        if ("request_delegation" in tools) != (steps is SOURCE and turn <= 1):
            raise RuntimeError("Incorrect tool scope")
        name, args = steps[turn]
        result = {"choices": [{"message": {"tool_calls": [
            {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


def exercise(repo, url):
    git = ["git", "-C", repo]
    subprocess.run(["git", "init", "-q", repo], check=True)
    (repo / "README").write_text("Notes\n")
    subprocess.run([*git, "add", "README"], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid",
                    "commit", "-qm", "seed"], check=True)
    (repo / "private.txt").write_text("Host only")
    app = application()
    mission = Mission(repo)
    window = Window(mission)
    window.resize(1280, 800)
    window.show()
    deadline = time.monotonic() + 780

    def wait_for(predicate):
        last = None
        while time.monotonic() < deadline:
            QTest.qWait(250)
            tasks = mission.tasks()
            states = [(job["state"], job.get("waiting"), job.get("agent", {}).get("state")) for job in tasks]
            if states != last:
                print(states, flush=True)
                last = states
            if any(j.get("error") or j.get("agent", {}).get("state") in ("failed", "stopped") for j in tasks):
                raise RuntimeError(tasks)
            if predicate(tasks):
                window.refresh()
                return tasks
        raise TimeoutError("Delegation did not finish")

    def decision_card(kind):
        # The inbox briefly disables new decisions to avoid accidental approval
        # on navigation or when a different request replaces the previous one.
        until = time.monotonic() + 10
        while time.monotonic() < until:
            QTest.qWait(100)
            for card in window.inbox.cards.values():
                if card.kind == kind and card.approve.isEnabled() and card.deny.isEnabled():
                    return card
        raise RuntimeError(f"No actionable {kind} card")

    def approve():
        dialog = app.activeModalWidget()
        if not isinstance(dialog, Launch):
            return
        if not dialog.prompt.isReadOnly() or dialog.prompt.toPlainText() != PROMPT:
            dialog.reject()
            return
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.endpoint.setText(url)
        dialog.model.setEditText("notes-reviewer")
        dialog.limit.setValue(4)
        dialog.grab().save(str(output / "review.png"))
        dialog.submit.click()

    try:
        job = mission.launch_agent("Draft release notes", 900, provider="local", endpoint=url,
                                   model="notes-writer", prompt="Draft the release notes.", limit=6)
        output = ROOT / "out" / job["id"]
        output.mkdir()
        print(output, flush=True)
        window.open_command("approvals")
        wait_for(lambda tasks: tasks[0].get("delegation"))
        card = decision_card("delegation")
        window.grab().save(str(output / "inbox.png"))
        QTimer.singleShot(100, approve)
        card.approve.click()
        tasks = wait_for(lambda tasks: len(tasks) == 2 and any(t.get("pending_package") for t in tasks))
        successor, source = tasks
        if (successor.get("delegated_from") != source["id"] or successor["state"] != "queued"
                or successor.get("vm_pid") or source["expires_at"] != successor["expires_at"]
                or successor["commit"] != source["commit"]):
            raise RuntimeError("Incorrect handoff or early VM launch")
        window.open_command("graph")
        QTest.qWait(500)
        graph, = window.fleet.graph.graphs.values()
        if graph.edges != ((source["id"], successor["id"]),):
            raise RuntimeError("Expected source to follow-up graph edge")
        window.grab().save(str(output / "graph.png"))
        window.open_command("approvals")
        decision_card("package").deny.click()
        jobs = wait_for(lambda tasks: all(t["state"] == "closed" for t in tasks))
        for task in jobs:
            if (task["outcome"] != "success" or task["cleanup"] != "complete"
                    or (mission._owner.path(task["id"]) / "vm").exists()):
                raise RuntimeError("VM cleanup or task failed")
        if jobs[0].get("integrated") != 1 or jobs[1].get("decision") != "denied":
            raise RuntimeError("Missing patch or package denial")
        patch = mission.patch(successor["id"])
        subprocess.run([*git, "apply", "--check", "-"], input=patch, check=True)
        if patch.count(b"+Daylight\n") != 2 or (repo / "NOTES").exists() or (repo / "SUMMARY").exists():
            raise RuntimeError("Incorrect cumulative patch or host mutation")
        (output / "combined.patch").write_bytes(patch)
        print("Delegation, model selection, live edge, package denial and cleanup passed.", flush=True)
    finally:
        window.close()
        for task in mission.tasks():
            if task["state"] != "closed":
                mission.cancel(task["id"])
        until = time.monotonic()+30
        while time.monotonic() < until and any(job["state"] != "closed" for job in mission.tasks()):
            time.sleep(.3)


if __name__ == "__main__":
    os.environ["KAZENI_MAX_VMS"] = "1"
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(Path(tmp) / "daylight", f"http://127.0.0.1:{server.server_port}/v1")
        finally:
            server.shutdown()
