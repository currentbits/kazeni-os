#!/usr/bin/env python3
"""Exercise a cold supervisor restart between two managed turns on a disposable VM."""
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import budget, sleep_image, usage
from kazeni.controller import IMAGE, acquire
from kazeni.mission import Mission


class LocalModel(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(payload)
        if len(self.server.calls) == 1:
            self.server.waiting.set()
            assert self.server.allow.wait(60)
            tool = "guest_exec"
            arguments = {"command": "echo checkpoint >> proof; cat /proc/sys/kernel/random/boot_id"}
        else:
            tool = "finish"
            arguments = {"summary": "Reviewed after resume"}
        reply = dict(choices=[dict(message=dict(tool_calls=[dict(type="function", function=dict(
            name=tool, arguments=json.dumps(arguments)))]))], usage=dict(prompt_tokens=130, completion_tokens=20))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())


def wait(predicate, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.25)
    raise TimeoutError("Timed out waiting for the test session")


def exercise(base, image, model):
    repo = base / "daylight"
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid",
                    "commit", "-qm", "Start", "--allow-empty"], check=True)
    mission = Mission(repo, image, base / "state")
    usage.save_prices(mission, "local", "trial", {"input": "1", "output": "2"})
    budget.set_limit(mission._owner, "1")
    task = mission.launch_agent("Cold resume", 900, prompt="Verify the checkpoint", limit=3,
                                provider="local", endpoint=f"http://127.0.0.1:{model.server_port}/v1", model="trial")
    key = task["id"]
    directory = mission._owner.path(key)

    def state():
        return mission._owner.status(key)["state"]

    try:
        wait(lambda: model.waiting.is_set() or state() == "closed", 660)
        assert model.waiting.is_set()
        mission.suspend(key)
        model.allow.set()
        wait(lambda: state() in ("suspended", "closed"), 220)
        saved = mission._owner.status(key)
        assert saved["state"] == "suspended", saved
        for name in ("source.tar", "vars.fd", "memory", "continuation"):
            with (directory / "vm" / (name + ".age")).open("rb") as stream:
                assert stream.readline() == b"age-encryption.org/v1\n"
        assert len(model.calls) == 1 and mission.resources()["active"] == 0
        print("Encrypted VM and agent context saved after one model turn", flush=True)
        pid = saved["sleeper_pid"]
        # End only the locked worker of this test, after the VM has exited.
        handle = os.pidfd_open(pid)
        try:
            with (directory / "owner").open("r+b") as lock:
                if acquire(lock) or Path(f"/proc/{pid}/cwd").resolve() != directory:
                    raise RuntimeError("The test worker no longer owns this task")
                signal.pidfd_send_signal(handle, signal.SIGTERM)
                wait(lambda: acquire(lock), 15)
        finally:
            os.close(handle)
        mission = Mission(repo, image, base / "state")
        assert state() == "suspended"
        # Exercise a failed cold restore with a different temporary key. Only
        # this disposable state directory and its test identity are changed.
        identity = sleep_image.identity(directory, create=False)
        original = identity.with_suffix(".original")
        identity.rename(original)
        try:
            sleep_image.identity(directory, create=True)
            mission.suspend(key, resume=True)
            wait(lambda: state() in ("suspended", "running", "closed"), 120)
            retry = mission._owner.status(key)
            assert retry["state"] == "suspended" and retry["suspend_error"], retry
            assert retry["sealed"] == saved["sealed"] and retry["expires_at"] == task["expires_at"]
            assert len(model.calls) == 1
            for name in ("source.tar", "vars.fd", "memory", "continuation"):
                assert (directory / "vm" / (name + ".age")).is_file()
                assert not (directory / "vm" / name).exists()
            print("Wrong key refused before guest execution. Snapshot and agent turn preserved.", flush=True)
        finally:
            original.replace(identity)
        mission.suspend(key, resume=True)
        wait(lambda: state() == "closed", 220)
        final = mission._owner.status(key)
        assert final["outcome"] == "success" and final["expires_at"] == task["expires_at"], final
        assert len(model.calls) == 2 and "Exit 0" in model.calls[1]["messages"][-1]["content"]
        assert mission.patch(key).count(b"+checkpoint") == 1
        assert not (directory / "vm").exists() and not (repo / "proof").exists()
        assert budget.status(mission._owner).spent == Decimal("0.00034")
        print("Passed. Cold restart, original deadline, one command, two model turns and correct budget.")
    except BaseException:
        print(mission.tasks(), (directory / "worker.log").read_text()[-800:])
        raise
    finally:
        model.allow.set()
        if state() != "closed":
            mission.cancel(key)
            wait(lambda: state() == "closed", 45)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=IMAGE)
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as server:
        server.waiting, server.allow, server.calls = threading.Event(), threading.Event(), []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(Path(tmp), parser.parse_args().image, server)
        finally:
            server.shutdown()
