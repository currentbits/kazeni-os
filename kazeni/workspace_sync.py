"""Owner-reviewed workspace exchange over the existing project peer listener."""
import hashlib
import json
from pathlib import Path
import secrets
import sys

from . import agent_dispatch, peers, workspaces
from .controller import atomic

OP = "workspace_read"
LIMIT = 16
RESULT_LIMIT = 32 * 1024


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _project(mission):
    return _digest(agent_dispatch.project_identity(mission.repo))


def _identity(entry):
    return dict(fingerprint=entry["fingerprint"], generation=entry.get("generation"),
                address=entry["address"], port=entry["port"])


def registrations(mission):
    return {name: dict(_identity(e), published=e.get("workspaces", {}))
            for name, e in sorted(peers._registry(peers._directory(mission)).items())}


def _offer(entry, controller, project, record):
    previous = entry.get("workspaces", {}).get(record["id"])
    review = dict(controller=controller, peer=_identity(entry), project=project, workspace=record, previous=previous)
    return dict(review, token=_digest(review))


def offer(mission, controller, workspace_id):
    entry = peers._inbound(peers._registry(peers._directory(mission)), controller)
    return _offer(entry, controller, _project(mission), workspaces.get(mission, workspace_id))


def publish(mission, controller, workspace_id, reviewed):
    """Pin one saved version. An edit or deletion immediately stops serving it."""
    project = _project(mission)
    directory = peers._directory(mission)
    with peers._lock(directory):
        entries = peers._registry(directory)
        entry = peers._inbound(entries, controller)
        record = workspaces.get(mission, workspace_id)
        if _offer(entry, controller, project, record)["token"] != reviewed:
            raise workspaces.Conflict("The workspace or controller changed. Review the saved version again.")
        grants = entry.setdefault("workspaces", {})
        if workspace_id not in grants and len(grants) >= LIMIT:
            raise ValueError(f"Unpublish a workspace first. Each controller can read up to {LIMIT}.")
        grants[workspace_id] = dict(project=project, revision=record["revision"], digest=_digest(record))
        atomic(directory / "registry.json", json.dumps(entries).encode())
        return grants[workspace_id]


def unpublish(mission, controller, workspace_id, *, expected=None):
    directory = peers._directory(mission)
    with peers._lock(directory):
        entries = peers._registry(directory)
        entry = peers._inbound(entries, controller)
        if expected is not None and dict(_identity(entry), published=entry.get("workspaces", {})) != expected:
            raise workspaces.Conflict("The registration changed. Reopen workspace sync.")
        if entry.get("workspaces", {}).pop(workspace_id, None) is None:
            raise LookupError("This workspace is no longer published to that controller.")
        atomic(directory / "registry.json", json.dumps(entries).encode())


def handle(mission, request, entry):
    grants = entry.get("workspaces")
    if not grants or entry["address"] is not None or set(request) != {"op", "project", "id"}:
        raise PermissionError
    project, key = request["project"], request["id"]
    if project != _project(mission):
        raise PermissionError
    if key is not None:
        workspaces._id(key)
    rows = []
    for workspace_id, grant in grants.items():
        if grant["project"] != project or key not in (None, workspace_id):
            continue
        try:
            record = workspaces.get(mission, workspace_id)
        except LookupError:
            continue
        if _digest(record) != grant["digest"]:
            continue
        if key is not None:
            return dict(ok=True, workspace=record)
        rows.append(dict(id=workspace_id, name=record["name"], revision=record["revision"]))
    if key is not None:
        raise PermissionError
    return dict(ok=True, items=rows)


def _read(mission, name, key, expected):
    entry = peers._worker(mission, name)
    if expected is not None and _identity(entry) != {k: expected[k] for k in _identity(entry)}:
        raise workspaces.Conflict("Worker registration changed. Reopen workspace sync.")
    project = _project(mission)
    reply = peers.call(mission, name, dict(op=OP, project=project, id=key), expected_entry=entry)
    if reply.get("ok") is not True:
        raise PermissionError("The worker has no matching published version for this controller and project.")
    return reply, _identity(entry), project


def _validate(record, *, notes):
    keys = {"id", "name", "revision"} | ({"memory"} if notes else set())
    if not isinstance(record, dict) or set(record) != keys:
        raise ValueError("Invalid workspace from worker.")
    workspaces._id(record["id"])
    workspaces._id(record["revision"])
    if workspaces._name(record["name"]) != record["name"]:
        raise ValueError("Invalid workspace name from worker.")
    if notes:
        workspaces._text(record["memory"], "Workspace notes", workspaces.MEMORY_LIMIT)
    return record


def available(mission, name, *, expected=None):
    reply, _, _ = _read(mission, name, None, expected)
    items = reply.get("items")
    if not isinstance(items, list) or len(items) > LIMIT:
        raise ValueError("Invalid workspace list from worker.")
    rows = [_validate(item, notes=False) for item in items]
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate workspace from worker.")
    return rows


def preview(mission, name, workspace_id, *, expected=None):
    workspaces._id(workspace_id)
    reply, peer, project = _read(mission, name, workspace_id, expected)
    remote = _validate(reply.get("workspace"), notes=True)
    if remote["id"] != workspace_id:
        raise ValueError("The worker returned a different workspace.")
    try:
        local = workspaces.get(mission, workspace_id)
    except LookupError:
        local = None
    review = dict(worker=name, peer=peer, project=project, remote=remote, local=local)
    return dict(review, token=_digest(review))


def pull(mission, name, workspace_id, reviewed):
    """Check both copies again, then atomically apply the exact reviewed fields."""
    review = preview(mission, name, workspace_id)
    if review["token"] != reviewed:
        raise workspaces.Conflict("The worker or one of the copies changed. Compare both copies again.")
    remote, local = review["remote"], review["local"]
    with workspaces._directory(mission, write=True, create=True) as directory:
        if local is not None:
            current = workspaces._current(directory, workspace_id, local["revision"])
            if all(current[k] == remote[k] for k in ("name", "memory")):
                return current
        workspaces._check_name(directory, remote["name"], exclude=workspace_id)
        # Never accept a remote revision as the local concurrency token.
        return workspaces._write(directory, dict(remote, revision=secrets.token_hex(16)), create=local is None)


def configure(commands):
    parser = commands.add_parser("workspace-sync", help="exchange reviewed workspace names and notes")
    parser.add_argument("--state-dir", type=Path)
    actions = parser.add_subparsers(dest="sync_action", required=True)
    actions.add_parser("local", help="list saved local names and IDs")
    for action in ("offer", "publish", "unpublish", "available", "preview", "pull"):
        cmd = actions.add_parser(action)
        cmd.add_argument("peer")
        if action != "available":
            cmd.add_argument("workspace")
        if action in ("publish", "pull"):
            cmd.add_argument("--reviewed", required=True, help="token from offer or preview")


def main(args):
    from .mission import Mission
    try:
        mission = Mission(args.repo, state_dir=args.state_dir)
        action = args.sync_action
        if action == "local":
            result = [dict(id=w["id"], name=w["name"]) for w in workspaces.list_workspaces(mission)]
        elif action == "available":
            result = available(mission, args.peer)
        else:
            func = {"offer": offer, "publish": publish, "unpublish": unpublish, "preview": preview, "pull": pull}[action]
            options = {"reviewed": args.reviewed} if action in ("publish", "pull") else {}
            result = func(mission, args.peer, args.workspace, **options)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError, LookupError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
