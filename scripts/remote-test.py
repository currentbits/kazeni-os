#!/usr/bin/env python3
"""Pair a private test browser with a loopback mTLS worker and a real disposable VM."""
from contextlib import contextmanager
import argparse
import base64
import http.client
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
from kazeni import coding, peers, remote, workers
from kazeni.controller import IMAGE
from kazeni.mission import Mission

HOST = "kazeni.test.ts.net"
LOGIN = "owner@example.invalid"


@contextmanager
def running(listener):
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()
    try:
        yield listener
    finally:
        listener.shutdown()
        thread.join()


@contextmanager
def fixture(base, image=IMAGE):
    repo = base / "Kazeni"
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=" + LOGIN,
                    "commit", "-qm", "Remote test", "--allow-empty"], check=True)
    hub = Mission(repo, state_dir=base/"hub")
    worker = Mission(repo, image=image, state_dir=base/"worker")
    peers.register(worker, "controller", *peers.identity(hub), scopes=peers.SCOPES)
    gateway = remote.Gateway(hub)
    with peers.server(worker, port=0, loopback=True) as peer, remote.server(gateway, HOST) as browser:
        peers.register(hub, "studio", *peers.identity(worker), address="127.0.0.1",
                       port=peer.server_address[1], loopback=True)
        with running(peer), running(browser):
            yield worker, gateway, browser.server_address


def request(path, body, token="", expected=200):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(30)
        sock.connect(path)
        conn = http.client.HTTPConnection(HOST)
        conn.sock = sock
        conn.request("POST", "/api", json.dumps(body), {"Origin": "https://" + HOST,
                     "Content-Type": "application/json", "Tailscale-User-Login": LOGIN,
                     "Authorization": "Bearer " + token})
        reply = conn.getresponse()
        data = json.loads(reply.read())
        if reply.status != expected:
            raise RuntimeError(body["op"], reply.status, data.get("error"))
        return data


def studio_terminal(worker, task):
    from kazeni.mission_ui import Window, application
    from kazeni.studio import StudioDialog
    app = application()
    window = Window(worker)
    studio = window.studio = StudioDialog(window, worker)
    try:
        studio.show()
        terminal = studio.terminal
        studio.tabs.setCurrentWidget(terminal)
        terminal.focus_session(task)
        assert terminal.current == task
        terminal.command.setText("echo guest-$((20+3)) > terminal-check && cat terminal-check")
        assert terminal.run_button.isEnabled()
        terminal.run_button.click()
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline and not terminal.run_button.isEnabled():
            app.processEvents()
            if "Exit 0" in terminal.output.toPlainText():
                break
            time.sleep(.1)
        assert "guest-23\nExit 0" in terminal.output.toPlainText(), terminal.output.toPlainText()
        assert not (worker.repo / "terminal-check").exists()
        print("Studio terminal executed a command only in the selected guest", flush=True)

        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt

        def wait_for(condition):
            deadline = time.monotonic() + 30
            while not condition():
                if time.monotonic() >= deadline:
                    raise TimeoutError(terminal.shell_error.text(), terminal.screen.toPlainText()[-600:])
                app.processEvents()
                time.sleep(.02)

        def enter(command):
            QTest.keyClicks(terminal.screen, command)
            QTest.keyClick(terminal.screen, Qt.Key_Return)

        terminal.shell_button.click()
        wait_for(lambda: terminal.screen.accept_input)
        enter("export studio_value=24 && mkdir trial && cd trial && echo start-$studio_value")
        wait_for(lambda: "start-24" in terminal.screen.toPlainText())
        if os.environ.get("KAZENI_TEST_BROWSER") == "1":
            from studio_browser_trial import exercise
            exercise(worker, session=task, mode="terminal")
            assert not (worker.repo / "browser-check").exists()
            enter('test -z "$browser_value" && echo independent-$studio_value')
            wait_for(lambda: "independent-24" in terminal.screen.toPlainText())
        # Edit two host files while the same guest shell moves under Files.
        for path in ("local-note", "local-check"):
            (worker.repo / path).write_text("unchanged\n")
            assert studio.open_path(path)
            studio.editor.insertPlainText(path + "\n")
        assert studio.open_path("local-note")
        assert studio.editor.toPlainText() == "local-note\nunchanged\n"
        assert (worker.repo / "local-note").read_text() == "unchanged\n"
        studio.editor.setFocus()
        app.processEvents()
        QTest.keyClick(studio.editor, Qt.Key_J, Qt.ControlModifier)
        wait_for(lambda: terminal.isVisible() and terminal.screen.accept_input)
        assert studio.editor.isVisible() and studio.tabs.currentIndex() == 0
        enter("test ! -e ../local-note && echo docked-$studio_value")
        wait_for(lambda: "docked-24" in terminal.screen.toPlainText())
        assert studio.save()
        assert (worker.repo / "local-note").read_text() == "local-note\nunchanged\n"
        assert (worker.repo / "local-check").read_text() == "unchanged\n"
        assert studio.open_path("local-check")
        assert studio.editor.toPlainText() == "local-check\nunchanged\n"
        assert studio.save()
        assert (worker.repo / "local-check").read_text() == "local-check\nunchanged\n"
        studio.tabs.setCurrentWidget(terminal)
        wait_for(lambda: terminal.screen.accept_input)
        print("Two editor buffers and the docked terminal kept independent host and guest state", flush=True)
        terminal.command_button.click()
        terminal.shell_button.click()
        wait_for(lambda: terminal.screen.accept_input)
        enter("echo $PWD/guest-$studio_value")
        wait_for(lambda: "/trial/guest-24" in terminal.screen.toPlainText())
        enter("read -p 'Ready? ' answer && echo reply-$answer")
        wait_for(lambda: "Ready? " in terminal.screen.toPlainText())
        enter("wind")
        wait_for(lambda: "reply-wind" in terminal.screen.toPlainText())
        enter("sleep 60")
        QTest.qWait(800)
        QTest.keyClick(terminal.screen, Qt.Key_C, Qt.ControlModifier)
        enter("echo resumed-$studio_value")
        wait_for(lambda: "resumed-24" in terminal.screen.toPlainText())
        terminal.end_button.click()
        wait_for(lambda: terminal.shell_status.text() == "Guest shell ended")
        assert not (worker.repo / "trial").exists()
        print("Interactive Bash retained environment and directory, read input and handled Ctrl+C", flush=True)
    finally:
        # A failed assertion must not leave the disposable fixture waiting on a modal.
        if sys.exc_info()[0] is not None:
            for buffer in studio.buffers.values():
                buffer.document.setModified(False)
        studio.reject()
        window.close()


