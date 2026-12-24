"""Authenticated browser Studio operations. Only owner-invited local projects are addressable."""
import sqlite3
import subprocess
import threading
import time

from . import agent, ci, coding, desktop_capture, remote, remote_projects, remote_workbench, studio_ops
from .controller import TASK_ID

# Deliberately separate from worker grants and the generic Studio registry.
FIELDS = {**remote_workbench.FIELDS, "dashboard": (), "projects": (), "status": (), "chat": ("task",), "reply": ("task", "turn", "text"),
          **{op: remote.FIELDS[op] for op in ("launch", "cancel", "frame", "take", "release", *coding.INPUT)}}
REQUIRES = {**remote_workbench.SCOPES, "dashboard": "studio", "projects": "studio", "status": "studio", "chat": "studio", "reply": "reply", **remote.SCOPE}


def status(mission, bound, actor):
    """Project summary without paths, prompts, draft metadata, lease values or peer access."""
    tasks = []
    items = [mission._owner.status(bound)] if bound else mission._owner.list_tasks(include_ci=False)
    for item in items:
        if item.get("mode") not in ("coding", "report"):
            continue
        key = item["id"]
        directory = mission._owner.path(key)
        info = agent.snapshot(directory) or {}
        try:
            with (directory / "title").open("rb") as stream:
                title = stream.read(1024).decode(errors="replace").strip()
        except FileNotFoundError:
            title = ""
        row = {k: item.get(k) for k in ("id", "state", "outcome", "mode", "created_at", "expires_at", "commit")}
        row.update(standalone=remote.standalone(item), control=remote.control_state(item, actor),
                   terminal=(item["mode"] == "coding" and item["state"] == "running"
                             and remote.standalone(item) and not info and not item.get("agent")),
                   title=title,
                   conversation=info.get("conversation") is True, agent_state=info.get("state"),
                   model=info.get("model"))
        tasks.append(row)
        if len(tasks) == 40:
            break
    runs = [] if bound else [dict(id=r["id"], name=r["workflow"]["name"], commit=r["commit"],
                                  state=r["state"]) for r in mission.ci_runs()[:10]]
    return dict(repo=mission.repo.name, commit=ci.revision(mission.repo, "HEAD"),
                resources=mission.resources(), tasks=tasks, runs=runs)


def dashboard(gateway, device, bound):
    with gateway.connect() as db:
        projects = remote_projects.projects(db, device)
        for project in projects:
            try:
                mission = remote_projects.resolve(db, device, project["id"], gateway.mission)
                summary = status(mission, bound, "browser/" + device)
            except (OSError, ValueError, LookupError, RuntimeError, subprocess.SubprocessError, sqlite3.Error):
                project["available"] = False
                continue
            project.update(available=True, commit=summary["commit"], tasks=summary["tasks"],
                           runs=summary["runs"], resources=summary["resources"])
    return dict(projects=projects)


class BrowserStudio:
    def __init__(self):
        self.workbench = remote_workbench.Workbench()
        self.frames = {}
        self.lock = threading.Lock()

    def revoke(self, device):
        with self.lock:
            self.frames = {k: v for k, v in self.frames.items() if k[0] != device}
        self.workbench.revoke(device)

    def frame(self, mission, key):
        frame = studio_ops.preview(mission, key[2])
        if frame["pending"]:
            return frame
        age = time.time() - frame["captured_at"]
        if not 0 <= age < desktop_capture.FRESHNESS:
            return dict(pending=True)
        now = time.monotonic()
        with self.lock:
            self.frames = {k: deadline for k, deadline in self.frames.items() if deadline > now}
            self.frames[key] = now + desktop_capture.FRESHNESS - age
        return dict(png=frame["data"], captured_at=frame["captured_at"])

    def call(self, gateway, row, scopes, body, authorize):
        device, bound = row["id"], row["task"]
        name = body.get("op")
        if (row["worker"] != "local" or not isinstance(name, str) or not name.startswith("studio_")
                or name[7:] not in FIELDS or REQUIRES[name[7:]] not in scopes):
            raise PermissionError("Not granted")
        op = name[7:]
        if op in ("plan_objective", "start_objective"):
            body = {"queue": False, "branch": False, "repair": False, **body}
            if body["branch"] and "branch" not in scopes:
                raise PermissionError("Branch creation not granted")
        if op == "dashboard" and len(body) == 1:
            return dashboard(gateway, device, bound)
        if op == "projects" and len(body) == 1:
            with gateway.connect() as db:
                return dict(projects=remote_projects.projects(db, device))
        if op in ("dashboard", "projects") or set(body) != {"op", "project", *FIELDS[op]}:
            raise ValueError("Unexpected arguments")
        task = body.get("task")
        if "task" in body and not (isinstance(task, str) and TASK_ID.fullmatch(task)):
            raise ValueError("Invalid task")
        if bound and op != "status" and task != bound:
            raise PermissionError("Outside grant")
        with gateway.connect() as db:
            mission = remote_projects.resolve(db, device, body["project"], gateway.mission)
        actor = "browser/" + device
        if op == "status":
            return status(mission, bound, actor)
        if op in remote_workbench.FIELDS:
            return self.workbench.call(gateway, mission, device, op, body, authorize)
        if op in ("chat", "reply"):
            if mission._owner.status(task).get("mode") != "coding":
                raise PermissionError("Outside grant")
            if op == "chat":
                return studio_ops.live_conversation(mission, task)
            authorize()
            remote.audit(mission, actor, name, task, "requested")
            try:
                result = studio_ops.reply(mission, task, body["turn"], body["text"])
            except Exception:
                remote.audit(mission, actor, name, task, "failed")
                raise
            remote.audit(mission, actor, name, task, "accepted")
            return result
        request = dict(op=op, **{k: body[k] for k in FIELDS[op]})
        remote.validate(request, scopes)
        deadline = None
        if op == "cancel":
            item = mission._owner.status(task)
            if not remote.standalone(item) or item["state"] != "running":
                raise PermissionError("Choose a running standalone task")
        elif op != "launch":
            remote.desktop_status(mission, task, actor, scopes)
            key = (device, body["project"], task, mission._owner.status(task).get("vm_pid"))
            if op == "frame":
                return self.frame(mission, key)
            if op == "take" or op in coding.INPUT:
                with self.lock:
                    deadline = self.frames.get(key, 0)
                if deadline <= time.monotonic():
                    raise ValueError("Watch a fresh frame before taking control")
        authorize()
        return remote.operate(mission, dict(request, _device=device, _task=bound), scopes, "browser",
                              live_until=deadline)
