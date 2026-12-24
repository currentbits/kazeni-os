#!/usr/bin/env python3
"""Exercise one KVM guest through Studio, the CLI, HTTP and MCP with scripted inference."""
import base64
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni import desktop_capture, peers, studio_api
from PySide6.QtCore import QEvent
from kazeni.command_session import Bubble
from kazeni.command_window import CommandWindow
from kazeni.mission import Mission
from kazeni.mission_ui import Window, application
from kazeni.studio import StudioDialog
from kazeni.studio_app import StudioApp

PARTIAL = "I’m checking the label in the guest checkout."


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(message)
        action, arguments = [
            ("ask_owner", {"question": "Which label should I use?"}),
            ("request_package", {"package": "tree"}),
            ("guest_exec", {"command": "tree --version && grep -qx broken note && echo alpha > note"}),
            ("finish", {"summary": "Updated note."}),
        ][len(self.server.calls) - 1]
        call = dict(type="function", function=dict(name=action, arguments=json.dumps(arguments)))
        self.send_response(200)
        if len(self.server.calls) == 1:
            assert message["stream"] is True
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def chunk(delta, reason=None):
                data = json.dumps(dict(choices=[dict(index=0, delta=delta, finish_reason=reason)]))
                self.wfile.write(f"data: {data}\n\n".encode())
                self.wfile.flush()

            chunk(dict(content=PARTIAL))
            self.server.streaming.set()
            assert self.server.observed.wait(80)
            chunk(dict(tool_calls=[dict(call, index=0)]), "tool_calls")
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(dict(choices=[dict(message=dict(tool_calls=[call]))])).encode())


def post(mission, operation, **args):
    conn = http.client.HTTPConnection("localhost")
    conn.sock = socket.socket(socket.AF_UNIX)
    try:
        conn.sock.settimeout(45)
        conn.sock.connect(str(studio_api.socket_address(mission)))
        conn.request("POST", "/v1/studio/operations/" + operation, json.dumps(args),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        result = json.load(response)
        assert response.status == 200, result
        return result
    finally:
        conn.close()


def mcp(command, operation, **args):
    requests = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                dict(method="tools/call", params={"name": "studio_" + operation, "arguments": args})]
    payload = "".join(json.dumps(dict(req, id=i, jsonrpc="2.0")) + "\n" for i, req in enumerate(requests, 1))
    output = subprocess.check_output([*command, "mcp"], input=payload, text=True, timeout=30, cwd=ROOT)
    result = json.loads(output.splitlines()[-1])["result"]
    assert not result["isError"], result["content"][0]["text"][:150]
    return result


