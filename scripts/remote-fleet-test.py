#!/usr/bin/env python3
"""Exercise remote scheduling and inference over pinned loopback peers with KVM guests."""
import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6 import QtCore as C, QtWidgets as W
from kazeni import agent_dispatch, peers, remote_fleet, remote_handoff, shared_model
from kazeni import model_routing, remote_workflow, workspace_sync, workspaces
from kazeni.agent_memory import MemoryLibrary
from kazeni.workflow_dispatch import WorkflowDialog
from kazeni.dispatch_panel import DispatchDialog
from kazeni.fleet_dashboard import FleetDashboard
from kazeni.handoff_dialog import HandoffDialog
from kazeni.model_manager import ModelManager
from kazeni.mission import Mission
from kazeni.mission_ui import Launch, Window, application
from kazeni.remote_chat_dialog import RemoteChatDialog


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = message["model"]
        calls = self.server.calls.setdefault(model, [])
        calls.append(message)
        if model == "alpha" and len(calls) == 1:
            name, args = "ask_owner", {"question": "Which label should I use?"}
        elif model == "creator" and len(calls) == 1:
            name = "guest_exec"
            args = {"command": "grep -qx broken note && echo alpha > note"}
        elif model == "successor" and len(calls) == 1:
            name = "guest_exec"
            args = {"command": "grep -qx alpha note && echo continued >> note"}
        elif len(calls) == (2 if model == "alpha" else 1):
            assert model in ("alpha", "beta", "shared")
            name = "guest_exec"
            args = {"command": f"grep -qx broken note && echo {model} > note"}
        else:
            name, args = "finish", {"summary": "Updated note."}
        call = dict(type="function", function=dict(name=name, arguments=json.dumps(args)))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(dict(choices=[dict(message=dict(tool_calls=[call]))])).encode())


