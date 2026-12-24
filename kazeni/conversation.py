"""One owner message per Studio turn, outside the guest and MCP protocols."""
from contextlib import contextmanager
import fcntl
import json
import secrets
import time

from .controller import atomic

LIMIT = 4096
INSTRUCTIONS = """
This is a conversation in Studio. If owner input is necessary, call ask_owner with one
specific question. Wait for the owner's answer before continuing. A plain text response
without a tool also waits for the owner. Use finish when the task is complete.
Only the owner can approve packages or apply patches, through separate controls."""


@contextmanager
def locked(task):
    with (task / "conversation.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def validate(text):
    if not isinstance(text, str) or not text.strip() or "\0" in text or len(text.encode()) > LIMIT:
        raise ValueError("Enter a message of up to 4 KiB.")
    return text.strip()


def send(owner, task_id, turn, text):
    if owner.coding or owner.task_id or not owner.allow_input or not owner.allow_run:
        raise PermissionError("Only the local owner can message a Studio agent.")
    text = validate(text)
    task = owner.path(task_id)
    with locked(task):
        status = owner.status(task_id)
        info = json.loads((task / "agent.json").read_bytes())
        if (status["state"] != "running" or status.get("paused") or status.get("pending_package")
                or status["expires_at"] <= time.time() or not info.get("conversation")
                or info["state"] not in ("thinking", "question") or info["step"] >= info["limit"]
                or not turn or info.get("reply_id") != turn
                or any((task / path).exists() for path in ("agent.stop", "cancel", "vm/suspend.request"))):
            raise ValueError("This turn ended or paused. Review the latest activity before sending.")
        slot = task / "conversation.reply"
        if slot.exists():
            raise ValueError("A message is already queued for this turn.")
        if status.get("automatic_recovery"):
            (task / "recovery.block").touch()
        atomic(slot, json.dumps([turn, text]).encode())


def begin(runner, question=None):
    runner.info["reply_id"] = secrets.token_hex(16)
    if question is not None:
        if runner.info.get("automatic_recovery"):
            (runner.task / "recovery.block").touch()
        runner.info["question"] = question
        runner.update("question", "question", question)
    else:
        runner.update("thinking")


def receive(runner, *, wait=False):
    """Claim the reply or close the turn before dispatching any model action."""
    slot = runner.task / "conversation.reply"
    if wait and not slot.exists():
        return False
    with locked(runner.task):
        message = None
        if slot.exists():
            turn, text = json.loads(slot.read_bytes())
            if turn == runner.info.get("reply_id"):
                message = validate(text)
            slot.unlink()
        if wait and not message:
            return False
        runner.info.pop("reply_id", None)
        question = runner.info.pop("question", None)
        if message:
            runner.messages += [dict(role="assistant", content=question or
                                     "The owner redirected this turn before any action ran."),
                                dict(role="user", content=message)]
            runner.messages = runner.messages[:2] + runner.messages[2:][-16:]
            runner.update("working", "owner", message)
        else:
            runner.update("working")
        return bool(message)
