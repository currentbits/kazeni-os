#!/usr/bin/env python3
"""Exercise the native launcher with real local inference and a disposable test repository."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni.mission_ui import Mission, Window, application
from kazeni import device
from kazeni.providers import DEFAULT_ENDPOINT, local_models


def exercise(repo, model, endpoint):
    repo.mkdir()
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid",
                    "commit", "--allow-empty", "-qm", "seed"], check=True)
    app = application()
    mission = Mission(repo)
    window = Window(mission)
    window.show()
    output = ROOT / "out" / f"agent-{int(time.time())}"
    output.mkdir()
    print("Captures", output, flush=True)

    def launch():
        dialog = app.activeModalWidget()
        dialog.prompt.setPlainText("Create a file called greeting.txt containing Hello Kazeni. Verify it then call finish.")
        dialog.title.setText("Add a welcome message")
        if model:
            dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
            dialog.endpoint.setText(endpoint)
            dialog.model.setEditText(model)
        dialog.limit.setValue(8)
        dialog.grab().save(str(output / "launch.png"))
        dialog.submit.click()

    try:
        QTimer.singleShot(200, launch)
        window.new.click()
        deadline = time.monotonic() + 480
        last = None
        while time.monotonic() < deadline:
            QTest.qWait(250)
            if isinstance(app.activeModalWidget(), QMessageBox):
                raise RuntimeError(app.activeModalWidget().text())
            task = window.tasks.get(window.current)
            if not task or "agent" not in task:
                continue
            run = task["agent"]
            state = (task["state"], run["state"], run["step"])
            if last != state:
                print(task["id"], state, run["events"][-1]["text"][:150], flush=True)
                last = state
            if run["state"] in ("failed", "stopped"):
                raise RuntimeError(run["events"][-1])
            if task["state"] == "closed" and run["state"] == "finished":
                break
        else:
            raise TimeoutError("Agent did not finish")
        if task["outcome"] != "success" or task["cleanup"] != "complete":
            raise RuntimeError(task)
        if b"+Hello Kazeni" not in window.review.patch or (repo / "greeting.txt").exists():
            raise RuntimeError("Unexpected patch or host mutation")
        subprocess.run([*git, "apply", "--check", "-"], input=window.review.patch, check=True)
        for tab, name in [(window.panel, "activity"), (window.review, "review")]:
            window.tabs.setCurrentWidget(tab)
            QTest.qWait(300)
            window.grab().save(str(output / (name + ".png")))
        print("Passed. Agent exported a valid patch and the VM closed.")
    finally:
        for record in mission.tasks():
            if record["state"] != "closed":
                mission.cancel(record["id"])
        deadline = time.monotonic() + 30
        while any(t["state"] != "closed" for t in mission.tasks()) and time.monotonic() < deadline:
            QTest.qWait(200)
        window.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--model")
    choice.add_argument("--device", action="store_true")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    args = parser.parse_args()
    if args.device and not device.available():
        parser.error("Run make model-setup first")
    if args.model and args.model not in local_models(args.endpoint):
        parser.error("Choose a model advertised by the local server")
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp) / "welcome", args.model, args.endpoint)