def exercise(worker, gateway, path):
    from kazeni.peer_desktop import PeerDesktopConnection
    hub = gateway.mission
    registration, = workers.registrations(hub)
    (_, overview), = workers.refresh_workers(hub, [registration])
    assert "manage" in overview["scopes"]
    invite = gateway.invite(LOGIN, "studio", peers.SCOPES)
    pair = dict(op="pair", code=invite["code"])
    token = request(path, pair)["token"]
    request(path, pair, expected=401)
    def call(op, expected=200, **params):
        return request(path, dict(op=op, **params), token, expected)
    status = call("status")
    assert overview["commit"] == status["commit"]
    task = call("launch", mode="coding", commit=status["commit"])["id"]
    print("Remote VM", task, flush=True)
    try:
        until = time.monotonic() + 370
        while time.monotonic() < until:
            row = call("status")["tasks"][0]
            if row["state"] in ("running", "closed"):
                break
            time.sleep(1)
        if row["state"] != "running":
            raise RuntimeError(row)
        image = base64.b64decode(call("frame", task=task)["png"], validate=True)
        assert image.startswith(b"\x89PNG")
        out = ROOT / "out" / task
        out.mkdir()
        (out / "desktop.png").write_bytes(image)
        viewer = PeerDesktopConnection(hub, "studio", task, registration["fingerprint"], registration["endpoint"])
        frame = viewer.view()
        assert frame["can_control"] and not frame["image"].isNull()
        try:
            connection = viewer.socket
            assert frame["streaming"] and connection is not None
            for _ in range(6):
                frame = viewer.view()
                assert frame["streaming"] and viewer.socket is connection
                assert not frame["image"].isNull()
            assert frame["valid_until"] > time.monotonic()
            viewer.act("take")
            assert viewer.view()["control"] == "mine"
            assert call("status")["tasks"][0]["control"] == "busy"
            assert not worker.execute(task, "echo blocked")["ok"]
            assert viewer.view()["control"] == "mine"
            viewer.act("key", key="esc")
        finally:
            viewer.closed.set()
            viewer.release_on_close()
        assert call("status")["tasks"][0]["control"] == "free"
        print("Native viewer streamed seven frames over one connection, took exclusive input and released on close", flush=True)
        call("take", task=task)
        assert call("status")["tasks"][0]["control"] == "mine"
        assert not worker.execute(task, "echo blocked")["ok"]
        call("key", task=task, key="super+ret")
        time.sleep(2)
        call("type", task=task, text="echo Kazeni")
        call("key", task=task, key="ret")
        call("release", task=task)
        assert worker.execute(task, "echo resumed")["ok"]
        print("Desktop control, agent pause and release passed", flush=True)
        studio_terminal(worker, task)
        assert coding.action(worker._owner, task, "request", package="tree")["ok"]
        row = call("status")["tasks"][0]
        decision = dict(task=task, package="tree", request_id=row["request_id"])
        assert call("approve", **decision)["ok"]
        assert worker.execute(task, "tree --version")["exit_code"] == 0
        assert coding.action(worker._owner, task, "request", package="tree")["ok"]
        call("approve", expected=409, **decision)
        call("deny", task=task, package="tree", request_id=call("status")["tasks"][0]["request_id"])
        print("Package installed, replay refused", flush=True)
        call("cancel", task=task)
        gateway.revoke(invite["id"])
        call("frame", expected=401, task=task)
    finally:
        worker.cancel(task)
        until = time.monotonic()+30
        while time.monotonic() < until and worker._owner.status(task)["state"] != "closed":
            time.sleep(.25)
        assert worker._owner.status(task)["cleanup"] == "complete"
    print("Revocation and VM cleanup passed", flush=True)
    report = workers.launch_remote(hub, registration, "report", overview["commit"])
    try:
        assert any(row["id"] == report for row in workers.remote_status(hub, registration)["tasks"])
        workers.cancel_remote(hub, registration, report)
        until = time.monotonic() + 30
        while time.monotonic() < until and worker._owner.status(report)["state"] != "closed":
            time.sleep(.25)
        assert worker._owner.status(report)["outcome"] == "cancelled"
    finally:
        worker.cancel(report)
    print("Workers verified the revision, launched a report and cancelled it", flush=True)


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", type=Path, default=IMAGE)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, fixture(Path(tmp), args.image) as setup:
        exercise(*setup)
