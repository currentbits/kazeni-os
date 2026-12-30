"""Owner-local desktop entry points and the current project's aggregate status."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys

from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .controller import IMAGE
from .mission import Mission
from .project_shelf import _identity

COUNTS = ("running", "queued", "approvals", "failed", "slots")
VIEWS = ("agents", *COUNTS)
RECORD_LIMIT = 16384
STATE_ERRORS = (OSError, ValueError, LookupError, subprocess.SubprocessError)


def owner_desktop():
    for path in ("/dev/kazeni-task", "/dev/virtio-ports/org.kazeni.agent"):
        try:
            os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False
    return True


@contextmanager
def _runtime():
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not owner_desktop() or not Path(runtime).is_absolute():
        raise PermissionError("The agent desktop needs a private owner session.")
    fd = os.open(runtime, DIR_FLAGS)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


def _record_name():
    desktop = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or os.environ.get("WAYLAND_DISPLAY", "")
    digest = hashlib.sha256(os.fsencode(desktop)).hexdigest()[:24]
    return f"kazeni-agent-project-{digest}.json"


def activate(mission):
    """Publish an explicit Mission Control project change, once per selection."""
    try:
        record = dict(repo=str(mission.repo), identity=_identity(mission.repo), image=str(mission.image),
                      state_dir=str(mission.state_dir) if mission.state_dir is not None else None,
                      token=secrets.token_hex(16))
        with _runtime() as directory:
            try:
                current = read_json(directory, _record_name(), RECORD_LIMIT)
            except (OSError, ValueError):
                current = None
            if (isinstance(current, dict) and _valid_token(current.get("token"))
                    and current == dict(record, token=current["token"])):
                return
            write_json(directory, _record_name(), record)
    except STATE_ERRORS:
        # Mission Control is usable outside a graphical runtime.
        return


def _valid_token(token):
    return isinstance(token, str) and len(token) == 32 and all(c in "0123456789abcdef" for c in token)


def project():
    with _runtime() as directory:
        try:
            record = read_json(directory, _record_name(), RECORD_LIMIT)
        except FileNotFoundError:
            return None
    if not isinstance(record, dict):
        raise ValueError("Invalid desktop project")
    for key in ("repo", "image", "state_dir"):
        if key == "state_dir" and record.get(key) is None:
            continue
        path = record.get(key)
        if not isinstance(path, str) or not Path(path).is_absolute() or "\0" in path:
            raise ValueError("Invalid desktop project path")
    if not _valid_token(record.get("token")):
        raise ValueError("Invalid desktop project token")
    return record


def require_current(record):
    if project() != record:
        raise ValueError("The desktop project changed. Open the view again.")
    repo = Path(record["repo"])
    if repo.resolve(strict=True) != repo or _identity(repo) != record.get("identity"):
        raise ValueError("The saved project changed. Open it again in Mission Control.")


def open_project(record):
    require_current(record)
    repo = Path(record["repo"])
    mission = Mission(repo, record["image"], record["state_dir"])
    if mission.repo != repo:
        raise ValueError("The saved project changed. Open it again in Mission Control.")
    require_current(record)
    return mission


def failed(task):
    return task.get("outcome") == "failed" or (task.get("agent") or {}).get("state") == "failed"


def task_matches(task, view):
    if view == "failed":
        return failed(task)
    if view in ("running", "queued"):
        return task["state"] == view
    return bool((task.get("agent") or {}).get("conversation"))


def status():
    from .scheduler import summary
    from .studio_ops import _requests

    try:
        record = project()
        if record is None:
            return {"state": "no-project"}
        mission = open_project(record)
        tasks = mission.tasks()
        counts = {view: sum(task_matches(task, view) for task in tasks) for view in ("running", "queued", "failed")}
        counts["approvals"] = len(_requests(tasks))
        counts["slots"] = summary(mission._owner.tasks.parent)["available"]
        require_current(record)
        return dict(state="ready", token=record["token"], **counts)
    except STATE_ERRORS:
        return {"state": "unavailable"}


def _open_view(route, token, target):
    launcher = Path("/usr/local/bin/kazeni-mission")
    if os.access(launcher, os.X_OK):
        command = [str(launcher), "--desktop-agent"]
    else:
        command = [sys.executable, "-m", "kazeni.agent_desktop"]
    command.extend((route, token))
    if target:
        command.append(target)
    subprocess.Popen(command, start_new_session=True)


def _show(action, token, session):
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from .mission_ui import Window, application
    from .project_shelf import ProjectShelf
    from .project_shelf_panel import ProjectShelfDialog

    app = application()
    if action == "console":
        G.QGuiApplication.setDesktopFileName("kazeni-drop-down-agent-console")
    try:
        record = project()
        if record is None:
            raise LookupError("Open a Git project in Mission Control first.")
        if token is not None and token != record["token"]:
            raise ValueError("The desktop project changed. Open the view again.")
        mission = open_project(record)
    except STATE_ERRORS:
        if action == "agents" and token is None:
            picker = ProjectShelfDialog(ProjectShelf())
            if not picker.exec():
                return 0
            try:
                mission = Mission(picker.selected_project, IMAGE)
            except STATE_ERRORS:
                W.QMessageBox.warning(None, "Kazeni Agents", "Choose a readable Git working directory.")
                return 1
        else:
            W.QMessageBox.information(None, "Kazeni Agents",
                                      "Open the current project in Mission Control and try again.")
            return 1

    if action in ("agents", "slots", "session", "ci"):
        class DesktopWindow(Window):
            def maintain(self, tasks):
                # Opening a quick view does not run Mission Control's background maintenance.
                pass

        window = DesktopWindow(mission)
        window.show()
        if action == "session":
            if session not in window.tasks:
                window.failure("This session is no longer available.")
            else:
                window.select(session)
        elif action == "ci":
            C.QTimer.singleShot(0, window, lambda: window.show_ci(session))
        else:
            window.open_command("workers" if action == "slots" else "agents")
        return app.exec()

    from .command_window import CommandWindow
    dialog = CommandWindow(None, mission, desktop_view=action, desktop_record=record)
    guard = C.QTimer(dialog, interval=500)

    def check_project():
        try:
            require_current(record)
        except STATE_ERRORS:
            dialog.reject()

    guard.timeout.connect(check_project)
    guard.start()
    dialog.exec()
    guard.stop()
    if dialog.route and dialog.route[0] in ("session", "ci"):
        try:
            require_current(record)
        except STATE_ERRORS:
            return 0
        # The desktop belongs on the regular workspace and needs the regular app ID.
        route, target = dialog.route
        _open_view(route, record["token"], target)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "console", "session", "ci", *VIEWS))
    parser.add_argument("token", nargs="?")
    parser.add_argument("session", nargs="?")
    args = parser.parse_args()
    if not owner_desktop():
        return 1
    if args.action == "status":
        print(json.dumps(status()))
        return 0
    if args.action not in ("console", "agents") and not args.token:
        parser.error("this view requires a current desktop project token")
    if args.action == "session" and not args.session:
        parser.error("a session ID is required")
    return _show(args.action, args.token, args.session)


if __name__ == "__main__":
    sys.exit(main())
