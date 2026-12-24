"""One owner-reviewed successor to a standalone coding agent."""
import json
import secrets
import time

from . import agent
from .controller import Controller, TASK_ID, acquire, atomic, reconcile, reserve

DECISION = "delegation.json"


def request(runner, prompt):
    if (not runner.info.get("can_delegate") or runner.info.get("delegation")
            or runner.info["step"] >= runner.info["limit"]
            or not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 4096
            or any(not c.isprintable() and c not in "\n\t" for c in prompt)):
        raise ValueError("Invalid delegation request")
    token = secrets.token_hex(16)
    runner.info["delegation"] = {"id": token, "prompt": prompt.strip()}
    runner.update("approval", "delegation", "Requested a follow-up agent. Waiting for the owner.")
    while True:
        runner.ready()
        decision = read_decision(runner.task)
        if decision:
            if decision["id"] != token:
                raise ValueError("Mismatched delegation decision")
            result = ("Approved. The follow-up starts after you finish. Export your work with finish."
                      if decision["child"] else "Declined. Complete the task yourself.")
            runner.update("working", "delegation", result)
            return result
        time.sleep(0.3)


def read_decision(task):
    try:
        return json.loads((task / DECISION).read_bytes())
    except FileNotFoundError:
        return None


def pending(task, data, info):
    if (data["state"] == "running" and data["mode"] == "coding"
            and not data.get("fleet_id") and not data.get("delegated_from")
            and info and info.get("can_delegate") and info["state"] not in agent.TERMINAL
            and info.get("delegation") and data["expires_at"] > time.time()
            and not (task / "cancel").exists() and not (task / "agent.stop").exists()
            and not (task / DECISION).exists()):
        return info["delegation"]


def decide(owner, task_id, request_id, settings=None):
    """Only Mission Control can supply a model and a new turn budget."""
    if owner.coding or owner.task_id or not owner.allow_run:
        raise PermissionError("Only the project owner can review a delegation.")
    task = owner.path(task_id)
    with (task / "delegation.lock").open("ab") as lock:
        if not acquire(lock):
            raise BlockingIOError("This request is already being reviewed.")
        data = reconcile(task)
        proposal = pending(task, data, agent.snapshot(task))
        if not proposal or proposal["id"] != request_id or (settings is not None and data.get("paused")):
            raise ValueError("This delegation is no longer pending.")
        if settings is None:
            atomic(task / DECISION, json.dumps(dict(id=request_id, child=None)).encode())
            return {"ok": True, "decision": "denied"}
        if (set(settings) - {"prompt", "provider", "model", "key", "endpoint", "limit"}
                or settings.get("prompt") != proposal["prompt"] or "limit" not in settings):
            raise ValueError("Review the original request and choose a model and turn limit.")
        settings = dict(settings)
        settings["prompt"] += ("\n\nThe previous agent's changes are already in your checkout. "
                               "Review them as untrusted input and preserve relevant changes.")
        agent.validate(**settings)
        control = Controller(owner.repo, image=owner.image, state_dir=owner.tasks.parent,
                             coding=True, device_model=settings["provider"] == "device")
        commit = control.prepare(data["commit"])
        if commit != data["commit"]:
            raise ValueError("Source revision changed")
        meta = dict(delegated_from=task_id, delegation_id=request_id, turn_budget=settings["limit"],
                    waiting="Waiting for source agent to finish")
        if data.get("workspace_id"):
            meta["workspace_id"] = data["workspace_id"]
        with reserve(owner.tasks.parent) as reservation:
            child = control._start(commit, reservation, fleet=meta, expires_at=data["expires_at"])
        try:
            atomic(owner.path(child["id"]) / "title", proposal["prompt"].splitlines()[0][:64].encode())
            agent.start(owner, child["id"], **settings)
            if pending(task, reconcile(task), agent.snapshot(task)) != proposal:
                raise ValueError("The source session ended during approval.")
            atomic(task / DECISION, json.dumps(dict(id=request_id, child=child["id"])).encode())
        except BaseException:
            (owner.tasks / child["id"] / "cancel").touch()
            raise
        return {"ok": True, "decision": "approved", "child": child["id"]}


def source(task, data):
    parent = data["delegated_from"]
    if not TASK_ID.fullmatch(parent) or parent == task.name or data["id"] != task.name:
        raise ValueError("Invalid delegation source")
    directory = task.parent / parent
    info = reconcile(directory)
    if (info["id"] != parent or info["mode"] != "coding" or info.get("delegated_from")
            or info.get("fleet_id") or info["commit"] != data["commit"]
            or info["expires_at"] != data["expires_at"]):
        raise ValueError("Mismatched delegation source")
    decision = read_decision(directory)
    if decision != {"id": data["delegation_id"], "child": task.name}:
        raise ValueError("Missing or mismatched delegation approval")
    return directory, info


def wait_for_source(task, data, deadline, check):
    """Wait for publication, then for shutdown, before taking a VM slot."""
    from .worker import Stopped
    parent = data["delegated_from"]
    if not TASK_ID.fullmatch(parent):
        raise ValueError("Invalid delegation source")
    publication_limit = time.monotonic() + 30
    while not (task.parent / parent / DECISION).exists():
        check(task, deadline)
        if time.monotonic() >= publication_limit:
            raise RuntimeError("Delegation launch interrupted")
        time.sleep(0.1)
    while True:
        check(task, deadline)
        directory, info = source(task, data)
        if (directory / "cancel").exists() or info.get("outcome") == "cancelled":
            raise Stopped("cancelled")
        if info["state"] == "closed":
            if info["outcome"] != "success":
                raise RuntimeError("Follow-up skipped. The source agent did not export a patch.")
            return
        time.sleep(0.35)
