"""Worker management model for Mission Control.

Qt-free so it can be tested without a display. The overview reads local peer,
scheduler and task state. Explicit remote operations go through the pinned,
mutually authenticated peer transport.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import re
import unicodedata

from . import gpu, peers, scheduler
from .controller import TASK_ID

QUEUED = frozenset({"queued"})
ACTIVE = frozenset({"provisioning", "running", "exporting", "cleaning"})
REMOTE_CANCELLABLE = (ACTIVE - {"cleaning"}) | QUEUED | {"suspended", "suspending", "resuming"}
REMOTE_MODES = {"coding": "Manual coding", "report": "Git report"}
REFRESH_PARALLELISM = 4
COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
SCHEDULING_PROFILES = {
    "automatic": ("Automatic", "Adapt to host memory while reserving 6 GiB for the desktop."),
    "desktop-first": ("Desktop first", "Run one VM at a time and keep the desktop memory reserve."),
    "dedicated": ("Dedicated worker", "Open more VM slots using a 1 GiB controller reserve."),
}
SCOPE_HELP = {
    "status": "read session list and state",
    "view": "watch desktop frames",
    "manage": "launch and cancel sessions",
    "approve": "approve or deny package requests",
    "control": "send keyboard and mouse input",
}


def registrations(mission):
    """Return peer registrations without certificate bodies, sorted by name."""
    entries = peers._registry(peers._directory(mission))
    rows = []
    for name, entry in sorted(entries.items()):
        outbound = entry.get("address") is not None
        grant = entry.get("ci")
        rows.append({
            "name": name,
            "kind": "worker" if outbound else "client",
            "address": f"{entry['address']}:{entry['port']}" if outbound else "inbound only",
            "endpoint": (entry["address"], entry["port"], bool(entry.get("loopback"))) if outbound else None,
            "fingerprint": entry["fingerprint"],
            "scopes": list(entry.get("scopes", ["status"])),
            "ci": dict(grant) if isinstance(grant, dict) else None,
            "agents": dict(entry["agents"]) if isinstance(entry.get("agents"), dict) else None,
            "shared_model": ({key: entry["model"][key] for key in ("model", "max_requests")}
                             if isinstance(entry.get("model"), dict) else None),
            "loopback": bool(entry.get("loopback")),
        })
    return rows


def permissions(row):
    """Plain-language list of what a registration may do."""
    if row["kind"] == "worker":
        lines = ["This controller may call the worker. The worker's own registration of this "
                 "controller decides what it accepts."]
    else:
        lines = [f"{scope}: {SCOPE_HELP[scope]}" for scope in row["scopes"] if scope in SCOPE_HELP]
    grant = row.get("ci")
    if grant:
        lines.append("ci: dispatch {} from {} (up to {} concurrent)".format(
            ", ".join(grant.get("workflows", [])) or "no workflows", grant.get("workflow_ref", "?"),
            grant.get("max_runs", 1)))
    agents = row.get("agents")
    if agents:
        lines.append("agents: start up to {} {} agent(s) using {} with {} turns, from {} reviewed commit(s). "
                     "This worker uses its own credentials.".format(
                         agents.get("max_agents", 1), agents.get("provider", "?"), agents.get("model", "?"),
                         agents.get("max_turns", "?"), len(agents.get("commits", []))))
        if agents.get("handoff"):
            lines.append("This controller may send reviewed patches to new agents.")
        if agents.get("chat"):
            lines.append("Chat is enabled for agents this controller dispatches.")
    if model := row.get("shared_model"):
        lines.append(f"Shared inference with {model['model']} allows up to "
                     f"{model['max_requests']} concurrent requests.")
    return lines


def queue(tasks):
    """Split task records into queued and active, oldest first, with reasons."""
    waiting, active = [], []
    for task in sorted(tasks, key=lambda item: item.get("created_at", 0)):
        state = task.get("state")
        item = {"id": task.get("id"), "title": task.get("title") or task.get("mode") or "session",
                "state": state, "reason": task.get("waiting") or task.get("message") or task.get("reason") or ""}
        if state in QUEUED:
            waiting.append(item)
        elif state in ACTIVE:
            active.append(item)
    return waiting, active


def capacity(resources):
    """Describe local capacity from ``scheduler.summary`` in owner terms."""
    limit, active = resources.get("limit", 0), resources.get("active", 0)
    lines = [f"VM slots: {active} of {limit} in use"]
    reasons = []
    if resources.get("budget_vms", limit) < resources.get("env_limit", limit):
        if resources.get("budget_source") == "profile":
            reasons.append("Desktop first allows one VM")
        else:
            source = "cgroup limit" if resources.get("budget_source") == "cgroup" else "host memory"
            reasons.append(f"{source} budget allows {resources['budget_vms']}")
    if resources.get("env_limit") is not None and resources["env_limit"] < scheduler.MAX_VMS:
        reasons.append(f"KAZENI_MAX_VMS={resources['env_limit']}")
    if reasons:
        lines[0] += " (" + " · ".join(reasons) + ")"
    if "available" in resources:
        available = resources["available"]
        guest = "VM" if available == 1 else "VMs"
        text = f"Can start {available} additional Linux {guest} now"
        if not available and resources.get("reason"):
            text = resources["reason"]
        lines.append(text)
    total = resources.get("total_mib")
    lines.append("Memory: {:.1f} GiB available{}, {:.1f} GiB reserved by VMs".format(
        resources.get("available_mib", 0) / 1024,
        f" of {total / 1024:.1f} GiB" if total else "",
        resources.get("reserved_mib", 0) / 1024))
    if "guest_resident_mib" in resources:
        lines.append("Guests: {:.1f} GiB resident, {:.1f} GiB still committed · {:g} GiB desktop headroom".format(
            resources["guest_resident_mib"] / 1024, resources["pending_mib"] / 1024,
            resources["headroom_mib"] / 1024))
    lines.append("CPU threads: {} of {} reserved".format(resources.get("reserved_cpus", 0),
                                                         resources.get("cpus", 0)))
    return lines


def forecast(mission, *, device_model=False, windows=False):
    """Estimate simultaneous starts and the reason another VM would wait."""
    data = scheduler.summary(mission._owner.tasks.parent, device_model=device_model, windows=windows)
    return {key: data[key] for key in ("available", "reason", "profile")}


def set_profile(mission, profile):
    scheduler.set_profile(mission._owner.tasks.parent, profile)


def overview(mission):
    """Everything the dashboard shows, from local state only."""
    try:
        resources = mission.resources()
    except (OSError, ValueError) as exc:
        resources = {"error": str(exc)}
    try:
        tasks = mission.tasks()
    except (OSError, ValueError, LookupError):
        tasks = []
    waiting, active = queue(tasks)
    return {"workers": registrations(mission), "resources": resources,
            "queued": waiting, "active": active}


def register(mission, name, certificate, fingerprint, *, address=None, port=peers.PORT,
             scopes=("status",)):
    """Register a pinned worker (with address) or client (without). Validated by peers."""
    if "control" in scopes and "view" not in scopes:
        raise ValueError("Control requires view so the owner can see what is controlled")
    peers.register(mission, name, certificate, fingerprint, address=address, port=port,
                   scopes=scopes)


def revoke_impact(mission, name):
    """Describe what revoking a registration removes, before the owner confirms."""
    row = next((row for row in registrations(mission) if row["name"] == name), None)
    if row is None:
        raise LookupError("Unknown peer")
    lines = [f"Remove the pinned certificate {row['fingerprint'][:16]}… for {name}."]
    if row["kind"] == "worker":
        lines.append("New calls to this worker stop immediately. Sessions already running on "
                     "the worker are not cancelled by revocation.")
    else:
        lines.append("Its next connection is refused. A request already in progress may finish.")
    if row["ci"]:
        lines.append("Its CI dispatch grant is removed with the registration.")
    if row.get("shared_model"):
        lines.append("This also removes its shared model grant.")
    if row.get("agents"):
        lines.append("Its agent dispatch grant is removed with the registration. Agents it already "
                     "started keep running until they finish or are cancelled here.")
    return lines


def revoke(mission, name, confirm):
    """Revoke only when the owner retyped the exact name."""
    if confirm != name:
        raise ValueError("Type the peer name exactly to confirm revocation")
    peers.revoke(mission, name)


def probe(mission, name, call=None):
    """Owner-initiated status call to one outbound worker over pinned mutual TLS."""
    row = next((row for row in registrations(mission) if row["name"] == name), None)
    if row is None:
        raise LookupError("Select an outbound worker")
    return _call(mission, row, {"op": "status"}, call=call)


class WorkerRefused(ValueError):
    """The worker replied with an explicit refusal."""


def target_key(row):
    return row["name"], row.get("endpoint"), row["fingerprint"]


def _call(mission, row, request, *, call=None):
    if row["kind"] != "worker" or not row.get("endpoint"):
        raise LookupError("Select an outbound worker")
    call = call or peers.call
    reply = call(mission, row["name"], request, expected_fingerprint=row["fingerprint"],
                 expected_address=row["endpoint"])
    if not isinstance(reply, dict):
        raise ValueError("Unexpected worker reply")
    if reply.get("ok") is False:
        raise WorkerRefused(display_text(reply.get("error")) or "Worker refused the request")
    return reply


def display_text(value, limit=180):
    """Keep untrusted status fields legible on a single line."""
    if not isinstance(value, str):
        return ""
    value = "".join(" " if unicodedata.category(char).startswith("C") else char for char in value[:limit])
    return " ".join(value.split())


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def remote_status(mission, row):
    return parse_status(_call(mission, row, {"op": "status"}))


def parse_status(reply):
    if not isinstance(reply, dict) or reply.get("ok") is False:
        raise ValueError("Worker did not return status")
    resources, tasks = reply.get("resources"), reply.get("tasks")
    if not isinstance(resources, dict) or not isinstance(tasks, list):
        raise ValueError("Worker returned an incomplete status")
    figures = {key: value for key, value in resources.items() if type(value) is int and 0 <= value < 2**53}
    if any(key not in figures for key in ("active", "limit", "available_mib", "reserved_mib",
                                         "cpus", "reserved_cpus")):
        raise ValueError("Worker returned invalid capacity figures")
    if (hardware := gpu.parse(resources.get("gpu"))) is not None:
        figures["gpu"] = hardware
    if (free := gpu.parse(resources.get("gpu_free"))) is not None:
        figures["gpu_free"] = free
    figures["budget_source"] = display_text(resources.get("budget_source"))
    figures["reason"] = display_text(resources.get("reason"))
    sessions = []
    for task in tasks[:40]:
        if not isinstance(task, dict) or not _matches(TASK_ID, task.get("id")):
            raise ValueError("Worker returned an invalid session")
        sessions.append(dict(
            id=task["id"], state=display_text(task.get("state")), mode=display_text(task.get("mode")),
            commit=task["commit"] if _matches(COMMIT, task.get("commit")) else "",
            waiting=display_text(task.get("waiting")), standalone=task.get("standalone", True) is True,
        ))
    commit = reply.get("commit")
    scopes = reply.get("scopes")
    if scopes is not None:
        if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
            raise ValueError("Worker returned invalid permissions")
        scopes = frozenset(scopes).intersection(peers.SCOPES)
    return dict(repo=display_text(reply.get("repo")) or "Project on worker",
                commit=commit if _matches(COMMIT, commit) else "", resources=figures,
                tasks=sessions, scopes=scopes)


def refresh_workers(mission, rows):
    """Yield each explicitly requested worker's status as soon as its request finishes."""
    with ThreadPoolExecutor(max_workers=REFRESH_PARALLELISM) as pool:
        requests = {pool.submit(remote_status, mission, row): row for row in rows}
        for request in as_completed(requests):
            row = requests[request]
            try:
                status = request.result()
            except (OSError, ValueError, LookupError) as exc:
                yield row, {"error": display_text(str(exc)) or "Worker status unavailable"}
            else:
                yield row, status


def allows(status, scope):
    # Older listeners omit effective scopes but still enforce every operation.
    scopes = status.get("scopes")
    return scopes is None or scope in scopes


def launch_remote(mission, row, mode, commit):
    if mode not in REMOTE_MODES or not _matches(COMMIT, commit):
        raise ValueError("Choose a supported VM mode and a full commit")
    reply = _call(mission, row, {"op": "launch", "mode": mode, "commit": commit})
    if not _matches(TASK_ID, reply.get("id")):
        raise ValueError("Worker did not confirm the launched session")
    return reply["id"]


def cancel_remote(mission, row, task_id):
    if not _matches(TASK_ID, task_id):
        raise ValueError("Choose a valid session")
    reply = _call(mission, row, {"op": "cancel", "task": task_id})
    if reply.get("ok") is not True:
        raise ValueError("Worker did not confirm cancellation")
