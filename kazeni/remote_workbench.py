"""Grant-specific Remote Studio operations. Never dispatch a browser-supplied tool name."""
from pathlib import Path
import secrets
import shutil
import threading
import time

from . import remote, scheduler, storage, studio_ops

_AGENT = ("prompt", "title", "turns", "minutes")
_OBJECTIVE = ("title", "goal", "assignments", "strategy", "turns", "minutes", "workflow", "queue", "repair", "branch")
_OBJECTIVE_OPS = {
    "backlog": (), "update_backlog": ("revision", "action", "session"), "budget": (),
    "plan_resume_objective": ("session",), "resume_objective": ("session", "reviewed"),
    "plan_publish": ("session", "title", "body"), "publish": ("session", "title", "body", "reviewed"),
    "objectives": ("offset",), "objective": ("session",), "objective_review": ("session",),
    "plan_objective": _OBJECTIVE, "start_objective": (*_OBJECTIVE, "reviewed"), "cancel_objective": ("session",),
}
FIELDS = {
    **_OBJECTIVE_OPS,
    "resources": (),
    "git_status": ("offset",), "git_diff": ("path", "staged"),
    "git_update_index": ("path", "staged", "reviewed"),
    "git_review_commit": ("message",), "git_commit": ("message", "reviewed"),
    "plan_agent": _AGENT, "create_agent": (*_AGENT, "reviewed"),
    "files": ("query", "offset"), "read_file": ("path",), "save_file": ("path", "text", "stamp"),
    "terminal": ("task", "action", "handle", "data"),
    "patch": ("task",), "review_patch": ("task",), "apply_patch": ("task", "reviewed"),
}
SCOPES = {**dict.fromkeys(_OBJECTIVE_OPS, "objectives"),
          "backlog": "backlog", "update_backlog": "backlog", "budget": "budget",
          "plan_resume_objective": "recover", "resume_objective": "recover",
          "plan_publish": "publish", "publish": "publish",
          "resources": "resources",
          "git_status": "git", "git_diff": "git", "git_update_index": "index",
          "git_review_commit": "commit", "git_commit": "commit",
          "plan_agent": "agent", "create_agent": "agent", "files": "files",
          "read_file": "files", "save_file": "edit", "terminal": "terminal",
          "patch": "review", "review_patch": "apply", "apply_patch": "apply"}


def _stall(pressure, name):
    """The share of the last minute in which some work waited for this resource."""
    try:
        return round(float(pressure[name]["some"]["avg60"]), 1)
    except (KeyError, TypeError, ValueError):
        return None


