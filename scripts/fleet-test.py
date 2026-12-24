#!/usr/bin/env python3
"""Real KVM integration with a deterministic loopback model and a throwaway repo."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni.mission import Mission
from kazeni.controller import IMAGE


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = body["messages"]
        prompt = messages[1]["content"]
        if body["model"] == "planner-test":
            self.server.planning_calls.append(body)
            proposal = dict(title="Daily notes", prompt="Check all six notes.",
                            children=[f"Write note {i}" for i in range(1, 7)], needs=[[] for _ in range(6)])
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": json.dumps(proposal)}}]}).encode())
            return
        if self.server.workflow:
            if prompt.count("Use plain text for daily notes.") != 1:
                raise RuntimeError("Missing or repeated workspace notes")
            if not self.server.rejected:
                self.server.rejected = True
                self.send_response(503)
                self.send_header("Retry-After", "1")
                self.end_headers()
                return
        turn = (len(messages)-2)//2
        expected = {"Write sunrise": "morning-writer", "Write sunset": "evening-writer"}
        if body["model"] != expected.get(prompt.splitlines()[0], "fleet-test"):
            raise RuntimeError("Incorrect per-agent model")
        if any(tool["function"]["name"] == "request_delegation" for tool in body["tools"]):
            raise RuntimeError("Unexpected delegation in owner-planned fleet")
        if prompt.startswith(("Write sunrise", "Write sunset")):
            name = prompt.splitlines()[0].split()[-1]
            other = "sunset" if name == "sunrise" else "sunrise"
            check = f"test ! -e {other}.txt"
            if self.server.sequence and name == "sunset":
                check = "grep -qx sunrise sunrise.txt"
            steps = [
                ("guest_exec", {"command": f"test ! -e private.txt && echo {name} > {name}.txt"}),
                ("request_package", {"package": "tree"}),
                ("guest_exec", {"command": f"{check} && grep -qx {name} {name}.txt"}),
            ]
        else:
            steps = [("guest_exec", {"command": "cat sunrise.txt sunset.txt > day.txt && cat day.txt"})]
        if self.server.workflow:
            notes = messages[-1]["content"]
            detail = "Verify the morning entry before adding sunset."
            if prompt.startswith("Write"):
                if name == "sunset" and "sunrise is ready" not in notes:
                    raise RuntimeError("The second agent did not receive the first handoff")
                if name == "sunset" and detail not in notes:
                    raise RuntimeError("The second agent did not receive its addressed message")
                if turn >= 2 and "Verify files" not in notes:
                    raise RuntimeError("No owner broadcast")
                steps.append(("team_note", {"message": f"{name} is ready"}))
                if name == "sunrise":
                    steps.append(("team_message", {"recipient": "Agent 2", "message": detail}))
            elif detail in json.dumps(messages):
                raise RuntimeError("The lead received a message intended only for the second writer")
            elif "sunrise is ready" not in notes or "sunset is ready" not in notes:
                raise RuntimeError("The lead did not receive both handoffs")
        name, args = steps[turn] if turn < len(steps) else ("finish", {"summary": "Ready for review"})
        result = {"choices": [{"message": {"tool_calls": [
            {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


def planned_queue(repo, image, url):
    """Hold the only slot so every detached worker has to queue until cancellation."""
    from kazeni import scheduler, task_planner
    from kazeni.agent_memory import MemoryLibrary
    os.environ["KAZENI_MAX_VMS"] = "1"
    mission = Mission(repo, image=image, state_dir=repo.parent / "queue-state")
    library = MemoryLibrary(repo, mission.state_dir)
    selected = library.create("House style", "Include an ISO date in each heading.", "Local label")
    library.create("Separate notes", "Unselected project detail")
    context = library.render([selected.id])
    goal = "Write six independent daily notes and check the results."
    draft = task_planner.model_plan(mission._owner, goal, provider="local", endpoint=url,
                                    model="planner-test", limit=14, minutes=2)
    assert len(draft["children"]) == 6 and not mission.tasks()
    lease = draft.pop("minutes") * 60
    slot, reason = scheduler.reserve(mission.state_dir, capacity=lambda _: True)
    assert slot, reason
    with closing(slot):
        lead = mission.launch_fleet(**draft, lease=lease, strategy="workflow", team_chat=True,
                                    provider="local", endpoint=url, model="planner-test", agent_context=context)
        try:
            until = time.monotonic() + 30
            while time.monotonic() < until:
                jobs = mission.tasks()
                assert len(jobs) == 7 and all(job["state"] == "queued" for job in jobs)
                if sum(job.get("waiting", "").startswith("Waiting for a VM slot") for job in jobs) == 6:
                    break
                time.sleep(.2)
            else:
                raise TimeoutError("Six children did not enter the VM queue")
            assert all(job["agent"]["limit"] == 2 and not job.get("vm_pid") for job in jobs)
            for job in jobs:
                prompt = job["agent"]["prompt"]
                assert prompt.count(context) == 1
                assert "Local label" not in prompt and "Unselected project detail" not in prompt
            print("Each queued agent received only the selected memory once.", flush=True)
            print("A model draft queued six assignments and a lead without starting a guest.", flush=True)
        finally:
            mission.cancel(lead["id"])
            until = time.monotonic() + 30
            while time.monotonic() < until:
                jobs = mission.tasks()
                if all(job["state"] == "closed" and job["agent"]["state"] != "waiting" for job in jobs):
                    break
                time.sleep(.2)
            else:
                raise TimeoutError("Cancellation did not close the planned fleet")
        assert all(job["outcome"] == "cancelled" and job["cleanup"] == "complete" for job in jobs)
        print("All seven sessions closed and cleaned up.", flush=True)


def exercise(repo, url, strategy, image):
    git = ["git", "-C", repo]
    repo.mkdir()
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "README").write_text("Daily notes\n")
    subprocess.run([*git, "add", "README"], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid",
                    "commit", "-qm", "seed"], check=True)
    (repo / "private.txt").write_text("Host only")
    if strategy == "planned":
        return planned_queue(repo, image, url)
    mission = Mission(repo, image=image)
    options = dict(title="Combine daily notes", lease=900, children=["Write sunrise", "Write sunset"],
                   prompt="Check both notes and combine them.", limit=15, provider="local",
                   model="fleet-test", endpoint=url, strategy=strategy)
    from kazeni.mission_ui import application, Window
    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest
    app = application()
    window = Window(mission)
    window.resize(1480, 860)
    window.show()
    window.overview.click()

    def approve_notes():
        from PySide6.QtWidgets import QPlainTextEdit
        dialog = app.activeModalWidget()
        if dialog.findChild(QPlainTextEdit).toPlainText() == options["memory"]:
            dialog.accept()
        else:
            dialog.reject()

    def choose_models():
        picker = app.activeModalWidget()
        for pane, model in zip(picker.panes, ("morning-writer", "evening-writer")):
            pane.provider.setCurrentIndex(pane.provider.findData("local"))
            pane.model.setEditText(model)
            pane.endpoint.setText(url)
        picker.accept()

    def launch():
        dialog = app.activeModalWidget()
        dialog.strategy.setCurrentIndex(dialog.strategy.findData(strategy))
        dialog.title.setText(options["title"])
        for field, text in zip(dialog.assignments, options["children"]):
            field.setText(text)
        dialog.prompt.setPlainText(options["prompt"])
        dialog.limit.setValue(options["limit"])
        dialog.minutes.setValue(options["lease"] // 60)
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.endpoint.setText(url)
        dialog.model.setEditText(options["model"])
        QTimer.singleShot(100, choose_models)
        dialog.models.click()
        if strategy == "workflow":
            dialog.team_chat.setChecked(True)
            dialog.memory.setChecked(True)
            QTimer.singleShot(100, approve_notes)
        dialog.submit.click()

    if strategy == "workflow":
        from kazeni import workspaces, agent_workflows
        workspace = workspaces.create(mission, "Daily notes")
        notes = "Use plain text for daily notes."
        workspaces.save_memory(mission, workspace["id"], notes, workspace["revision"])
        options.update(limit=21, workspace_id=workspace["id"], memory=notes, needs=[[], [0]])
        templates = agent_workflows.Templates(mission)
        template = {key: options[key] for key in ("title", "children", "prompt", "limit", "needs")}
        key, _ = templates.create(dict(template, minutes=options["lease"] // 60))
        window.open_command("workspaces")

        def review():
            editor = app.activeModalWidget()
            editor.open(key, ask=False)
            QTimer.singleShot(100, launch)
            editor.review_launch()

        QTimer.singleShot(150, review)
        window.workspaces.new_workflow.emit(workspace["id"])
    else:
        QTimer.singleShot(100, launch)
        window.fleet.create.click()
    deadline = time.monotonic() + 15
    while window.jobs and time.monotonic() < deadline:
        QTest.qWait(100)
    root = next(t for t in mission.tasks() if t.get("children"))
    output = ROOT / "out" / root["id"]
    output.mkdir()
    print("Fleet", root["id"], "in", repo, flush=True)
    deadline = time.monotonic() + 780
    last = None
    observed = set()
    try:
        while time.monotonic() < deadline:
            tasks = {item["id"]: item for item in mission.tasks()}
            lead = tasks[root["id"]]
            children = [tasks[key] for key in root["children"]]
            state = [(j["state"], j.get("waiting"), j.get("pending_package"), j.get("outcome")) for j in tasks.values()]
            if state != last:
                print(state, flush=True)
                last = state
            for task in tasks.values():
                if task.get("error") or task["agent"]["state"] in ("failed", "stopped"):
                    raise RuntimeError(task)
            waiting = [job for job in children if job.get("pending_package") and job["state"] == "running"]
            if strategy in ("sequence", "workflow") and waiting:
                index = len(observed)
                if (lead["state"] != "queued" or len(waiting) != 1 or waiting[0] != children[index]
                        or any(job["state"] != "closed" for job in children[:index])
                        or any(job["state"] != "queued" for job in children[index+1:])
                        or waiting[0].get("integrated", 0) != index):
                    raise RuntimeError("Assignments ran out of sequence")
                window.refresh()
                if strategy == "workflow" and not observed:
                    mission.broadcast(lead["id"], "Verify files")
                    window.open_command("workspaces")
                    QTest.qWait(250)
                    window.grab().save(str(output / "workspace.png"))
            elif len(waiting) == 2:
                if len({job["vm_pid"] for job in children}) != 2 or lead["state"] != "queued":
                    raise RuntimeError("Expected distinct simultaneously running child VMs")
                mission.input(children[0]["id"], "key", key="super+2")
                mission.input(children[1]["id"], "key", key="super+k")
                changed_at = time.time()
                QTest.qWait(2400)
                window.refresh()
                QTest.qWait(300)
                window.grab().save(str(output / "fleet.png"))
                window.open_command("graph")
                QTest.qWait(250)
                window.grab().save(str(output / "graph.png"))
                window.open_command("compare")
                comparison = window.fleet.compare
                until = time.monotonic() + 15
                while time.monotonic() < until:
                    QTest.qWait(250)
                    frames = window.preview_frames
                    if (set(comparison.selected) == set(root["children"])
                            and all(p.freshness.text() == "LIVE" for p in comparison.panes)
                            and all(key in frames and frames[key][1] > changed_at for key in root["children"])
                            and comparison.panes[0].preview.data != comparison.panes[1].preview.data):
                        break
                else:
                    raise RuntimeError("Did not observe two distinct live previews after input")
                window.grab().save(str(output / "compare.png"))
                window.open_command("desktops")
            else:
                waiting = []
            for job in waiting:
                observed.add(job["id"])
                window.fleet.open_task.emit(job["id"])
                if not window.deny.isVisible():
                    raise RuntimeError("Package approval missing from child view")
                window.deny.click()
                timeout = time.monotonic()+15
                while window.jobs and time.monotonic() < timeout:
                    QTest.qWait(100)
                window.overview.click()
            if lead["state"] == "closed":
                break
            QTest.qWait(500)
        if observed != set(root["children"]) or lead["outcome"] != "success" or lead.get("integrated") != 2:
            raise RuntimeError("Fleet did not finish as planned")
        if strategy == "workflow":
            if any(job.get("workspace_id") != workspace["id"] for job in [lead, *children]):
                raise RuntimeError("Workspace scope lost")
            first = children[0]["agent"]
            if [r["sender"] for r in lead["team_posts"] if not r.get("recipient")] != ["You", "Agent 1", "Agent 2"]:
                raise RuntimeError("Unexpected team messages")
            direct, = [r for r in lead["team_posts"] if r.get("recipient")]
            assert (direct["sender"], direct["recipient"], direct["kind"]) == ("Agent 1", "Agent 2", "message")
            print("The team received broadcasts and only the intended teammate received the direct note", flush=True)
            if first["step"] != 7 or sum(e["kind"] == "retry" for e in first["events"]) != 2:
                raise RuntimeError("Expected one budgeted retry and recovery")
        for job in [lead, *children]:
            if job["cleanup"] != "complete" or (mission._owner.path(job["id"])/"vm").exists():
                raise RuntimeError("Workspace remains after shutdown")
            if any(e["kind"] == "output" and not e["text"].startswith("Exit 0\n") for e in job["agent"]["events"]):
                raise RuntimeError("Guest verification failed")
        patch = mission.patch(lead["id"])
        subprocess.run([*git, "apply", "--check", "-"], input=patch, check=True)
        for path in ("sunrise.txt", "sunset.txt", "day.txt"):
            if (repo / path).exists() or f"+++ b/{path}\n".encode() not in patch:
                raise RuntimeError("Unexpected patch or host mutation")
        if b"+sunrise\n+sunset\n" not in patch:
            raise RuntimeError("Missing combined output")
        (output / "combined.patch").write_bytes(patch)
        window.refresh()
        window.select(lead["id"])
        window.tabs.setCurrentWidget(window.review)
        QTest.qWait(300)
        window.grab().save(str(output / "changes.png"))
        print("Integration passed. Checking cancellation.", flush=True)
        abort = mission.launch_fleet(**options)
        until = time.monotonic()+120
        while time.monotonic() < until:
            if any(mission._owner.status(key).get("vm_pid") for key in abort["children"]):
                break
            time.sleep(.3)
        else:
            raise RuntimeError("No VM started for cancellation")
        mission.cancel(abort["id"])
        until = time.monotonic()+60
        while time.monotonic() < until:
            group = [mission._owner.status(key) for key in [abort["id"], *abort["children"]]]
            if all(job["state"] == "closed" for job in group):
                if any(job["outcome"] != "cancelled" or job["cleanup"] != "complete" for job in group):
                    raise RuntimeError(group)
                print("Tree cancelled and cleaned up.", output)
                return
            time.sleep(.3)
        raise TimeoutError("Tree cleanup did not complete")
    finally:
        window.close()
        for record in mission.tasks():
            if record["state"] != "closed":
                mission.cancel(record["id"])
        until = time.monotonic()+30
        while time.monotonic() < until and any(job["state"] != "closed" for job in mission.tasks()):
            time.sleep(.3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategy", choices=["parallel", "sequence", "workflow", "planned"], default="parallel")
    parser.add_argument("--image", type=Path, default=IMAGE)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        server.sequence = args.strategy in ("sequence", "workflow")
        server.workflow = args.strategy == "workflow"
        server.rejected = False
        server.planning_calls = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(Path(tmp) / "daylight", f"http://127.0.0.1:{server.server_port}/v1", args.strategy, args.image)
            if args.strategy == "planned":
                request, = server.planning_calls
                assert "tools" not in request and "private.txt" not in json.dumps(request)
                assert "Include an ISO date" not in json.dumps(request)
        finally:
            server.shutdown()
