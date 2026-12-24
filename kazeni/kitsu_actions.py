"""Owner-confirmed Kitsu actions for the command centre.

Only typed slash commands from the owner create a proposal. A model reply never
does. Each proposal names one session in the open project and, for a package
decision, the exact package and request ID. Nothing runs until the owner
confirms that one proposal, and the target is checked again against fresh
project state immediately before the call.
"""

import re
from dataclasses import dataclass

from .agent import TERMINAL

VERBS = ("approve", "deny", "stop", "cancel")
HELP = [
    "/approve <session> <package> — install the exact package a session is waiting for",
    "/deny <session> <package> — refuse that package request",
    "/stop <session> — stop the session's managed agent; the VM stays open",
    "/cancel <session> — cancel the session and shut down its VM",
]
TASK_ID = re.compile(r"^[0-9a-f]{4,64}$")


@dataclass(frozen=True)
class Proposal:
    verb: str
    task_id: str
    package: str = None
    request_id: str = None
    name: str = ""

    def preview(self):
        who = f"{self.name} ({self.task_id[:12]})"
        if self.verb == "approve":
            return (f"Approve installing exactly “{self.package}” in {who}, request {self.request_id}. "
                    "The guest installs it from the approved offline packages.")
        if self.verb == "deny":
            return f"Deny “{self.package}” for {who}, request {self.request_id}. The agent is told it was refused."
        if self.verb == "stop":
            return f"Stop the managed agent in {who}. The VM and its checkout stay open until you finish or cancel."
        return f"Cancel {who}. Its VM shuts down and unexported work in it is lost."

    def done(self, result):
        if self.verb in ("approve", "deny"):
            decision = result.get("decision") if isinstance(result, dict) else None
            if isinstance(result, dict) and result.get("ok") is False:
                return f"The package request failed: {decision or 'no decision'} · {self.package}."
            return f"{'Approved' if self.verb == 'approve' else 'Denied'} {self.package} · {decision or 'recorded'}."
        return "Stop requested. The agent ends after its current step." if self.verb == "stop" \
            else "Cancel requested. The VM is shutting down."


def is_action(message):
    raw = str(message).strip()
    return raw.startswith("/") and raw[1:].split(" ", 1)[0].casefold() in VERBS


def task_name(task):
    name = str(task.get("title") or "Session")[:120]
    return " ".join("".join(c if c.isprintable() else " " for c in name).split())


def is_live(task):
    return task.get("state") in ("queued", "provisioning", "running", "suspending", "suspended", "resuming")


def has_agent(task):
    run = task.get("agent")
    return isinstance(run, dict) and run.get("state") not in TERMINAL


def _find(tasks, prefix):
    live = [t for t in tasks if isinstance(t, dict) and isinstance(t.get("id"), str) and is_live(t)]
    if prefix is None:
        return live
    return [t for t in live if t["id"].startswith(prefix)]


def plan(message, tasks):
    """Parse an owner slash command. Return (Proposal, None) or (None, explanation)."""
    parts = str(message).strip()[1:].split()
    verb = parts[0].casefold() if parts else ""
    args = parts[1:]
    if verb not in VERBS:
        return None, "Unknown action."
    prefix = args[0].casefold() if args and TASK_ID.match(args[0].casefold()) else None
    rest = args[1:] if prefix is not None else args
    if verb in ("approve", "deny"):
        if len(rest) != 1:
            return None, f"Name the exact package: /{verb} <session> <package>."
        package = rest[0]
        found = [task for task in _find(tasks, prefix)
                 if task["state"] == "running" and task.get("pending_package") == package]
        if not found:
            return None, f"No session in this project is waiting for “{package[:80]}”. Ask /pending."
        if len(found) > 1:
            return None, "More than one session is waiting for that package. Add the session ID."
        task = found[0]
        task_id, request_id = task["id"], task.get("request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            return None, "That request has no approval ID. Decide it in Approvals."
        return Proposal(verb, task_id, package, request_id, task_name(task)), None
    if rest:
        return None, f"Use /{verb} <session>."
    matches = _find(tasks, prefix)
    if prefix is None and len(matches) != 1:
        return None, f"Name the session: /{verb} <session ID>. Ask /sessions for IDs."
    if not matches:
        return None, "No live session in this project starts with that ID."
    if len(matches) > 1:
        return None, "More than one live session starts with that ID. Type a few more characters."
    task = matches[0]
    if verb == "cancel" and task.get("children"):
        return None, "Cancelling a lead stops the entire fleet. Review that decision in Fleet overview."
    if verb == "stop" and not has_agent(task):
        return None, "That session has no managed agent to stop."
    return Proposal(verb, task["id"], name=task_name(task)), None


def stale(proposal, tasks):
    """Why a proposal no longer matches fresh tasks, or None when it still does."""
    task = next((t for t in tasks if isinstance(t, dict) and t.get("id") == proposal.task_id), None)
    if task is None:
        return "That session is no longer in this project."
    if not is_live(task):
        return "That session has finished."
    if proposal.verb in ("approve", "deny"):
        if task["state"] != "running" or task.get("pending_package") != proposal.package:
            return "That package request has already been decided or replaced."
        if task.get("request_id") != proposal.request_id:
            return "The package request changed. Ask /pending again."
    if proposal.verb == "cancel" and task.get("children"):
        return "Cancel the entire fleet in Fleet overview."
    if proposal.verb == "stop" and not has_agent(task):
        return "That session no longer has a managed agent."
    return None


def execute(mission, proposal):
    """Run one confirmed proposal off the event thread. Raises ValueError when stale."""
    if proposal.verb not in VERBS:
        raise ValueError("Unknown action.")
    reason = stale(proposal, mission.tasks())
    if reason:
        raise ValueError(reason)
    try:
        if proposal.verb in ("approve", "deny"):
            return mission.decide(proposal.task_id, proposal.package, proposal.verb == "approve",
                                  request_id=proposal.request_id)
        if proposal.verb == "stop":
            return mission.stop_agent(proposal.task_id)
        return mission.cancel(proposal.task_id)
    except ValueError:
        raise
    except Exception as exc:
        detail = " ".join(str(exc).split())[:200] or type(exc).__name__
        raise ValueError(f"The action failed: {detail}.") from exc