def host(base):
    """Host totals only. Never include paths, project names, IDs or quotas."""
    summary = scheduler.summary(base)
    disk = shutil.disk_usage(base)
    pressure = summary.get("pressure")
    pressure = pressure if isinstance(pressure, dict) else {}
    reason = pressure.get("reason")
    if not isinstance(reason, str) or any(str(path) in reason for path in (base, Path.home())):
        reason = "Waiting for host resources" if reason else None
    return dict(memory=dict(available_mib=summary["available_mib"], total_mib=summary["total_mib"]),
                disk=dict(free_mib=disk.free // storage.MIB, total_mib=disk.total // storage.MIB),
                pressure=dict(reported=bool(pressure), reason=reason, memory=_stall(pressure, "memory"),
                              io=_stall(pressure, "io")),
                vms=dict(active=summary["active"], limit=summary["limit"], queued=summary["queued"]))


class Workbench:
    def __init__(self):
        self.usage = (0, None)
        from .remote_terminal import TerminalService
        self.terminals = TerminalService()
        self.lock = threading.Lock()
        self.reviews = {}

    def revoke(self, device):
        with self.lock:
            self.reviews = {k: v for k, v in self.reviews.items() if k[0] != device}
        self.terminals.revoke(device)

    def remember(self, key, stamp):
        # A reviewed token belongs to one invitation, project and operation.
        # A fresh review replaces the old one. A transport retry cannot launch twice.
        now = time.monotonic()
        token = secrets.token_hex(32)
        with self.lock:
            self.reviews = {k: v for k, v in self.reviews.items() if v[0] > now}
            self.reviews[key] = (now + 300, token, stamp)
        return token

    def consume(self, key, token):
        with self.lock:
            item = self.reviews.get(key)
            if not item or item[0] <= time.monotonic() or item[1] != token:
                raise ValueError("Review again before continuing")
            del self.reviews[key]
            return item[2]

    def resources(self, base):
        # Walking the state directory costs more than the other readings. Share it between refreshes.
        with self.lock:
            until, usage = self.usage
            if until <= time.monotonic():
                usage = storage.totals(base)
                self.usage = (time.monotonic() + 60, usage)
        return dict(host(base), storage=usage)

    def call(self, gateway, mission, device, op, body, authorize):
        if op == "resources":
            return self.resources(mission._owner.tasks.parent)
        task = body.get("task")
        key = (device, body["project"], task)
        args = {k: body[k] for k in FIELDS[op]}
        if op in ("plan_agent", "create_agent", "plan_objective", "start_objective"):
            with gateway.connect() as db:
                model = db.execute("SELECT model, endpoint, provider FROM browser_models WHERE device=?",
                                   (device,)).fetchone()
            if not model:
                raise PermissionError("No model assigned")
            args.update(model=model["model"], provider=model["provider"])
            if model["endpoint"]:
                args["endpoint"] = model["endpoint"]
        if op in _OBJECTIVE_OPS:
            operation = "connect_" + op
            key = (device, body["project"], SCOPES[op])
            if op in ("start_objective", "publish", "resume_objective"):
                args["reviewed"] = self.consume(key, args["reviewed"])
            elif op not in ("cancel_objective", "update_backlog"):
                result = studio_ops.call(mission, operation, args, allow_admin=True, allow_private=True)
                if op in ("plan_objective", "plan_publish", "plan_resume_objective"):
                    result["token"] = self.remember(key, result["token"])
                return result
            task = args.get("session")
        elif op.startswith("git_"):
            operation = "connect_" + op
            key = (device, body["project"], "git_index" if op in ("git_diff", "git_update_index") else "git_commit")
            if op in ("git_status", "git_diff", "git_review_commit"):
                result = studio_ops.call(mission, operation, args, allow_admin=True, allow_private=True)
                if op != "git_status":
                    result["token"] = self.remember(key, result["token"])
                return result
            args["reviewed"] = self.consume(key, args["reviewed"])
        elif op in ("plan_agent", "create_agent"):
            if not isinstance(args["prompt"], str) or len(args["prompt"].encode()) > 8192:
                raise ValueError("Supply a prompt up to 8 KiB")
            if op == "plan_agent":
                plan = studio_ops.call(mission, "connect_plan_agent", args, allow_admin=True, allow_private=True)
                return dict(plan, token=self.remember(key, plan["token"]))
            args["reviewed"] = self.consume(key, args["reviewed"])
            operation = "connect_launch_agent"
        elif op in ("patch", "review_patch", "apply_patch"):
            args["session"] = args.pop("task")
            if op == "patch":
                return studio_ops.patch(mission, task)
            if op == "review_patch":
                review = studio_ops.review_patch(mission, task)
                return dict(review, token=self.remember(key, review["token"]))
            args["reviewed"] = self.consume(key, args["reviewed"])
            operation = "apply_patch"
        elif op == "terminal":
            operation = "terminal"
        elif op in ("files", "read_file", "save_file"):
            operation = "connect_" + op
            if op != "save_file":
                return studio_ops.call(mission, operation, args, allow_admin=True, allow_private=True)
        else:
            raise PermissionError("Unknown operation")

        authorize()
        event = (mission, "browser/" + device, body["op"], task)
        log = op != "terminal" or args["action"] != "poll"
        if log:
            remote.audit(*event, "requested")
        try:
            if operation == "terminal":
                result = self.terminals.call(mission, device, **args)
            else:
                result = studio_ops.call(mission, operation, args, allow_write=True, allow_private=True,
                                         allow_admin=operation.startswith("connect_"))
        except Exception:
            if log:
                remote.audit(*event, "failed")
            raise
        if log:
            remote.audit(*event, "accepted")
        return result
