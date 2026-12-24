#!/usr/bin/env python3
"""Exercise a failed local CI job and an owner-reviewed repair in separate KVM guests."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6 import QtWidgets as W
from kazeni.ci import CI, plan
from kazeni.ci_diagnostics_panel import FailureReview
from kazeni.ci_panel import Pipeline
from kazeni.mission import Mission
from kazeni.mission_ui import Launch, Window, application
from kazeni.operations import OperationsDialog
from kazeni.quota_dialog import QuotaDialog, status

WORKFLOW = """version: 1
name: Repair trial
triggers: [manual]
jobs:
  verify:
    runs_on: linux-x64
    steps:
      - name: Validate note
        run: |
          echo 'note:1:1: error: private diagnostic text'
          grep -qx fixed note
"""


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(message)
        if len(self.server.calls) == 1:
            name = "guest_exec"
            arguments = {"command": "grep -qx broken note && echo fixed > note && grep -qx fixed note"}
        else:
            name, arguments = "finish", {"summary": "Corrected the note and checked it."}
        call = dict(type="function", function=dict(name=name, arguments=json.dumps(arguments)))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(dict(choices=[dict(message=dict(tool_calls=[call]))])).encode())


def trial(root, model, *, verify=False):
    repo = root / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", repo, "-c", "user.name=Trial",
                                        "-c", "user.email=trial@example.invalid", *args]).decode().strip()

    git("init", "-q")
    workflow = repo / ".kazeni/workflows/verify.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW)
    note = repo / "note"
    note.write_text("broken\n")
    git("add", ".")
    git("commit", "-qm", "Fail the note check")
    mission = Mission(repo, state_dir=root / "state")
    ci = CI(repo, state_dir=mission.state_dir)
    run = ci.run(plan(repo))
    assert run["state"] == "failed" and run["jobs"]["verify"]["steps"][0]["exit_code"] == 1, run
    print("The CI guest reported the expected failure.", flush=True)
    note.write_text("later\n")
    git("commit", "-qam", "Advance host")
    head = git("rev-parse", "HEAD")
    note.write_text("owner draft\n")
    app = application()
    window = Window(mission)
    errors = []
    window.failure = errors.append

    def quota(threads):
        dialog = QuotaDialog(window, mission)
        dialog.cpus.setValue(threads)
        dialog.save_button.click()
        assert dialog.saved and status(mission)["quota"]["cpus"] == threads
        dialog.deleteLater()

    def operations(dialog):
        dialog._runs = [run]
        dialog._refresh()
        dialog.filter.setCurrentText("CI failures")
        assert dialog.table.topLevelItemCount() == 1
        dialog.action.click()
        return dialog.result()

    def pipeline(dialog):
        assert dialog.selected["id"] == run["id"]
        dialog.show_diagnostics()
        return dialog.result()

    def diagnostics(dialog):
        assert "private diagnostic text" in dialog.review.excerpt
        next(b for b in dialog.findChildren(W.QPushButton) if b.text().startswith("Review agent task")).click()
        return dialog.result()

    def approve(dialog):
        prompt = dialog.prompt.toPlainText()
        assert run["commit"] in prompt and "private diagnostic text" not in prompt
        assert not dialog.verify_repair.isChecked()
        if verify:
            assert dialog.verify_repair.isEnabled()
            dialog.verify_repair.click()
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.endpoint.setText(f"http://127.0.0.1:{model.server_port}/v1")
        dialog.model.setEditText("repair-trial")
        dialog.limit.setValue(2)
        dialog.submit.click()
        assert dialog.result(), dialog.problem.text()
        return dialog.result()

    try:
        quota(1)
        with (patch.object(OperationsDialog, "exec", operations), patch.object(Pipeline, "exec", pipeline),
              patch.object(FailureReview, "exec", diagnostics), patch.object(Launch, "exec", approve)):
            window.show_operations()
        assert window.jobs and not errors, errors
        released = False
        deadline = time.monotonic() + 780
        while time.monotonic() < deadline:
            app.processEvents()
            assert not errors, errors
            tasks = mission.tasks()
            if tasks:
                task, = tasks
                if task["state"] == "closed":
                    assert task["outcome"] == "success", task
                    if task["agent"]["state"] == "finished":
                        break
                if not released and "quota" in (task.get("waiting") or "").lower():
                    assert task["state"] == "queued" and not model.calls and status(mission)["waiting"]
                    quota(2)
                    released = True
                    print("Raised the project quota to admit the queued repair.", flush=True)
            time.sleep(.15)
        else:
            raise TimeoutError("Repair agent did not finish")
        assert released and len(model.calls) == 2 and "private diagnostic text" not in json.dumps(model.calls)
        assert task["commit"] == run["commit"] != head and task["cleanup"] == "complete"
        assert task["repair_source"] == dict(run_id=run["id"], job="verify")
        assert b"-broken\n+fixed\n" in mission.patch(task["id"])
        assert git("rev-parse", "HEAD") == head and note.read_text() == "owner draft\n"
        if not verify:
            assert len(ci.list()) == 1 and not status(mission)["waiting"]
            print("Verified repair export, original commit, host draft, cleanup and no CI retry.", flush=True)
            return
        print("Repair exported. Waiting for the independent patch check.", flush=True)
        deadline = time.monotonic() + 960
        while time.monotonic() < deadline:
            app.processEvents()
            task, = mission.tasks()
            result = task["repair_verification"]
            if result["state"] not in ("pending", "running"):
                break
            time.sleep(.25)
        assert result["state"] == "success", (result, ci.list())
        rerun = ci.status(result["run_id"])
        assert rerun["commit"] == run["commit"] and rerun["workflow_sha256"] == run["workflow_sha256"]
        assert rerun["jobs"]["verify"]["steps"][0]["exit_code"] == 0
        assert run["jobs"]["verify"]["task_id"] != rerun["jobs"]["verify"]["task_id"]
        assert rerun["origin"] == dict(kind="repair-verification", job="verify", task_id=task["id"],
                                       run_id=run["id"], patch_sha256=hashlib.sha256(mission.patch(task["id"])).hexdigest())
        assert git("rev-parse", "HEAD") == head and note.read_text() == "owner draft\n"
        assert len(ci.list()) == 2 and not status(mission)["waiting"]
        assert ci.status(run["id"])["state"] == "failed"
        window.refresh()
        window.select(task["id"])
        assert not window.check_result.isHidden()
        with patch.object(window, "show_ci") as show:
            window.check_result.click()
            show.assert_called_once_with(rerun["id"], job="verify")
        print("Patch verified in a fresh VM. Original failure, host draft and branch preserved.", flush=True)
    finally:
        for task in mission.tasks():
            if task["state"] != "closed":
                mission.cancel(task["id"])
                until = time.monotonic() + 30
                while mission._owner.status(task["id"])["state"] != "closed" and time.monotonic() < until:
                    time.sleep(.1)
        window.close()


def dispatch_trial(root, model):
    """Use separate controller and worker checkouts and real pinned peer connections."""
    from contextlib import ExitStack
    from kazeni import agent_dispatch as agents, peers
    from kazeni.dispatch_panel import DispatchDialog
    from PySide6 import QtCore as C

    repo = root / "controller"
    repo.mkdir()
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "note").write_text("broken\n")
    subprocess.run([*git, "add", "note"], check=True)
    subprocess.run([*git, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
                    "commit", "-qm", "Start"], check=True)
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip()
    owner = Mission(repo, state_dir=root / "state")
    identity = peers.identity(owner)
    app = application()
    with ExitStack() as stack:
        workers = {}
        for name in ("paused", "ready"):
            checkout = root / name
            subprocess.run(["git", "clone", "-q", repo, checkout], check=True)
            worker = workers[name] = Mission(checkout, state_dir=root / (name + "-state"))
            peers.register(worker, "controller", *identity)
            peers.grant_agents(worker, "controller", provider="local", model="remote-trial", commits=[commit],
                               max_turns=2, lease=900, endpoint=f"http://127.0.0.1:{model.server_port}/v1")
            listener = stack.enter_context(peers.server(worker, port=0, loopback=True))
            thread = threading.Thread(target=listener.serve_forever)
            thread.start()
            stack.callback(thread.join)
            stack.callback(listener.shutdown)
            peers.register(owner, name, *peers.identity(worker), address="127.0.0.1",
                           port=listener.server_address[1], loopback=True)
        agents.set_accepting(workers["paused"], False)
        (repo / "note").write_text("private draft\n")
        window = Window(owner)
        stack.callback(window.close)
        panel = DispatchDialog(window, owner)
        stack.callback(panel.close)
        panel.show()
        for i in range(2):
            panel.pool.topLevelItem(i).setCheckState(0, C.Qt.Checked)
        panel.brief.setPlainText("Fix the broken note and verify it.")

        def approve(review):
            assert review.windowTitle() == "Review remote task"
            next(b for b in review.findChildren(W.QPushButton) if b.text() == "Dispatch agent").click()
            return review.result()

        def settle():
            until = time.monotonic() + 40
            while panel.job and time.monotonic() < until:
                app.processEvents()
                time.sleep(.02)
            assert not panel.job, "No response from the peer"

        with patch.object(W.QDialog, "exec", approve):
            panel.submit.click()
        settle()
        sent = panel.selected()
        assert sent and sent["worker"] == "ready" and sent["commit"] == commit, panel.note.text()
        print("Mission Control dispatched the reviewed commit, skipping the paused worker.", flush=True)
        assert not workers["paused"].tasks() and not owner.tasks()
        worker = workers["ready"]
        deadline = time.monotonic() + 920
        while time.monotonic() < deadline:
            panel.refresh.click()
            settle()
            if panel.selected()["state"] in agents.DONE:
                break
            time.sleep(2)
        assert panel.selected()["state"] == "finished", panel.selected()
        with patch.object(panel, "show_patch") as review:
            panel.patch.click()
            settle()
            review.assert_called_once()
            assert b"-broken\n+fixed\n" in review.call_args.args[0]
        task, = worker.tasks()
        assert task["cleanup"] == "complete" and task["id"] == panel.selected()["task"]
        assert (repo / "note").read_text() == "private draft\n"
        assert (worker.repo / "note").read_text() == "broken\n"
        assert len(model.calls) == 2 and "private draft" not in json.dumps(model.calls)
        peers.revoke_agents(worker, "controller")
        try:
            agents.patch(owner, sent["id"])
        except PermissionError:
            print("Verified remote export, worker cleanup, draft preservation and revocation.", flush=True)
        else:
            raise AssertionError("A revoked grant must not retrieve an export")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dispatch", action="store_true", help="Run a remote coding agent across loopback peers")
    mode.add_argument("--verify", action="store_true", help="Opt in to verifying the agent patch in a third VM")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Model) as model:
        model.calls = []
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            if args.dispatch:
                dispatch_trial(Path(tmp), model)
            else:
                trial(Path(tmp), model, verify=args.verify)
        finally:
            model.shutdown()
