"""Restricted conversation view for coding agents launched by a pinned peer."""
import re
import time
import unicodedata

from . import conversation

TURN_ID = re.compile(r"[0-9a-f]{32}")
EVENTS = {"message", "question", "owner", "finish"}
STATES = {"starting", "waiting", "thinking", "question", "working", "approval", "paused",
          "retrying", "suspended", "finished", "failed", "stopped", "closed"}
TERMINAL = {"finished", "failed", "stopped", "closed"}
HISTORY_LIMIT = 80
TEXT_LIMIT = 8192


def _permitted_char(char):
    return char in "\n\r\t" or not unicodedata.category(char).startswith("C")


def _text(value):
    if not isinstance(value, str):
        return ""
    visible = "".join(char for char in value[:TEXT_LIMIT] if _permitted_char(char))
    return visible.encode()[:TEXT_LIMIT].decode("utf-8", errors="ignore")


def _turn(value):
    return value if isinstance(value, str) and TURN_ID.fullmatch(value) else None


def validate(turn, text):
    if _turn(turn) is None:
        raise ValueError("Choose the current chat turn")
    if not isinstance(text, str) or len(text) > conversation.LIMIT:
        raise ValueError("Enter a message of up to 4 KiB")
    if not all(_permitted_char(char) for char in text):
        raise ValueError("Enter plain text without control characters")
    return conversation.validate(text)


def view(data):
    """Keep the conversation protocol on an allowlist, including received replies."""
    state, step, limit, events = (data.get(key) for key in ("state", "step", "limit", "events"))
    if (not isinstance(state, str) or state not in STATES or type(step) is not int
            or type(limit) is not int or not 0 <= step <= limit <= 40 or not isinstance(events, list)):
        raise ValueError("Worker returned an invalid conversation")
    visible = []
    for event in events[-HISTORY_LIMIT:]:
        if isinstance(event, dict) and isinstance(event.get("kind"), str) and event["kind"] in EVENTS:
            visible.append(dict(kind=event["kind"], text=_text(event.get("text"))))
    return dict(state=state, step=step, limit=limit, events=visible,
                turn=_turn(data.get("turn")) if state in ("thinking", "question") else None,
                question=_text(data.get("question")) if state == "question" else "",
                queued=data.get("queued") is True)


def state(mission, task_id, *, starting=False):
    from . import agent

    if task_id is None:
        return view(dict(state="starting" if starting else "closed", step=0, limit=0, events=[]))
    owner = mission._owner
    task = owner.path(task_id)
    with conversation.locked(task):
        run = agent.snapshot(task)
        if not run or not run.get("conversation"):
            raise ValueError("Conversation unavailable")
        status = owner.status(task_id)
        phase = run["state"]
        if status["state"] == "closed" and status.get("outcome") != "success" and phase not in TERMINAL:
            phase = "closed"
        can_send = (phase in ("thinking", "question") and status["state"] == "running"
                    and status["expires_at"] > time.time() and run["step"] < run["limit"]
                    and not status.get("paused") and not status.get("pending_package")
                    and not any((task / path).exists()
                                for path in ("agent.stop", "cancel", "vm/suspend.request")))
        events = [event for event in run["events"] if event["kind"] in EVENTS]
        queued = can_send and (task / "conversation.reply").exists()
        return view(dict(state=phase, step=run["step"], limit=run["limit"], events=events,
                         turn=run.get("reply_id") if can_send and not queued else None,
                         question=run.get("question"), queued=queued))


def send(mission, task_id, turn, text):
    if task_id is None:
        raise ValueError("The conversation is not active")
    mission.message_agent(task_id, turn, validate(turn, text))
