#!/usr/bin/env python3
"""Exercise remote editing, agent launch, review and application in a temporary Git repository."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from studio_browser_trial import exercise
from kazeni.mission import Mission


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert message["model"] == "trial"
        self.server.calls += 1
        action, arguments = [
            ("guest_exec", {"command": "grep -qx pending status.txt && echo ready > status.txt"}),
            ("finish", {"summary": "Updated status.txt to ready."}),
        ][self.server.calls - 1]
        call = dict(type="function", function=dict(name=action, arguments=json.dumps(arguments)))
        self.send_response(200)
        if message.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = dict(choices=[dict(index=0, delta=dict(tool_calls=[dict(call, index=0)]),
                                       finish_reason="tool_calls")])
            self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(dict(choices=[dict(message=dict(tool_calls=[call]))])).encode())


def trial(root, model):
    repo = root / "Workshop"
    subprocess.run(["git", "init", "-q", repo], check=True)
    git = ["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid"]
    (repo / "guide.md").write_text("# Before\n")
    (repo / "status.txt").write_text("pending\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Start"], check=True)
    owner = Mission(repo, state_dir=root / "state")
    try:
        exercise(owner, mode="workbench", endpoint=f"http://127.0.0.1:{model.server_port}/v1")
        task, = owner.tasks()
        assert task["state"] == "closed" and task["outcome"] == "success" and task["cleanup"] == "complete"
        assert model.calls == 2
        assert (repo / "guide.md").read_text() == "# After\n"
        assert (repo / "status.txt").read_text() == "ready\n"
        assert not subprocess.check_output([*git, "diff", "--cached"])
        print("Verified two independent working-tree edits, unchanged index and VM cleanup.")
    finally:
        for task in owner.tasks():
            if task["state"] != "closed":
                owner.cancel(task["id"])
                deadline = time.monotonic() + 60
                while owner._owner.status(task["id"])["state"] != "closed":
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Guest cleanup timed out")
                    time.sleep(.25)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Model) as model:
        model.calls = 0
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            trial(Path(tmp), model)
        finally:
            model.shutdown()
