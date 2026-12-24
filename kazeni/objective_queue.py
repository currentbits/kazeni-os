"""Dispatch approved objectives once, resuming only unstarted work after a restart."""
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from . import objective_backlog, objectives, remote_projects, storage, studio_ops, vault, windows_images
from .controller import ROOT, TASK_ID, acquire, read, record
from .mission import Mission


def pin(mission, reviewed):
    return dict(repo=str(mission.repo), image=str(mission.image), approved=reviewed,
                checkout=list(remote_projects._identity(mission.repo, mission)))


def _dispatch(directory, row, lock):
    if (directory / "cancel").exists():
        return objectives._finish(directory, row, "cancelled")
    if not 0 <= time.time() - row["created_at"] < 86400:
        return objectives._finish(directory, row, "failed", "Queue approval expired. Review the objective again.")
    info = row["internal"]
    mission = Mission(info["repo"], info["image"], directory.parents[2])
    if (objectives._directory(mission, row["session"]) != directory
            or info["checkout"] != list(remote_projects._identity(mission.repo, mission))
            or (mission._owner.tasks / row["session"]).exists()):
        raise ValueError("The queued project or task has changed")
    settings = {k: row[k] for k in ("title", "goal", "assignments", "strategy", "turns",
                                    "minutes", "provider", "model")}
    settings["endpoint"] = info["endpoint"]
    proposal, token, manifest = objectives._plan(mission, row["workflow"], settings, queue=True,
                                                 repair=row["repair"], branch=row["branch"],
                                                 remote=info.get("remote"))
    studio_ops._check(proposal["token"], info["approved"])
    studio_ops._check(studio_ops._digest(manifest), row["workflow_digest"])
    if (directory / "cancel").exists():
        return objectives._finish(directory, row, "cancelled")
    record(directory, row, state="starting")
    objectives._launch(mission, directory, lock, row, token, settings)


def tick(root):
    """Try the oldest queued request. Return whether there is more work to dispatch."""
    if not root.exists():
        return False
    with (root / "dispatch.lock").open("ab") as serial:
        if not acquire(serial):
            return True
        settings = objective_backlog.policy(root)
        pending = []
        busy = False
        for path in root.glob("*/status.json"):
            directory = path.parent
            if directory.is_symlink() or not TASK_ID.fullmatch(directory.name):
                continue
            row = read(directory)
            if row["state"] == "queued":
                if row["session"] != directory.name:
                    raise ValueError("Unexpected queued objective")
                if (directory / "cancel").exists() or not 0 <= time.time() - row["created_at"] < 86400:
                    with (directory / "owner").open("rb") as lock:
                        if acquire(lock) and (current := read(directory))["state"] == "queued":
                            if (directory / "cancel").exists():
                                objectives._finish(directory, current, "cancelled")
                            else:
                                objectives._finish(directory, current, "failed", "Queue approval expired. Review the objective again.")
                    continue
                pending.append(row)
            elif row.get("queue") and row["state"] in objectives.ACTIVE:
                with (directory / "owner").open("rb") as lock:
                    if not acquire(lock):
                        busy = True
                    elif (current := read(directory))["state"] in objectives.ACTIVE - {"queued"}:
                        objectives._interrupted(directory, current,
                                                "Interrupted after dispatch. Check the original team before retrying.")
        if settings["paused"]:
            return False
        if busy or not pending:
            return bool(pending)
        directory = root / objective_backlog.order(pending, settings)[0]["session"]
        with (directory / "owner").open("rb") as lock:
            if not acquire(lock) or (row := read(directory))["state"] != "queued":
                return True
            try:
                _dispatch(directory, row, lock)
            except (OSError, ValueError, LookupError, RuntimeError, subprocess.SubprocessError) as exc:
                if row["state"] in objectives.ACTIVE:
                    objectives._finish(directory, row, "failed", str(exc) if isinstance(exc, windows_images.Unavailable)
                                       else "Queue dispatch failed. Check project, revision and model settings.")
            return len(pending) > 1 or row["state"] == "queued"


def drain(root):
    while tick(root):
        time.sleep(3)


def kick(mission):
    keys = ("OVMF_CODE", "OVMF_VARS", "KAZENI_MAX_VMS", "KAZENI_WINDOWS_IMAGE")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env["PATH"] = os.defpath
    process = subprocess.Popen(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0,sys.argv[1]); from pathlib import Path; "
         "from kazeni.objective_queue import drain; drain(Path.cwd())", str(ROOT)],
        cwd=mission._owner.tasks / "objectives", env=env, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Thread(target=process.wait, daemon=True).start()


def serve(state_dir=None):
    base = vault.base_dir(state_dir)
    while True:
        if base.exists():
            vault._private(base, directory=True)
            storage.maintain(base)
            for root in base.glob("*/objectives"):
                if len(root.parent.name) != 64:
                    continue
                try:
                    vault._private(root.parent, directory=True)
                    if root.is_symlink():
                        continue
                    tick(root)
                except (OSError, ValueError, LookupError):
                    continue
        time.sleep(10)


if __name__ == "__main__":
    serve()