@contextmanager
def registered_client(owner, state, session):
    """Use a separate controller identity and grant access to exactly one guest."""
    client = Mission(owner.repo, state_dir=state)
    with peers.server(owner, port=0, loopback=True) as listener:
        peers.register(owner, "controller", *peers.identity(client))
        peers.register(client, "lab", *peers.identity(owner), address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
        allowed = ["conversation", "reply", "preview", "patch"]
        peers.grant_studio(owner, "controller", allowed, session=session)
        thread = threading.Thread(target=listener.serve_forever)
        thread.start()
        try:
            cmd = [sys.executable, "-m", "kazeni", "--repo", owner.repo, "studio", "--state-dir", state,
                   "--worker", "lab", "--allow-private", "--allow-write"]
            listing = json.loads(subprocess.check_output([*cmd, "tools"], timeout=20, cwd=ROOT))
            assert {item["name"] for item in listing["operations"]} == set(allowed)
            yield cmd
        finally:
            try:
                peers.revoke_studio(owner, "controller")
            finally:
                listener.shutdown()
                thread.join()


def trial(root, model):
    repo = root / "repo"
    subprocess.run(["git", "init", "-q", repo], check=True)
    git = ["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid"]
    note = repo / "note"
    note.write_text("broken\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Start"], check=True)
    owner = Mission(repo, state_dir=root / "state")
    api = studio_api.Service(Mission(repo, state_dir=owner.state_dir), allow_write=True, allow_private=True)
    command = [sys.executable, "-m", "kazeni", "--repo", repo, "studio",
               "--state-dir", owner.state_dir, "--allow-private", "--allow-write"]

    def cli(operation, **args):
        return json.loads(subprocess.check_output([*command, "call", operation, "--json", json.dumps(args)],
                                                  timeout=30, cwd=ROOT))

    app = application()

    def wait_for(predicate, timeout=60):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            # This manual event loop must also retire widgets removed by deleteLater().
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            if predicate():
                return
            time.sleep(.1)
        raise TimeoutError(f"Trial timed out at line {predicate.__code__.co_firstlineno}")

    window = Window(owner)
    window.show()
    studio = window.studio = StudioDialog(window, owner)
    studio.resize(1400, 900)
    studio.show()
    studio.activateWindow()
    view = studio.orchestration
    with studio_api.http_server(api) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            options = dict(prompt="Ask which label to put in note and replace the old label.",
                           model="trial", endpoint=f"http://127.0.0.1:{model.server_port}/v1", turns=4, minutes=15)
            plan = cli("plan_launch", **options)
            assert plan["settings"]["expected_commit"] == subprocess.check_output(
                [*git, "rev-parse", "HEAD"], text=True).strip()
            start = cli("events")
            session = post(owner, "launch", reviewed=plan["token"], **options)["id"]
            window.refresh()
            studio.show_orchestration(session)
            assert view.current == session
            print("CLI plan launched over HTTP. Waiting for the KVM desktop.", flush=True)

            def question():
                task, = owner.tasks()
                assert task["state"] != "closed", task
                return (task.get("agent") or {}).get("state") == "question"

            shell = StudioApp(state_dir=owner.state_dir)
            shell.show()
            try:
                assert shell.open_path(repo), shell.notice.text()
                local = shell.current.studio.agent_studio
                wait_for(model.streaming.is_set, 920)
                wait_for(lambda: (local.chat.chat or {}).get("partial") == PARTIAL)
                assert local.chat.partial.body.text() == PARTIAL
                stream = post(owner, "live_conversation", session=session)
                assert stream["partial"] == PARTIAL and stream["state"] == "thinking"
                assert cli("live_conversation", session=session) == stream
                assert mcp(command, "live_conversation", session=session)["structuredContent"] == stream
                local.desktop.watch_button.click()
                wait_for(local.desktop.seen)
                assert shell.grab().save(str(ROOT / "out/standalone46.png"))
                model.observed.set()
                wait_for(question, 920)
                wait_for(lambda: local.chat.chat["state"] == "question")
                assert not post(owner, "live_conversation", session=session)["partial"]
                shell.view("desktops")
                split = shell.current.studio.desktops
                wait_for(lambda: session in split.eligible)
                picker = split.pickers[0]
                picker.setCurrentIndex(picker.findData(session))
                split.panels[0].watch_button.click()
                wait_for(split.panels[0].seen)
                split.swap.click()
                assert split.selected == [None, session]
                assert not any(panel.watching for panel in split.panels)
                split.panels[1].watch_button.click()
                wait_for(split.panels[1].seen)
                assert not split.panels[1].can_take
                split.chat_buttons[1].click()
                wait_for(lambda: local.chat.turn and local.isVisible())
                print("Verified streamed text before tool execution, standalone chat and split guest views.", flush=True)
            finally:
                model.observed.set()
                shell.close()
                shell.deleteLater()
                studio.activateWindow()
            chat = post(owner, "conversation", session=session)
            assert chat["turn"] and chat["question"] == "Which label should I use?", chat
            if os.environ.get("KAZENI_TEST_BROWSER") == "1":
                from studio_browser_trial import exercise
                exercise(owner, chat["question"], session)
                wait_for(lambda: not post(owner, "desktop_status", session=session)["controlled"])
                assert post(owner, "conversation", session=session)["turn"] == chat["turn"]
            wait_for(lambda: not view.preview.image.isNull() and chat["question"] in view.chat.thread.toPlainText())
            assert studio.grab().save(str(ROOT / "out/studio-live46.png"))
            studio.show_agent_studio(session)
            workspace = studio.agent_studio
            wait_for(lambda: workspace.chat.turn == chat["turn"])
            workspace.chat.entry.setPlainText("Check the label before replying.")
            workspace.save.click()
            wait_for(lambda: workspace.detail["has_draft"])
            detail = post(owner, "thread", session=session)
            assert detail["draft"] == workspace.chat.entry.toPlainText()
            assert cli("threads")["items"][0]["has_draft"]
            assert mcp(command, "thread", session=session)["structuredContent"] == detail
            desktop = workspace.desktop
            desktop.watch_button.click()
            wait_for(lambda: desktop.seen() and desktop.take_button.isEnabled())
            desktop.take_button.click()
            wait_for(lambda: desktop.review is not None)
            desktop.confirm_button.click()
            wait_for(desktop.input_ready)
            assert post(owner, "desktop_status", session=session)["controlled"]
            assert desktop.send_key("esc")
            wait_for(lambda: "input" not in desktop.jobs and desktop.input_ready())
            assert studio.grab().save(str(ROOT / "out/agent-studio46.png"))
            workspace.show_teams()
            wait_for(lambda: not post(owner, "desktop_status", session=session)["controlled"])
            workspace.terminal.click()
            assert studio.terminal_page.holds(studio.terminal)
            studio.show_agent_studio()
            workspace.files.click()
            assert studio.tabs.currentWidget() is studio.files_page
            studio.show_orchestration(session)
            print("Agent Studio saved a private draft, controlled the guest and released it on tab change.", flush=True)
            board = cli("command_overview")
            assert board["sessions"]["items"][0]["id"] == session and board["requests"]["total"] == 1
            assert post(owner, "command_overview") == board
            assert mcp(command, "command_overview")["structuredContent"] == board
            centre = CommandWindow(window, owner)
            centre.show()
            centre.activateWindow()
            try:
                wait_for(lambda: centre.session.turn == chat["turn"])
                centre.tabs.setCurrentWidget(centre.inbox)
                assert centre.inbox.queue.count() == 1
                centre.inbox.inspect.click()
                wait_for(lambda: centre.current == session and centre.session.turn == chat["turn"])
                centre.session.watch_button.click()
                wait_for(lambda: not centre.session.screen.image.isNull())
                questions = [bubble.body.text() for bubble in centre.session.findChildren(Bubble)
                             if bubble.isVisible() and bubble.kind == "question"]
                assert questions == [chat["question"]], questions
                assert centre.grab().save(str(ROOT / "out/command-live46.png"))
                print("Verified the Command Centre inbox, selected turn, live VM and three overview transports.",
                      flush=True)
            finally:
                centre.close()
                studio.activateWindow()
            frame = post(owner, "preview", session=session)
            desktop_capture.validate_png(base64.b64decode(frame["data"], validate=True))
            image = mcp(command, "preview", session=session)["content"][1]
            assert image["type"] == "image" and image["mimeType"] == "image/png"
            desktop_capture.validate_png(base64.b64decode(image["data"], validate=True))
            changes = mcp(command, "events", cursor=start["cursor"])["structuredContent"]
            assert any(row["id"] == session and row["question"] for row in changes["items"]), changes
            status = cli("desktop_status", session=session)
            lease = post(owner, "desktop_take", session=session, reviewed=status["token"])
            assert mcp(command, "desktop_key", session=session, key="esc", **lease)["structuredContent"]["ok"]
            assert cli("desktop_release", session=session, **lease)["ok"]
            wait_for(question)
            print("Observed the question through events and exercised the desktop input lease.", flush=True)
            with registered_client(owner, root / "controller", session) as remote:
                def preview_ready():
                    reply = mcp(remote, "preview", session=session)
                    if reply["structuredContent"]["pending"]:
                        return False
                    remote_frame = reply["content"][1]
                    desktop_capture.validate_png(base64.b64decode(remote_frame["data"], validate=True))
                    return True

                wait_for(preview_ready)
                turn = mcp(remote, "conversation", session=session)["structuredContent"]
                assert turn["question"] == chat["question"] and turn["turn"]
                client = Mission(repo, state_dir=root / "controller")
                viewer = CommandWindow(window, client)
                viewer.show()
                viewer.activateWindow()
                try:
                    wait_for(lambda: viewer.worker_list.count() == 1)
                    viewer.tabs.setCurrentWidget(viewer.workers)
                    viewer.connect.click()
                    wait_for(lambda: viewer.current == session and viewer.session.turn == turn["turn"])
                    assert viewer.session.worker == "lab" and "sessions" not in viewer.remote.specs
                    viewer.session.watch_button.click()
                    wait_for(lambda: not viewer.session.screen.image.isNull())
                    assert viewer.grab().save(str(ROOT / "out/command-worker46.png"))
                    print("Verified a single-session worker view without listing access.", flush=True)
                finally:
                    viewer.close()
                    studio.activateWindow()
                answer = mcp(remote, "reply", session=session, turn=turn["turn"], text="Use alpha please.")
                assert answer["structuredContent"]["queued"]
                print("Verified the remote preview and reply through a session-scoped MCP grant.", flush=True)
                wait_for(lambda: owner.tasks()[0].get("pending_package") == "tree")
                request, = cli("pending_requests")["items"]
                assert request["kind"] == "package" and request["session"] == session
                approvals = CommandWindow(window, owner)
                approvals.show()
                approvals.activateWindow()
                try:
                    approvals.tabs.setCurrentWidget(approvals.inbox)
                    wait_for(lambda: approvals.inbox.approve.isVisible() and approvals.inbox.approve.isEnabled())
                    approvals.inbox.approve.click()
                    assert approvals.inbox.confirm.isVisible()
                    assert approvals.grab().save(str(ROOT / "out/command-package46.png"))
                    approvals.inbox.cancel.click()
                    assert cli("pending_requests")["items"] == [request]
                finally:
                    approvals.close()
                    studio.activateWindow()
                decision = post(owner, "package_decide", session=session, request_id=request["request_id"],
                                package="tree", approve=True)
                assert decision["decision"] == "installed", decision
                wait_for(lambda: owner.tasks()[0]["state"] == "closed", 920)
                task, = owner.tasks()
                assert task["cleanup"] == "complete" and task["outcome"] == "success", task
                assert len(model.calls) == 4 and "Use alpha please." in json.dumps(model.calls[1])
                remote_patch = mcp(remote, "patch", session=session)["structuredContent"]
                assert "-broken\n+alpha\n" in remote_patch["patch"]
            closed = post(owner, "events", cursor=changes["cursor"])
            assert any(row["id"] == session and row["state"] == "closed" for row in closed["items"])
            print("Verified package approval, remote export, grant removal and closed event.", flush=True)
            window.refresh()
            wait_for(lambda: view.review.file_list.count() == 1)
            assert studio.grab().save(str(ROOT / "out/studio-review46.png"))
            studio.close()
            review = cli("review_patch", session=session)
            assert "-broken\n+alpha\n" in review["patch"] and note.read_text() == "broken\n"
            post(owner, "apply_patch", session=session, reviewed=review["token"])
            assert note.read_text() == "alpha\n" and not subprocess.check_output([*git, "diff", "--cached"])
            print("Verified exported diff in Studio and CLI, reviewed HTTP apply, unchanged index and VM cleanup.")
        finally:
            server.shutdown()
            thread.join()
            studio.shutdown()
            window.studio = None
            window.close()
            for task in owner.tasks():
                if task["state"] != "closed":
                    owner.cancel(task["id"])
                    wait_for(lambda: owner._owner.status(task["id"])["state"] == "closed")
            app.processEvents()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Model) as model:
        model.calls = []
        model.streaming = threading.Event()
        model.observed = threading.Event()
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            trial(Path(tmp), model)
        finally:
            model.shutdown()