def wait_for(predicate, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        W.QApplication.processEvents()
        if predicate():
            return
        time.sleep(.1)
    raise TimeoutError(f"Trial timed out at line {predicate.__code__.co_firstlineno}")


def shared_trial(window, owner, worker):
    manager = ModelManager(window, owner)
    manager.show()
    manager.tabs.setCurrentIndex(1)
    manager.remote_check.click()
    wait_for(lambda: manager.job is None)
    assert manager.launch.isEnabled(), manager.remote_result.text()
    manager.launch.click()
    assert manager.selection["expected_peer"] == peers.destination(owner, "alpha")
    assert manager.selection["model"] == "shared"
    # Exchange a saved workspace independently of the model grant.
    saved = workspaces.create(worker, "Release notes")
    key = saved["id"]
    workspaces.save_memory(worker, key, "Workspace context from alpha.", saved["revision"])
    offer = workspace_sync.offer(worker, "controller", key)
    workspace_sync.publish(worker, "controller", key, offer["token"])
    incoming = workspace_sync.preview(owner, "alpha", key)
    assert incoming["local"] is None
    workspace_sync.pull(owner, "alpha", key, incoming["token"])
    workspace_sync.unpublish(worker, "controller", key)
    library = MemoryLibrary(owner.repo, owner.state_dir)
    pin = library.create("Conventions", "Follow the note format.", "Private source label", pinned=True)
    library.create("Other", "Unselected project memory.")
    form = Launch(window, workspace_id=key)
    assert form.memory_ids == (pin.id,) and not form.memory.isChecked()
    form.memory.setChecked(True)
    form.provider.setCurrentIndex(form.provider.findData("peer"))
    form.model.setEditText(manager.selection["model"])
    form.prompt.setPlainText("Update the note using the shared model.")
    form.limit.setValue(3)
    with patch.object(form, "confirm_memory", return_value=True) as confirm:
        form.submit.click()
        confirm.assert_called_once()
        reviewed = confirm.call_args.args[0]
        assert "Workspace context from alpha." in reviewed and "Follow the note format." in reviewed
    print("Pulled a reviewed workspace and confirmed pinned context.", flush=True)
    assert form.result() and form.settings["endpoint"] == "alpha", form.problem.text()
    comparison = model_routing.compare(owner, shared_model.routing_destinations(owner), "shared")
    assert comparison["recommended_worker"] == "alpha", comparison
    form.settings.update(model_routing.approve(owner, comparison, "alpha", expected_model="shared", recheck=True))
    owner.launch_agent("Shared inference", 900, **form.settings)
    print("Started a local VM using a peer model.", flush=True)
    wait_for(lambda: owner.tasks()[0]["state"] == "closed", 920)
    task, = owner.tasks()
    assert task["outcome"] == "success" and task["cleanup"] == "complete", task
    assert task["agent"]["state"] == "finished"
    assert b"-broken\n+shared\n" in owner.patch(task["id"])
    assert not worker.tasks()
    print("Verified local patch and cleanup. The model worker started no VM.", flush=True)


def handoff_trial(window, owner, recipient, source, stack, endpoint):
    peers.grant_agents(recipient, "controller", provider="local", model="successor", commits=[source["commit"]],
                       max_turns=3, lease=900, endpoint=endpoint, handoff=True)
    record = remote_handoff.fetch(owner, source["dispatch"])
    review = remote_handoff.review(owner, record["id"])
    assert b"-broken\n+alpha\n" in review["patch"]
    targets = {name: peers.destination(owner, name) for name in ("alpha", "beta")}
    dialog = HandoffDialog(window, owner, review, targets)
    stack.callback(dialog.close)
    dialog.show()
    assert dialog.target.count() == 1 and dialog.target.currentText() == "beta"
    dialog.prompt.setPlainText("Verify the first label and append the second line.")
    agent_dispatch.set_accepting(recipient, False)
    dialog.check.click()
    wait_for(lambda: dialog.job is None)
    assert not dialog.send.isEnabled() and dialog.note.text(), dialog.note.text()
    paused, = agent_dispatch.capacity(owner, ["beta"], expected=targets)
    assert paused["available"] == 0 and "paused" in paused["reason"].lower(), paused
    assert not remote_handoff.inbound_staged(recipient) and len(recipient.tasks()) == 1
    agent_dispatch.set_accepting(recipient, True)
    print("Verified handoff refused while paused. Waiting for the recipient to have capacity.", flush=True)

    def ready():
        dialog.check.click()
        wait_for(lambda: dialog.job is None)
        if dialog.send.isEnabled():
            return True
        assert "available memory" in dialog.note.text(), dialog.note.text()
        assert not remote_handoff.inbound_staged(recipient) and len(recipient.tasks()) == 1
        time.sleep(2)
        return False

    wait_for(ready, 900)
    assert dialog.send.isEnabled(), dialog.note.text()
    dialog.send.click()
    wait_for(lambda: dialog.job is None)
    sent = dialog.result_record
    assert sent and sent["worker"] == "beta" and sent["state"] == "dispatched", (sent, dialog.note.text())
    print("Handed the verified alpha patch to beta for a fresh VM.", flush=True)

    def complete():
        state = remote_handoff.status(owner, record["id"])
        assert state["state"] in ("dispatched", "finished"), state
        return state["state"] == "finished"

    wait_for(complete, 920)
    assert b"-broken\n+alpha\n+continued\n" in remote_handoff.patch(owner, record["id"])
    assert len(recipient.tasks()) == 2 and all(t["cleanup"] == "complete" for t in recipient.tasks())
    dashboard = FleetDashboard(window, owner)
    stack.callback(dashboard.close)
    dashboard.show()
    wait_for(lambda: dashboard.job is None)
    link, = dashboard.handoffs
    assert link.source == ("remote", source["dispatch"]) and link.target == ("remote", sent["dispatch"])
    assert dashboard.sessions.topLevelItemCount() == 3
    print("Verified cumulative export, cleanup and the handoff link in Topology.", flush=True)


def fleet_trial(window, owner, workers, stack, endpoint):
    alpha, beta = workers
    agent_dispatch.set_accepting(beta, False)
    panel = DispatchDialog(window, owner)
    stack.callback(panel.close)
    panel.show()
    for i in range(2):
        panel.pool.topLevelItem(i).setCheckState(0, C.Qt.Checked)
    panel.gpu.setCurrentIndex(panel.gpu.findData("prefer"))
    panel.brief.setPlainText("Ask me for a label and update the note.")
    panel.add.click()
    panel.pages.currentWidget().setPlainText("Use the worker label in the note.")

    def approve(review):
        next(b for b in review.findChildren(W.QPushButton) if b.text() == "Schedule fleet").click()
        return review.result()

    with patch.object(W.QDialog, "exec", approve):
        panel.submit.click()
    wait_for(lambda: panel.job is None)
    fleet, = remote_fleet.fleets(owner)
    assert fleet["gpu_policy"] == "prefer"
    panel.close()

    def current():
        result = remote_fleet.load(owner, fleet["id"])
        assert result["state"] not in ("failed", "partial", "cancelled"), result
        return result["assignments"]

    # The detached coordinator can legitimately spend part of its placement window
    # waiting for host memory. No assignment may be sent to a paused worker.
    def placed():
        first, second = current()
        assert second["state"] == "waiting" and second["dispatch"] is None
        if first["state"] in ("waiting", "unknown"):
            # Placement journals an uncertain dispatch before sending it.
            if first["state"] == "unknown":
                assert first["dispatch"] and first["worker"] == "alpha"
            assert not beta.tasks()
            return False
        assert first["state"] in ("running", "queued", "starting"), first
        return True

    wait_for(placed, 900)
    first, second = current()
    assert first["worker"] == "alpha" and second["state"] == "waiting", (first, second)
    agent_dispatch.set_accepting(alpha, False)
    print("First task placed. Second waiting for capacity after closing the panel.", flush=True)
    chat = RemoteChatDialog(window, owner, first["dispatch"])
    stack.callback(chat.close)
    chat.show()
    wait_for(lambda: chat.job is None and chat.turn and "Which label" in chat.thread.toPlainText(), 800)
    chat.entry.setPlainText("Use alpha please.")
    chat.send_button.click()
    wait_for(lambda: chat.job is None and not chat.entry.toPlainText())
    chat.close()
    wait_for(lambda: current()[0]["state"] == "finished", 300)
    assert current()[1]["state"] == "waiting" and not beta.tasks()
    print("Answered the remote question. Resuming the second worker.", flush=True)
    agent_dispatch.set_accepting(beta, True)
    wait_for(lambda: current()[1]["state"] == "finished", 920)
    assert remote_fleet.load(owner, fleet["id"])["state"] == "finished"
    for i, name in enumerate(("alpha", "beta")):
        assert current()[i]["worker"] == name
        assert f"-broken\n+{name}\n".encode() in remote_fleet.patch(owner, fleet["id"], i)
        task, = workers[i].tasks()
        assert task["cleanup"] == "complete" and task["outcome"] == "success"
    assert not owner.tasks()
    dashboard = FleetDashboard(window, owner)
    stack.callback(dashboard.close)
    dashboard.show()
    wait_for(lambda: dashboard.job is None)
    dashboard.refresh_button.click()
    wait_for(lambda: dashboard.job is None)
    assert len(dashboard.checks) == 2 and all(c.state == "Online" for c in dashboard.checks.values()), dashboard.checks
    assert dashboard.sessions.topLevelItemCount() == 2
    print("Verified both patches, guest cleanup, worker health and dashboard sessions.", flush=True)
    dashboard.close()
    handoff_trial(window, owner, beta, current()[0], stack, endpoint)


def workflow_trial(window, owner, workers, stack):
    dialog = WorkflowDialog(window, owner)
    stack.callback(dialog.close)
    dialog.show()
    for i, (name, task) in enumerate([("alpha", "Set the note to alpha."),
                                     ("beta", "Check the first change, then append continued.")]):
        page = dialog.pages.widget(i)
        page.worker.setCurrentText(name)
        page.prompt.setPlainText(task)
    assert dialog.submit.isEnabled() and not dialog.automatic.isChecked()
    dialog.check.click()
    wait_for(lambda: dialog.job is None)
    assert dialog.note.text().count("Ready") == 2, dialog.note.text()
    processes = []
    launch = remote_workflow.launch

    def track(*args, **kwargs):
        process = subprocess.Popen(*args, **kwargs)
        processes.append(process)
        return process

    dialog.recoverable.setChecked(True)
    dialog.mission_recovery.setChecked(True)
    with patch.object(W.QDialog, "exec", return_value=W.QDialog.Accepted), \
            patch.object(remote_workflow, "launch", side_effect=lambda *a, **kw: launch(*a, popen=track, **kw)):
        dialog.submit.click()
        wait_for(lambda: dialog.job is None)
    assert dialog.current(), dialog.note.text()
    key = dialog.current()["id"]

    def current():
        return remote_workflow.load(owner, key)

    wait_for(lambda: current()["stages"][0]["state"] in remote_workflow.ACTIVE)
    dispatch_id = current()["stages"][0]["dispatch"]
    coordinator, = processes
    assert coordinator.poll() is None and dispatch_id
    coordinator.terminate()
    coordinator.wait(timeout=10)
    assert not remote_workflow.coordinating(owner, key)
    print("Stopped the coordinator after the first dispatch. Requesting a recovery scan.", flush=True)
    window.recover_workflows()
    wait_for(lambda: remote_workflow.coordinating(owner, key))
    assert current()["recovery"]["total"] == 1
    assert current()["stages"][0]["dispatch"] == dispatch_id
    print("Mission Control resumed the same dispatch with transfers on hold.", flush=True)

    def reached(state):
        run = remote_workflow.load(owner, key)
        assert run["state"] in ("running", "held", "finished"), run
        return run["state"] == state and not remote_workflow.coordinating(owner, key)

    wait_for(lambda: reached("held"), 950)
    assert not workers[1].tasks() and not remote_handoff.records(owner)
    assert current()["stages"][0]["dispatch"] == dispatch_id and len(workers[0].tasks()) == 1
    control = FleetDashboard(window, owner)
    stack.callback(control.close)
    control.show()
    wait_for(lambda: control.job is None)
    stage, = control.control.stages.entries
    assert stage.target == ("workflow", key)
    routed = []
    control.open_workflow.connect(routed.append)
    control.control.stages.present[0][3].click()
    assert routed == [key]
    assert b"-broken\n+alpha\n" in remote_workflow.patch(owner, key, 0)
    print("Verified first export and hold before any upload. Approving transfer.", flush=True)
    dialog.poll()
    with patch("kazeni.workflow_dispatch.confirm", return_value=True):
        dialog.transfer.click()
        wait_for(lambda: dialog.job is None)
    assert dialog.current()["automatic_transfer"], dialog.note.text()
    wait_for(lambda: reached("finished"), 950)
    assert b"-broken\n+alpha\n+continued\n" in remote_workflow.patch(owner, key)
    for worker in workers:
        task, = worker.tasks()
        assert task["cleanup"] == "complete" and task["outcome"] == "success", task
    dashboard = FleetDashboard(window, owner)
    stack.callback(dashboard.close)
    dashboard.show()
    wait_for(lambda: dashboard.job is None)
    assert len(dashboard.handoffs) == 1
    assert any(e.category == "Handoff" for e in dashboard.timeline.events)
    print("Verified the cumulative patch, timeline handoff and cleanup on both workers.", flush=True)


def trial(root, model, shared, workflow):
    repo = root / "repo"
    subprocess.run(["git", "init", "-q", repo], check=True)
    git = ["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid"]
    note = repo / "note"
    note.write_text("broken\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Start"], check=True)
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip()
    owner = Mission(repo, state_dir=root / "state")
    endpoint = f"http://127.0.0.1:{model.server_port}/v1"
    app = application()
    with ExitStack() as stack:
        workers = []
        for name in (("alpha",) if shared else ("alpha", "beta")):
            checkout = root / name
            subprocess.run(["git", "clone", "-q", repo, checkout], check=True)
            worker = Mission(checkout, state_dir=root / (name + "-state"))
            workers.append(worker)
            peers.register(worker, "controller", *peers.identity(owner))
            if shared:
                shared_model.grant(worker, "controller", "shared", endpoint=endpoint)
            elif workflow:
                peers.grant_agents(worker, "controller", provider="local",
                                   model="creator" if name == "alpha" else "successor", commits=[commit],
                                   max_turns=3, lease=900, endpoint=endpoint, handoff=name == "beta")
            else:
                peers.grant_agents(worker, "controller", provider="local", model=name, commits=[commit],
                                   max_turns=4, max_agents=1, lease=900, endpoint=endpoint, chat=True)
            listener = stack.enter_context(peers.server(worker, port=0, loopback=True))
            thread = threading.Thread(target=listener.serve_forever)
            thread.start()
            stack.callback(thread.join)
            stack.callback(listener.shutdown)
            peers.register(owner, name, *peers.identity(worker), address="127.0.0.1",
                           port=listener.server_address[1], loopback=True)
        note.write_text("private draft\n")
        window = Window(owner)
        stack.callback(window.close)
        try:
            if shared:
                shared_trial(window, owner, workers[0])
                assert len(model.calls["shared"]) == 2
                first = json.dumps(model.calls["shared"][0])
                for text in ("Workspace context from alpha.", "Follow the note format."):
                    assert first.count(text) == 1
                assert "Private source label" not in first and "Unselected project memory." not in first
                print("Verified the model received only the selected context.", flush=True)
            elif workflow:
                workflow_trial(window, owner, workers, stack)
                assert [len(model.calls[name]) for name in ("creator", "successor")] == [2, 2]
            else:
                fleet_trial(window, owner, workers, stack, endpoint)
                assert len(model.calls["successor"]) == 2
                assert "Use alpha please." not in json.dumps(model.calls["successor"])
                assert "Use alpha please." in json.dumps(model.calls["alpha"][1])
                assert "Use alpha please." not in json.dumps(model.calls["beta"])
            assert note.read_text() == "private draft\n" and "private draft" not in json.dumps(model.calls)
            assert all((w.repo / "note").read_text() == "broken\n" for w in workers)
        finally:
            for run in remote_workflow.workflows(owner):
                if run["state"] in ("held", "running"):
                    remote_workflow.cancel(owner, run["id"])
            for fleet in remote_fleet.fleets(owner):
                if fleet["state"] != "finished":
                    remote_fleet.cancel(owner, fleet["id"])
            for host in [owner, *workers]:
                for task in host.tasks():
                    if task["state"] != "closed":
                        host.cancel(task["id"])
                        wait_for(lambda: host._owner.status(task["id"])["state"] == "closed")
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--shared", action="store_true")
    mode.add_argument("--workflow", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Model) as model:
        model.calls = {}
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            trial(Path(tmp), model, args.shared, args.workflow)
        finally:
            model.shutdown()
