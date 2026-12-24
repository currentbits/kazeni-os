#!/usr/bin/env python3
"""Exercise two concurrent local coding desktops through standalone Studio."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent
from kazeni.mission import Mission
from kazeni.studio_app import StudioApp, application


def trial(root):
    repo = root / "project"
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
                    "commit", "--allow-empty", "-qm", "Start"], check=True)
    owner = Mission(repo, state_dir=root / "private")
    app = application()
    shell = StudioApp(state_dir=owner.state_dir)

    def wait(predicate, timeout=90):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            if predicate():
                return
            time.sleep(.1)
        raise TimeoutError(f"Timed out at line {predicate.__code__.co_firstlineno}")

    try:
        assert shell.open_path(repo), shell.notice.text()
        shell.show()
        shell.view("desktops")
        split = shell.current.studio.desktops
        ids = [owner.launch("coding", name, 900)["id"] for name in ("Build", "Review")]
        print("Waiting for both isolated coding desktops.", flush=True)

        def ready():
            for record in owner.tasks():
                assert record["state"] != "closed", record
            return set(split.eligible) == set(ids)

        wait(ready, 650)
        left, right = split.panels
        for picker, key, panel in zip(split.pickers, ids, split.panels):
            picker.setCurrentIndex(picker.findData(key))
            panel.watch_button.click()
        wait(lambda: left.seen() and right.seen(), 240)
        assert [left.session, right.session] == ids and not right.can_take
        assert shell.grab().save(str(ROOT / "out/split-live46.png"))
        left.take_button.click()
        wait(lambda: left.review is not None)
        left.confirm_button.click()
        wait(left.input_ready)
        assert left.send_key("esc")
        wait(lambda: "input" not in left.jobs and left.input_ready())
        split.swap.click()
        assert [left.session, right.session] == ids[::-1]
        assert not any(panel.control or panel.watching for panel in split.panels)
        service = shell.current.studio.agent_studio.service
        wait(lambda: all(not service.call("desktop_status", {"session": k})[0]["controlled"] for k in ids))
        print("Both previews live. Swap released control and cleared both previews.", flush=True)
    finally:
        shell.close()
        for task in owner.tasks():
            if task["state"] != "closed":
                owner.cancel(task["id"])
        wait(lambda: all(t["state"] == "closed" for t in owner.tasks()), 120)
        print("Temporary desktops closed.", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        trial(Path(tmp))
