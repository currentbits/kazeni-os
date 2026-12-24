"""Owner controls for the persistent, already approved objective queue."""
import json
import secrets

from . import objectives, studio_ops
from .controller import TASK_ID, acquire, atomic, read


def policy(root):
    try:
        data = json.loads((root / "backlog.json").read_bytes())
    except FileNotFoundError:
        return dict(paused=False, priority=[], stamp="")
    if (not isinstance(data, dict) or type(data.get("paused")) is not bool
            or not isinstance(data.get("stamp"), str) or not isinstance(data.get("priority"), list)
            or not all(isinstance(s, str) and TASK_ID.fullmatch(s) for s in data["priority"])):
        raise ValueError("Invalid project backlog. Check the owner state before dispatching.")
    return data


def order(items, settings):
    positions = {session: i for i, session in enumerate(settings["priority"])}
    return sorted(items, key=lambda row: (positions.get(row["session"], len(positions)),
                                          row["created_at"], row["session"]))


def _snapshot(root, settings):
    items = []
    active = []
    for path in root.glob("*/status.json"):
        if path.parent.is_symlink() or not TASK_ID.fullmatch(path.parent.name):
            continue
        row = read(path.parent)
        if row.get("session") != path.parent.name:
            raise ValueError("Unexpected objective")
        if row["state"] == "queued":
            items.append({key: row[key] for key in ("session", "title", "created_at")})
        elif row.get("queue") and row["state"] in objectives.ACTIVE:
            active.append(row["session"])
    items = order(items, settings)
    revision = studio_ops._digest([root.parent.name, settings, items, sorted(active)])
    return dict(paused=settings["paused"], revision=revision, items=items[:50],
                active=min(active, default=None), total=len(items))


def status(mission):
    root = mission._owner.tasks / "objectives"
    return _snapshot(root, policy(root))


def update(mission, revision, action, session=""):
    from . import objective_queue
    root = mission._owner.tasks / "objectives"
    root.mkdir(mode=0o700, exist_ok=True)
    with (root / "dispatch.lock").open("ab") as lock:
        if not acquire(lock):
            raise ValueError("Dispatch in progress. Refresh the backlog.")
        settings = policy(root)
        snapshot = _snapshot(root, settings)
        studio_ops._check(snapshot["revision"], revision)
        if action == "first":
            visible = [item["session"] for item in snapshot["items"]]
            if session not in visible:
                raise ValueError("Select a waiting objective in this backlog")
            settings["priority"] = [session, *(s for s in visible if s != session)]
        elif action in ("pause", "resume") and not session:
            settings["paused"] = action == "pause"
        else:
            raise ValueError("Expected pause, resume or a pending objective to move first")
        settings["stamp"] = secrets.token_hex(16)
        atomic(root / "backlog.json", json.dumps(settings).encode())
        result = _snapshot(root, settings)
    if not result["paused"] and result["total"]:
        objective_queue.kick(mission)
    return result
