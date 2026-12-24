#!/usr/bin/env python3
"""Drive a reviewed objective through a fleet, failed CI, one repair and a clean CI rerun."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from studio_browser_trial import exercise
from kazeni import objectives
from kazeni.mission import Mission


WORKFLOW = """version: 1
name: Verify the release note
triggers: [manual]
jobs:
  verify:
    runs_on: linux-x64
    steps:
      - name: Confirm the combined export
        run: |
          grep -qx ready status.txt
          grep -qx checked checks.txt
          grep -qx integrated release.txt
          test ! -f private.txt
          grep -qx repaired recovery.txt
"""


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert message["model"] == "trial"
        prompt = message["messages"][1]["content"]
        if prompt.startswith("Implement the objective"):
            role = "implement"
            command = "test ! -e private.txt && grep -qx pending status.txt && echo ready > status.txt"
        elif prompt.startswith("Verify the objective"):
            role = "verify"
            command = "grep -qx ready status.txt && echo checked > checks.txt"
        elif prompt.startswith("Repair the objective export"):
            role = "repair"
            command = "grep -qx integrated release.txt && echo repaired > recovery.txt"
        else:
            role = "lead"
            command = "grep -qx checked checks.txt && echo integrated > release.txt"
        turn = self.server.calls.count(role)
        self.server.calls.append(role)
        print(f"Scripted {role} turn {turn+1}", flush=True)
        action, arguments = (("finish", {"summary": "Ready for review."}) if turn
                             else ("guest_exec", {"command": command}))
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
    (repo / "status.txt").write_text("pending\n")
    workflow = repo / ".kazeni/workflows/verify.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Start"], check=True)
    (repo / "private.txt").write_text("Host only\n")
    owner = Mission(repo, state_dir=root / "state")
    try:
        exercise(owner, mode="objective", endpoint=f"http://127.0.0.1:{model.server_port}/v1")
        item, = objectives.listing(owner)["items"]
        detail = objectives.detail(owner, item["session"])
        assert detail["state"] == "ready" and detail["ci"]["state"] == "success", detail
        assert model.calls == ["implement"] * 2 + ["verify"] * 2 + ["lead"] * 2 + ["repair"] * 2
        run, first = owner.ci_runs()
        assert run["state"] == "success" and run["id"] == detail["ci"]["run_id"]
        assert first["state"] == detail["previous_ci"]["state"] == "failed"
        assert first["id"] == detail["previous_ci"]["run_id"]
        assert first["origin"]["patch_sha256"] != detail["sha256"]
        branch = detail["local_branch"]
        assert branch["sha256"] == detail["sha256"] and detail["publication"] is None
        assert subprocess.check_output([*git, "show", branch["branch"] + ":recovery.txt"]) == b"repaired\n"
        assert run["origin"] == dict(kind="objective", task_id=item["session"], patch_sha256=detail["sha256"],
                                     repair_id=detail["repair_id"])
        assert subprocess.check_output([*git, "status", "--porcelain"]) == b"?? private.txt\n"
        tasks = owner._owner.list_tasks()
        assert sorted(t["outcome"] for t in tasks) == ["failed"] + ["success"] * 5, tasks
        assert all(t["state"] == "closed" and t["cleanup"] == "complete" for t in tasks)
        print("Verified queued dispatch, failed CI, repair, green rerun, local branch, unchanged checkout and cleanup.")
    finally:
        deadline = time.monotonic() + 90
        while any(t["state"] != "closed" for t in owner._owner.list_tasks()):
            for row in objectives.listing(owner)["items"]:
                if row["state"] in objectives.ACTIVE:
                    objectives.cancel(owner, row["session"])
            if time.monotonic() >= deadline:
                raise TimeoutError("Objective cleanup took too long")
            time.sleep(.5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Model) as model:
        model.calls = []
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            trial(Path(tmp), model)
        finally:
            model.shutdown()
