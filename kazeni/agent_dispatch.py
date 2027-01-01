"""Opt-in dispatch of coding agents to registered Kazeni workers.

The controller asks a worker over the pinned mTLS peer channel to start one
coding agent on an exact, reviewed commit that already exists in the worker's
own checkout. The worker owner grants inbound agents separately from the
desktop scopes and from CI, and the grant fixes the provider, model, endpoint,
turn limit, lease and the reviewed commits that may run. The controller sends
only the task text, a short title, the commit and its project identity. It
never sends a provider, model or credential: the worker uses its own vault.

Automatic placement uses separate versioned operations. Its submission
compares the reviewed destination and grant with worker policy before launch.

Every submission carries a controller-chosen dispatch ID that the worker
claims atomically before launching anything. A definite refusal started
nothing, so the controller may try the next selected worker. A submission
whose outcome is uncertain is never retried elsewhere: the record stays
``unknown`` until ``status`` reconciles it, which tombstones the ID on the
worker when no claim exists so a delayed request can never start afterwards.

A worker owner can additionally opt in to owner-reviewed patch handoffs
(``remote_handoff``): the controller stages a bounded patch under the same
dispatch ID, then submits it with its digest. The worker applies it only inside
the fresh VM, at the granted base commit, so the export stays cumulative.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
import unicodedata

from . import gpu, peers, remote_chat
from .controller import TASK_ID, atomic, git_env

DISPATCH_ID = re.compile(r"[0-9a-f]{32}")
COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
FINGERPRINT = re.compile(r"[a-f0-9]{64}")
PROJECT = re.compile(r"[a-f0-9]{40}(,[a-f0-9]{40})*|[a-f0-9]{64}(,[a-f0-9]{64})*")
MAX_AGENTS = 4
MAX_COMMITS = 32
MAX_TURNS = 40
MIN_LEASE, MAX_LEASE = 300, 6 * 3600
PROMPT_BYTES = 16384
TITLE_CHARS = 120
PATCH_LIMIT = 512 * 1024
CLOUD = ("openai", "anthropic")
POOL_VERSION = 2
POOL_SUBMIT = "agent_pool_submit"
POOL_LOOKUPS = {op: "agent_pool_" + op for op in ("status", "cancel", "abandon", "patch")}
SAFE_POOL_OPERATIONS = (POOL_SUBMIT, *POOL_LOOKUPS.values())
POOL_OPERATIONS = ("agent_submit", "agent_status", "agent_abandon", "agent_cancel", "agent_patch",
                   *SAFE_POOL_OPERATIONS)
POOL_GRANT_TERMS = ("provider", "model", "model_destination", "max_agents", "max_turns", "lease", "grant_sha256")
POOL_TERMS = ("worker", "fingerprint", "endpoint", "pool_version", *POOL_GRANT_TERMS)
FIELDS = {
    "agent_capacity": ("project",),
    "agent_submit": ("dispatch", "project", "commit", "prompt", "title"),
    "agent_status": ("dispatch",),
    "agent_cancel": ("dispatch",),
    "agent_abandon": ("dispatch",),
    "agent_patch": ("dispatch",),
    "agent_chat_state": ("dispatch",),
    "agent_chat_send": ("dispatch", "turn", "text"),
    "agent_handoff_stage": ("dispatch", "project", "commit", "offset", "size", "sha256", "data"),
}
SUBMIT_OPTIONAL = {"reserve_gpu", "min_vram_mib", "chat", "patch_sha256", "patch_size"}
# Worker-side claim states. "launched" resolves through the local task.
OPEN_CLAIMS = {"starting", "launched"}
# Controller-visible states.
ACTIVE = {"starting", "queued", "running"}
DONE = {"finished", "failed", "cancelled", "not-started", "refused", "abandoned"}


class Ambiguous(OSError):
    """The worker may or may not have started the agent. Never retried automatically."""

    def __init__(self, record):
        super().__init__(f"The agent submission to {record['worker']} may or may not have started. "
                         f"Run `peers agent-status {record['id']}` to reconcile it before dispatching again.")
        self.record = record


class NoWorker(LookupError):
    def __init__(self, attempts):
        super().__init__("No selected worker accepted the agent: " +
                         "; ".join(f"{name}: {reason}" for name, reason in attempts))
        self.attempts = attempts


class _Refused(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _text(value, limit=200):
    if not isinstance(value, str):
        return ""
    value = "".join(" " if unicodedata.category(c).startswith("C") else c for c in value[:limit])
    return " ".join(value.split())


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], env=git_env(), timeout=10,
                                   stderr=subprocess.DEVNULL).decode().strip()


def project_identity(repo):
    """Root commits of the checkout: a stable identity shared by clones of one project."""
    try:
        roots = _git(repo, "rev-list", "--max-parents=0", "HEAD").split()
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Could not read the project history") from None
    if not roots:
        raise ValueError("The project has no commits")
    return ",".join(sorted(roots))


def _has_commit(repo, commit):
    try:
        return _git(repo, "rev-parse", "--verify", "--end-of-options", commit + "^{commit}") == commit
    except (OSError, subprocess.SubprocessError):
        return False


def _head(repo):
    try:
        value = _git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    except (OSError, subprocess.SubprocessError):
        return None
    return value if COMMIT.fullmatch(value) else None


def validate_grant(provider, model, commits, *, endpoint=None, max_agents=1, max_turns=16, lease=3600,
                   chat=False, handoff=False):
    from . import agent, providers

    commits = sorted(set(commits))
    if not 1 <= len(commits) <= MAX_COMMITS or not all(
            isinstance(c, str) and COMMIT.fullmatch(c) for c in commits):
        raise ValueError(f"Grant one to {MAX_COMMITS} reviewed full commit SHAs")
    if type(max_agents) is not int or not 1 <= max_agents <= MAX_AGENTS:
        raise ValueError(f"Concurrent agent limit must be 1–{MAX_AGENTS}")
    if type(max_turns) is not int or not 1 <= max_turns <= MAX_TURNS:
        raise ValueError(f"Model turn limit must be 1–{MAX_TURNS}")
    if type(lease) is not int or not MIN_LEASE <= lease <= MAX_LEASE:
        raise ValueError(f"Lease must be {MIN_LEASE}–{MAX_LEASE} seconds")
    if type(chat) is not bool:
        raise ValueError("Choose whether the dispatch controller can chat with agents")
    if type(handoff) is not bool:
        raise ValueError("Choose whether the dispatch controller can hand off reviewed patches")
    if not isinstance(provider, str) or not isinstance(model, str):
        raise ValueError("Choose a provider and model")
    endpoint = endpoint or providers.DEFAULT_ENDPOINT
    if provider == "local":
        providers.validate(provider, model, endpoint=endpoint)
    elif provider in CLOUD:
        # The worker's own vault supplies the key at launch; it is never stored in the grant.
        providers.validate(provider, model, key="vault", endpoint=endpoint)
        endpoint = providers.DEFAULT_ENDPOINT
    elif provider != "device":
        raise ValueError("Unknown model provider.")
    elif model != agent.device.MODEL:
        raise ValueError("Choose the installed on-device model")
    return dict(provider=provider, model=model, endpoint=endpoint, commits=commits,
                max_agents=max_agents, max_turns=max_turns, lease=lease, chat=chat, handoff=handoff)


# Worker side ---------------------------------------------------------------

def _claims(mission, *, create=True):
    directory = mission._owner.tasks / "agent-dispatch-in"
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _claim(mission, fingerprint, dispatch):
    return _claims(mission) / f"{fingerprint}-{dispatch}.json"


@contextmanager
def _serial(mission):
    with (_claims(mission) / "submit.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _read(path):
    return json.loads(path.read_bytes())


def _publish(path, data):
    """Create a complete claim only if none exists (FileExistsError otherwise)."""
    pending = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    pending.write_bytes(json.dumps(data).encode())
    try:
        os.link(pending, path)
    finally:
        pending.unlink()


def accepting(mission):
    return not (_claims(mission, create=False) / "paused").exists()


def set_accepting(mission, value):
    """Pause (drain) or resume new inbound agent dispatches. Running agents continue."""
    with _serial(mission):
        marker = _claims(mission) / "paused"
        if value:
            marker.unlink(missing_ok=True)
        else:
            marker.touch(mode=0o600)
    _audit(mission, "owner", "agent_accepting", None, "resumed" if value else "paused")


def _audit(mission, actor, op, target, result):
    event = dict(at=int(time.time()), actor=actor, op=op, target=target, result=result)
    with (mission._owner.tasks / "access.jsonl").open("ab") as stream:
        stream.write(json.dumps(event).encode() + b"\n")


def _task_state(mission, claim, *, task=None):
    """Resolve a claim to a controller-visible state and detail."""
    state = claim["state"]
    if state != "launched":
        return {"starting": "starting", "not-started": "not-started", "abandoned": "abandoned",
                "start-failed": "failed"}.get(state, "failed"), {}
    if task is None:
        try:
            task = mission._owner.status(claim["task"])
        except (OSError, ValueError, LookupError):
            return "failed", {"error": "The worker no longer has this session"}
    if task.get("state") == "closed":
        outcome = task.get("outcome")
        if outcome == "success":
            # A clean VM shutdown is not enough: the agent itself must have finished.
            run = agent_state(mission, claim["task"])
            if run == "finished":
                return "finished", {"outcome": "success"}
            # The coding VM can close before the agent writes its final reply.
            # A terminal dispatch is cached, so wait for that write first.
            from .agent import TERMINAL
            if run and run not in TERMINAL:
                return "running", {}
            return "failed", {"outcome": _text(outcome, 40), "agent": _text(run, 40) or "missing"}
        return ("cancelled" if outcome == "cancelled" else "failed"), {"outcome": _text(outcome, 40)}
    return ("queued" if task.get("state") == "queued" else "running"), {}


def agent_state(mission, task_id):
    """The worker-local agent loop state for a session, or None when it never started."""
    from . import agent
    run = agent.snapshot(mission._owner.path(task_id))
    return run["state"] if run else None


def _task_dirs(mission):
    try:
        return {p.name for p in mission._owner.tasks.iterdir() if TASK_ID.fullmatch(p.name)}
    except OSError:
        return None


def _view(mission, path):
    claim = _read(path)
    state, detail = _task_state(mission, claim)
    view = dict(ok=True, dispatch=claim["dispatch"], state=state, commit=claim.get("commit"),
                task=claim.get("task"), model=claim.get("model"), provider=claim.get("provider"),
                created_at=claim.get("created_at"), chat=claim.get("chat") is True, **detail)
    if claim.get("patch_sha256"):
        view["handoff_patch_sha256"] = claim["patch_sha256"]
    if claim.get("error"):
        view["error"] = claim["error"]
    if state == "finished":
        try:
            data = mission.patch(claim["task"])
            view["patch"] = dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        except (OSError, ValueError) as exc:
            view["patch_error"] = _text(str(exc)) or "Patch unavailable"
    return view


def _active(mission, fingerprint):
    from . import pool_worker

    count = 0
    for path in _claims(mission, create=False).glob(f"{fingerprint}-*.json"):
        try:
            claim = _read(path)
        except (OSError, ValueError):
            continue
        if claim["state"] in OPEN_CLAIMS and _task_state(mission, claim)[0] in ACTIVE:
            count += 1
    return count + pool_worker.active(mission, fingerprint)


def host_available(mission, *, device_model=False):
    """Additional Linux VMs the worker could start now, and the reason when none."""
    from .workers import forecast
    try:
        data = forecast(mission, device_model=device_model)
    except (OSError, ValueError) as exc:
        return 0, _text(str(exc)) or "Worker resources unavailable"
    return int(data.get("available") or 0), _text(data.get("reason"))


def _capacity(mission, grant, fingerprint, project, *, pool=False):
    if project != grant.get("project") or project_identity(mission.repo) != grant.get("project"):
        raise _Refused("Different project")
    if not accepting(mission):
        return dict(ok=True, accepting=False, paused=True, available=0, reason="Worker owner paused agent dispatch")
    free = grant["max_agents"] - _active(mission, fingerprint)
    device_model = grant["provider"] == "device"
    if pool:
        from . import scheduler
        tasks = mission._owner.tasks
        try:
            estimate = scheduler.preview(tasks.parent, tasks.name, device_model=device_model)
            host, reason = estimate["available"], estimate["reason"]
        except (OSError, ValueError):
            host, reason = 0, "Worker scheduler state unavailable"
    else:
        host, reason = host_available(mission, device_model=device_model)
    available = max(0, min(free, host))
    if free <= 0:
        reason = "Grant concurrency limit reached"
    return dict(ok=True, gpu=gpu.local(), gpu_free=gpu.free(mission._owner.tasks.parent, read_only=pool),
                accepting=available > 0, available=available, reason=reason if not available else "",
                provider=grant["provider"], model=grant["model"], max_turns=grant["max_turns"],
                lease=grant["lease"], commits=grant["commits"], chat=grant.get("chat") is True,
                **_handoff_capacity(grant))


def _model_destination(provider, model, endpoint):
    from . import providers

    try:
        if provider == "local":
            providers.validate(provider, model, endpoint=endpoint)
            destination = providers._local_url(endpoint)
            # Only advertise standard API base paths. Custom paths can contain secrets.
            if destination.partition("://")[2].partition("/")[2] in ("", "v1"):
                return destination
        elif provider in CLOUD:
            providers.validate(provider, model, key="vault")
            return providers.OPENAI_URL if provider == "openai" else providers.ANTHROPIC_URL
        elif provider == "device":
            from .agent import device
            if model == device.MODEL:
                return "device"
    except ValueError:
        pass
    return None


def _pool_capability(mission, grant):
    from .pool_worker import grant_digest

    return dict(pool_version=POOL_VERSION, operations=list(POOL_OPERATIONS), max_agents=grant["max_agents"],
                head=_head(mission.repo), grant_sha256=grant_digest(grant),
                model_destination=_model_destination(grant["provider"], grant["model"], grant.get("endpoint")))


def _handoff_capacity(grant):
    if grant.get("handoff") is not True:
        return dict(handoff=False)
    from .remote_handoff import PATCH_LIMIT as limit
    return dict(handoff=True, patch_limit=limit)


def _launch(mission, grant, claim, prompt, title, patch=None):
    from . import vault
    key = ""
    if grant["provider"] in CLOUD:
        key = vault.lookup(grant["provider"], mission.state_dir)
        if not key:
            raise ValueError("The worker has no stored credential for its granted provider")
    if patch is not None:
        from .remote_handoff import launch
        return launch(mission, grant, claim, prompt, title, patch, key=key)
    return mission.launch_agent(title or f"Dispatched agent {claim['dispatch'][:8]}", grant["lease"],
                                expected_commit=claim["commit"], prompt=prompt, provider=grant["provider"],
                                model=grant["model"], key=key, endpoint=grant["endpoint"],
                                limit=grant["max_turns"], chat=claim["chat"],
                                **({"gpu_min_mib": claim["gpu_min_mib"]} if "gpu_min_mib" in claim else {}))


def _submit(mission, grant, fingerprint, request):
    from .pool_worker import claim_path

    prompt, title, commit = request["prompt"], request["title"], request["commit"]
    chat = request.get("chat", False)
    if type(chat) is not bool or (chat and grant.get("chat") is not True):
        raise _Refused("Live chat is not granted by the worker")
    handoff = "patch_sha256" in request or "patch_size" in request
    reserve_gpu = request.get("reserve_gpu", False)
    if type(reserve_gpu) is not bool or (reserve_gpu and ("min_vram_mib" not in request or handoff)):
        raise _Refused("Invalid GPU reservation")
    limit = PROMPT_BYTES
    if handoff:
        from . import remote_handoff
        if grant.get("handoff") is not True:
            raise _Refused("Patch handoff is not granted by the worker")
        if not ({"patch_sha256", "patch_size"} <= set(request)
                and isinstance(request["patch_sha256"], str) and FINGERPRINT.fullmatch(request["patch_sha256"])
                and type(request["patch_size"]) is int
                and 0 < request["patch_size"] <= remote_handoff.PATCH_LIMIT):
            raise _Refused("Invalid patch handoff")
        limit = remote_handoff.PROMPT_BYTES
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > limit:
        raise _Refused(f"Enter a task of up to {limit // 1024} KiB" if limit == PROMPT_BYTES
                       else f"Enter a task of up to {limit} bytes")
    if not isinstance(title, str) or len(title) > TITLE_CHARS or (title and not title.isprintable()):
        raise _Refused("Invalid title")
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise _Refused("Expected a full commit")
    path = _claim(mission, fingerprint, request["dispatch"])
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    patch = None
    with _serial(mission):
        if claim_path(mission, fingerprint, request["dispatch"]).exists():
            raise _Refused("Dispatch ID already used")
        if path.exists():
            claim = _read(path)
            if (claim.get("commit") != commit or claim.get("prompt_sha256") != digest
                    or claim.get("chat", False) != chat
                    or claim.get("gpu_min_mib") != (request.get("min_vram_mib") if reserve_gpu else None)
                    or claim.get("patch_sha256") != (request["patch_sha256"] if handoff else None)):
                raise _Refused("Dispatch ID already used")
            return dict(_view(mission, path), accepted=claim["state"] == "launched")
        capacity = _capacity(mission, grant, fingerprint, request["project"])
        if not capacity["accepting"]:
            raise _Refused(capacity["reason"] or "Worker has no free capacity")
        if "min_vram_mib" in request:
            minimum = request["min_vram_mib"]
            try:
                gpu.validate("require", minimum)
            except ValueError as exc:
                raise _Refused(str(exc)) from exc
            if reserve_gpu and not gpu.eligible(capacity["gpu_free"], "reserve", minimum):
                raise _Refused("No matching GPU is free to reserve")
            if not gpu.eligible(gpu.inventory(), "require", minimum):
                raise _Refused("Worker GPU requirement not met")
        if commit not in grant["commits"]:
            raise _Refused("Commit is not in the worker's reviewed list")
        if not _has_commit(mission.repo, commit):
            raise _Refused("Commit is not present on the worker")
        if handoff:
            # A handoff VM boots at the exact base commit, so the checkout HEAD may differ.
            patch = remote_handoff.staged(mission, fingerprint, request["dispatch"],
                                          request["patch_size"], request["patch_sha256"])
            if patch is None:
                raise _Refused("No complete staged patch matches this handoff")
        else:
            try:
                head = _git(mission.repo, "rev-parse", "HEAD")
            except (OSError, subprocess.SubprocessError):
                head = None
            if head != commit:
                raise _Refused("Worker checkout is not at the requested commit")
        claim = dict(dispatch=request["dispatch"], origin=fingerprint, commit=commit, prompt_sha256=digest,
                     title=title, provider=grant["provider"], model=grant["model"], state="starting",
                     task=None, created_at=time.time(), chat=chat, project=request["project"])
        if reserve_gpu:
            claim["gpu_min_mib"] = minimum
        if handoff:
            claim["patch_sha256"] = request["patch_sha256"]
        _publish(path, claim)
    if handoff:
        # The claim now owns the dispatch ID; the staged copy is no longer needed.
        remote_handoff.discard_staged(mission, fingerprint, request["dispatch"])
    before = _task_dirs(mission)
    try:
        task = _launch(mission, grant, claim, prompt, title, patch)
    except (ValueError, PermissionError, FileNotFoundError, LookupError) as exc:
        after = _task_dirs(mission)
        if before is not None and after is not None and after <= before:
            # No session directory appeared, so nothing started: a definite refusal.
            atomic(path, json.dumps(dict(claim, state="not-started", error=_text(str(exc)))).encode())
            raise _Refused(_text(str(exc)) or "Worker could not start the agent") from None
        atomic(path, json.dumps(dict(claim, state="start-failed",
                                     error="Launch failed after a session was created; review worker sessions"
                                     )).encode())
        return dict(ok=False, error="Worker launch failed after claiming the dispatch")
    except Exception:
        atomic(path, json.dumps(dict(claim, state="start-failed",
                                     error="Launch failed; the owner should review worker sessions")).encode())
        return dict(ok=False, error="Worker launch failed after claiming the dispatch")
    claim.update(state="launched", task=task["id"])
    atomic(path, json.dumps(claim).encode())
    if path.with_suffix(".cancel").exists():
        try:
            mission.cancel(task["id"])
        except (OSError, ValueError, LookupError):
            pass
    return dict(_view(mission, path), accepted=True)


def _known(mission, fingerprint, dispatch):
    """Only the controller certificate that created a claim can see or act on it."""
    path = _claim(mission, fingerprint, dispatch)
    if not path.exists():
        raise _Refused("Unknown dispatch")
    return path


def handle(mission, request, entry, fingerprint):
    """Serve one inbound agent request from an authenticated peer registration."""
    from . import pool_worker

    grant = entry.get("agents")
    if not isinstance(grant, dict) or not FINGERPRINT.fullmatch(fingerprint or ""):
        return dict(ok=False, refused=True, error="Permission denied")
    op = request.get("op")
    if isinstance(op, str) and op in SAFE_POOL_OPERATIONS:
        return pool_worker.handle(mission, request, fingerprint)
    if not isinstance(op, str) or op not in FIELDS:
        return dict(ok=False, refused=True, error="Invalid request")
    required = {"op", *FIELDS[op]}
    allowed = required | SUBMIT_OPTIONAL if op == "agent_submit" else required
    if op == "agent_capacity" and "pool_version" in request:
        if type(request["pool_version"]) is not int or request["pool_version"] != POOL_VERSION:
            return dict(ok=False, refused=True, error="Unsupported pool capability")
        allowed = required | {"pool_version"}
    if not required <= set(request) <= allowed:
        # Unknown fields, including any provider, model or credential, are refused.
        return dict(ok=False, refused=True, error="Invalid request")
    dispatch = request.get("dispatch")
    if "dispatch" in request and not (isinstance(dispatch, str) and DISPATCH_ID.fullmatch(dispatch)):
        return dict(ok=False, refused=True, error="Invalid request")
    if "project" in request and not (isinstance(request["project"], str) and PROJECT.fullmatch(request["project"])):
        return dict(ok=False, refused=True, error="Invalid request")
    actor = "peer:" + fingerprint
    try:
        if op == "agent_capacity":
            pool = "pool_version" in request
            reply = _capacity(mission, grant, fingerprint, request["project"], pool=pool)
            if pool and not reply.get("paused"):
                reply.update(_pool_capability(mission, grant))
            return reply
        if op == "agent_handoff_stage":
            from .remote_handoff import stage
            with _serial(mission):
                if (_claim(mission, fingerprint, dispatch).exists()
                        or pool_worker.claim_path(mission, fingerprint, dispatch).exists()):
                    raise _Refused("Dispatch ID already used")
                if request["project"] != grant.get("project") or project_identity(mission.repo) != grant.get("project"):
                    raise _Refused("Different project")
                return stage(mission, grant, fingerprint, request)
        if op == "agent_submit":
            try:
                reply = _submit(mission, grant, fingerprint, request)
            except _Refused:
                _audit(mission, actor, op, dispatch, "refused")
                raise
            _audit(mission, actor, op, dispatch, "accepted" if reply.get("accepted") else "failed")
            return reply
        path = _claim(mission, fingerprint, dispatch)
        if op == "agent_status":
            return _view(mission, path) if path.exists() else dict(ok=True, dispatch=dispatch, state="absent")
        if op == "agent_abandon":
            from .ci_dispatch import prune_abandoned
            with _serial(mission):
                if pool_worker.claim_path(mission, fingerprint, dispatch).exists():
                    raise _Refused("Dispatch ID already used")
                if not path.exists() and not prune_abandoned(_claims(mission), fingerprint):
                    raise _Refused("Too many abandoned dispatches. Try again later")
                try:
                    _publish(path, dict(dispatch=dispatch, origin=fingerprint, commit=None, state="abandoned",
                                        task=None, created_at=time.time()))
                except FileExistsError:
                    pass
                from .remote_handoff import discard_staged
                discard_staged(mission, fingerprint, dispatch)
            return _view(mission, path)
        path = _known(mission, fingerprint, dispatch)
        if op in ("agent_chat_state", "agent_chat_send"):
            claim = _read(path)
            if (grant.get("chat") is not True or claim.get("chat") is not True
                    or claim.get("project") != grant.get("project") or claim.get("origin") != fingerprint):
                raise _Refused("Live chat is not granted for this dispatch")
            try:
                if op == "agent_chat_state":
                    data = remote_chat.state(mission, claim.get("task"), starting=claim["state"] == "starting")
                else:
                    remote_chat.send(mission, claim.get("task"), request["turn"], request["text"])
                    _audit(mission, actor, op, dispatch, "queued")
                    data = {"queued": True}
            except ValueError as exc:
                raise _Refused(_text(str(exc))) from None
            return dict(ok=True, dispatch=dispatch, commit=claim["commit"], **data)
        if op == "agent_cancel":
            claim = _read(path)
            if claim["state"] == "starting":
                path.with_suffix(".cancel").touch()
            elif claim["state"] == "launched" and _task_state(mission, claim)[0] in ACTIVE:
                mission.cancel(claim["task"])
            _audit(mission, actor, op, dispatch, "requested")
            return _view(mission, path)
        # agent_patch
        claim = _read(path)
        if _task_state(mission, claim)[0] != "finished":
            raise _Refused("No finished patch for this dispatch")
        data = mission.patch(claim["task"])
        _audit(mission, actor, op, dispatch, "exported")
        return dict(ok=True, dispatch=dispatch, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                    data=base64.b64encode(data).decode())
    except _Refused as exc:
        return dict(ok=False, refused=True, error=exc.reason)


def inbound(mission):
    """Claims this worker holds, for the owner's view. Includes the originating fingerprint."""
    from . import pool_worker

    rows = pool_worker.inbound(mission)
    for path in sorted(_claims(mission).glob("*-*.json")):
        try:
            claim = _read(path)
            view = _view(mission, path)
        except (OSError, ValueError, KeyError):
            continue
        view["origin"] = claim.get("origin")
        view["title"] = claim.get("title", "")
        rows.append(view)
    return sorted(rows, key=lambda row: row.get("created_at") or 0, reverse=True)


# Controller side -----------------------------------------------------------

def pool_request(terms, *, request_id, project, commit, prompt, title, gpu_policy, min_vram_mib):
    """Build the versioned submission for a reviewed, pinned peer."""
    reviewed = {key: terms[key] for key in POOL_TERMS}
    reviewed["endpoint"] = list(reviewed["endpoint"])
    return dict(op=POOL_SUBMIT, pool_version=POOL_VERSION, dispatch=request_id, terms=reviewed, project=project,
                commit=commit, prompt=prompt, title=title, gpu_policy=gpu_policy, min_vram_mib=min_vram_mib)


def pool_lookup(op, request_id):
    """Build an operation scoped to this request and the caller's peer certificate."""
    return dict(op=POOL_LOOKUPS[op], pool_version=POOL_VERSION, dispatch=request_id)


def _records(mission):
    directory = mission._owner.tasks / "agent-dispatch-out"
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _record_path(mission, dispatch):
    if not isinstance(dispatch, str) or not DISPATCH_ID.fullmatch(dispatch):
        raise ValueError("Invalid dispatch ID")
    return _records(mission) / f"{dispatch}.json"


def _save(mission, record):
    atomic(_record_path(mission, record["id"]), json.dumps(record).encode())
    return record


def load(mission, dispatch):
    try:
        return _read(_record_path(mission, dispatch))
    except FileNotFoundError:
        raise LookupError("Unknown dispatch") from None


def records(mission):
    return sorted((_read(p) for p in _records(mission).glob("*.json")),
                  key=lambda r: r["created_at"], reverse=True)


def _reason(reply):
    return _text(reply.get("error") if isinstance(reply, dict) else None) or "Worker refused the request"


def _probe(mission, name, project, call, expected=None, *, pool_head=None):
    try:
        pin, endpoint = peers.destination(mission, name)
    except LookupError:
        return dict(worker=name, ok=False, available=0, reason="not a registered worker")
    if expected is not None and (pin, tuple(endpoint)) != (expected[0], tuple(expected[1])):
        return dict(worker=name, ok=False, available=0, reason="registration changed since review")
    try:
        request = {"op": "agent_capacity", "project": project}
        if pool_head is not None:
            request["pool_version"] = POOL_VERSION
        reply = call(mission, name, request, expected_fingerprint=pin, expected_address=endpoint)
    except (OSError, LookupError):
        return dict(worker=name, ok=False, available=0, reason="unreachable", fingerprint=pin)
    if not isinstance(reply, dict) or not reply.get("ok"):
        return dict(worker=name, ok=False, available=0, reason=_reason(reply), fingerprint=pin)
    available = reply.get("available")
    available = available if type(available) is int and 0 <= available <= MAX_AGENTS else 0
    commits = reply.get("commits")
    row = dict(worker=name, ok=True, fingerprint=pin, endpoint=list(endpoint),
               available=available if reply.get("accepting") else 0,
               reason=_text(reply.get("reason")), paused=reply.get("paused") is True,
               provider=_text(reply.get("provider"), 40), model=_text(reply.get("model"), 120),
               max_turns=reply.get("max_turns"), lease=reply.get("lease"), chat=reply.get("chat") is True,
               gpu=gpu.parse(reply.get("gpu")), gpu_free=gpu.parse(reply.get("gpu_free")),
               handoff=reply.get("handoff") is True,
               commits=[c for c in commits if isinstance(c, str) and COMMIT.fullmatch(c)][:MAX_COMMITS]
               if isinstance(commits, list) else [])
    if pool_head is not None:
        # Pool rows expose only validated bounds, even when a reply is incompatible.
        row.update(max_turns=None, lease=None)
        row.update(_pool_fields(reply, row, pool_head))
    return row


def _pool_fields(reply, row, local_head):
    if reply.get("ok") is not True or type(reply.get("paused", False)) is not bool:
        return dict(ok=False, reason="Malformed worker capacity")
    if row["paused"]:
        return dict(reason="Worker owner paused agent dispatch")
    version = reply.get("pool_version")
    if type(version) is not int or version != POOL_VERSION:
        return dict(reason="Unsupported pool capability")
    fields = dict(pool_version=version)
    operations = reply.get("operations")
    if (not isinstance(operations, list) or not all(isinstance(op, str) for op in operations)
            or sorted(operations) != sorted(POOL_OPERATIONS)):
        return dict(fields, reason="Unsupported pool operations")
    destination = reply.get("model_destination")
    provider, model = reply.get("provider"), reply.get("model")
    if (not isinstance(destination, str) or not isinstance(model, str) or _text(model, 256) != model
            or _model_destination(provider, model, destination) != destination):
        return dict(fields, reason="Invalid model destination policy")
    fields.update(model_destination=destination, model=model)
    head = reply.get("head")
    if not isinstance(head, str) or not COMMIT.fullmatch(head):
        return dict(fields, reason="Worker HEAD unavailable")
    fields["head"] = head
    available, accepting = reply.get("available"), reply.get("accepting")
    max_turns, lease = reply.get("max_turns"), reply.get("lease")
    maximum = reply.get("max_agents")
    digest = reply.get("grant_sha256")
    if (type(maximum) is not int or not 1 <= maximum <= MAX_AGENTS
            or type(available) is not int or not 0 <= available <= maximum
            or type(accepting) is not bool or accepting != (available > 0)
            or type(max_turns) is not int or not 1 <= max_turns <= MAX_TURNS
            or type(lease) is not int or not MIN_LEASE <= lease <= MAX_LEASE
            or not isinstance(digest, str) or not FINGERPRINT.fullmatch(digest)
            or not row["commits"] or row["commits"] != reply.get("commits")
            or row["gpu"] is None or row["gpu_free"] is None):
        return dict(fields, ok=False, reason="Malformed worker capacity")
    fields.update(max_agents=maximum, max_turns=max_turns, lease=lease, grant_sha256=digest)
    if head != local_head:
        return dict(fields, reason="Worker HEAD differs from controller HEAD")
    if head not in row["commits"]:
        return dict(fields, reason="Worker HEAD is not granted")
    return dict(fields, accepting=accepting, compatible=True)


def capacity(mission, workers, *, expected=None, call=None):
    """Ask each selected worker, in parallel, what it can accept for this project.

    ``expected`` optionally maps a worker name to ``peers.destination(mission, name)`` as
    the owner reviewed it; a worker whose pin or endpoint changed since then is skipped.
    """
    call = call or peers.call
    workers = list(dict.fromkeys(workers))
    expected = expected or {}
    project = project_identity(mission.repo)
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(workers)))) as pool:
        return list(pool.map(lambda name: _probe(mission, name, project, call, expected.get(name)), workers))


def pool_capacity(mission, workers, *, expected, call=None):
    """Preview approved workers using only pinned capacity requests.

    Expected pins are keyed by worker name and use the shape of peers.destination().
    Compatibility covers versioned pool operations and the current project HEAD.
    """
    call = call or peers.call
    workers = list(dict.fromkeys(workers))
    if not workers:
        return []
    head = _head(mission.repo)
    project = project_identity(mission.repo) if head else None

    def probe(name):
        row = dict(worker=name, ok=False, compatible=False, accepting=False, available=0,
                   commits=[], provider="", model="", gpu_free=None, pool_version=None,
                   head=None, model_destination=None, max_turns=None, lease=None)
        pin = expected.get(name) if expected is not None else None
        if (not isinstance(pin, (tuple, list)) or len(pin) != 2 or not isinstance(pin[0], str)
                or not FINGERPRINT.fullmatch(pin[0]) or not isinstance(pin[1], (tuple, list))
                or len(pin[1]) != 3 or not isinstance(pin[1][0], str)
                or type(pin[1][1]) is not int or type(pin[1][2]) is not bool):
            return dict(row, reason="Missing approved worker pin")
        if head is None:
            return dict(row, reason="Controller HEAD unavailable")
        row.update(_probe(mission, name, project, call, pin, pool_head=head))
        if not row["compatible"]:
            row.update(available=0, accepting=False)
        return row

    with ThreadPoolExecutor(max_workers=max(1, min(4, len(workers)))) as pool:
        return list(pool.map(probe, workers))


def dispatch(mission, workers, *, commit, prompt, title="", expected=None, call=None, before_submit=None,
             initial_patch=None, exclude_fingerprints=(), record_fields=None, gpu_policy="any", min_vram_mib=0):
    """Start one agent on the selected worker with the most free capacity.

    Workers that refuse definitely are skipped in turn. An uncertain outcome raises
    ``Ambiguous`` and stops: the agent is never submitted twice.

    ``initial_patch`` (owner-reviewed bytes) makes this a patch handoff: only workers
    whose grant allows handoffs are considered, and the patch is staged under the
    dispatch ID before the submission names its digest. Staging starts nothing.
    """
    call = call or peers.call
    gpu.validate(gpu_policy, min_vram_mib)
    if not workers:
        raise ValueError("Select at least one registered worker")
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit) or not _has_commit(mission.repo, commit):
        raise ValueError("Review a full commit that exists in this project")
    limit = PROMPT_BYTES
    if initial_patch is not None:
        if gpu_policy == "reserve":
            raise ValueError("A handoff cannot reserve a GPU")
        from . import remote_handoff
        remote_handoff.check_patch(initial_patch)
        limit = remote_handoff.PROMPT_BYTES
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > limit:
        raise ValueError("Enter a task of up to 16 KiB" if limit == PROMPT_BYTES
                         else f"Enter a task of up to {limit} bytes")
    title = title.strip() if isinstance(title, str) else ""
    if len(title) > TITLE_CHARS or (title and not title.isprintable()):
        raise ValueError(f"Use a single-line title of up to {TITLE_CHARS} characters")
    project = project_identity(mission.repo)
    attempts, candidates = [], []
    order = {name: index for index, name in enumerate(dict.fromkeys(workers))}
    for row in capacity(mission, workers, expected=expected, call=call):
        if not row["ok"]:
            attempts.append((row["worker"], row["reason"]))
        elif not row["available"]:
            attempts.append((row["worker"], row["reason"] or "no free capacity"))
        elif commit not in row["commits"]:
            attempts.append((row["worker"], "commit not in the worker's reviewed list"))
        elif not gpu.eligible(row.get("gpu_free" if gpu_policy == "reserve" else "gpu"), gpu_policy, min_vram_mib):
            attempts.append((row["worker"], "GPU requirement not met"))
        elif row["fingerprint"] in exclude_fingerprints:
            attempts.append((row["worker"], "source worker of this handoff"))
        elif initial_patch is not None and not row.get("handoff"):
            attempts.append((row["worker"], "worker does not accept patch handoffs"))
        else:
            candidates.append(row)
    candidates.sort(key=lambda row: (gpu.rank(row.get("gpu"), gpu_policy, row["available"]),
                                     -order[row["worker"]]), reverse=True)
    for row in candidates:
        name, pin = row["worker"], row["fingerprint"]
        record = dict(id=secrets.token_hex(16), worker=name, fingerprint=pin, endpoint=row["endpoint"],
                      commit=commit, title=title, gpu_policy=gpu_policy, min_vram_mib=min_vram_mib,
                      prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(), provider=row["provider"],
                      model=row["model"], created_at=time.time(), state="submitting", chat=row["chat"])
        if initial_patch is not None:
            record["patch_sha256"] = hashlib.sha256(initial_patch).hexdigest()
        record.update(record_fields or {})
        _save(mission, record)  # persisted first so an uncertain outcome is never lost
        if before_submit is not None:
            # Link the durable identifier to the fleet before a worker can observe it.
            try:
                before_submit(record.copy())
            except Exception:
                _save(mission, dict(record, state="not-started", checked_at=time.time()))
                raise

        def refused():
            if before_submit is None:
                _record_path(mission, record["id"]).unlink()
            else:
                # The fleet may need this result to reconcile a coordinator restart.
                _save(mission, dict(record, state="not-started", checked_at=time.time()))

        request = dict(op="agent_submit", dispatch=record["id"], project=project, commit=commit,
                       prompt=prompt, title=title)
        if gpu_policy == "reserve":
            request["reserve_gpu"] = True
        if gpu_policy in ("require", "reserve"):
            request["min_vram_mib"] = min_vram_mib
        if record["chat"]:
            request["chat"] = True
        if initial_patch is not None:
            from .remote_handoff import send_patch
            try:
                send_patch(mission, record, project, initial_patch, call)
            except PermissionError:
                refused()
                attempts.append((name, "registration changed since review"))
                continue
            except remote_handoff.StageRefused as exc:
                refused()
                attempts.append((name, exc.reason))
                continue
            except (OSError, LookupError, ValueError):
                # Staged bytes alone can never start an agent; the worker expires them.
                refused()
                attempts.append((name, "patch upload failed"))
                continue
            request.update(patch_sha256=record["patch_sha256"], patch_size=len(initial_patch))
        try:
            reply = call(mission, name, request, expected_fingerprint=pin,
                         expected_address=tuple(row["endpoint"]))
        except PermissionError:
            # Raised before sending when the registration changed: nothing was submitted.
            refused()
            attempts.append((name, "registration changed since review"))
            continue
        except (OSError, LookupError):
            raise Ambiguous(_save(mission, dict(record, state="unknown"))) from None
        if (isinstance(reply, dict) and reply.get("ok") is True and reply.get("accepted") is True
                and isinstance(reply.get("state"), str) and reply["state"] in ACTIVE | DONE
                and reply.get("dispatch") == record["id"] and reply.get("commit") == commit):
            record.update(_fields(reply), checked_at=time.time())
            return _save(mission, record)
        if (isinstance(reply, dict) and reply.get("ok") is False
                and reply.get("refused") is True and not reply.get("accepted")):
            refused()
            attempts.append((name, _reason(reply)))
            continue
        raise Ambiguous(_save(mission, dict(record, state="unknown", error=_reason(reply))))
    raise NoWorker(attempts)


def _fields(reply):
    state = reply.get("state")
    fields = dict(state=state if isinstance(state, str) and state in ACTIVE | DONE else "unknown")
    if type(reply.get("chat")) is bool:
        fields["chat"] = reply["chat"]
    task = reply.get("task")
    fields["task"] = task if isinstance(task, str) and re.fullmatch(r"[0-9a-f]{24}", task) else None
    for key in ("error", "outcome", "patch_error"):
        if reply.get(key):
            fields[key] = _text(reply[key])
    patch = reply.get("patch")
    if (isinstance(patch, dict) and type(patch.get("size")) is int and 0 <= patch["size"] <= PATCH_LIMIT
            and isinstance(patch.get("sha256"), str) and re.fullmatch(r"[a-f0-9]{64}", patch["sha256"])):
        fields["patch"] = dict(size=patch["size"], sha256=patch["sha256"])
    return fields


def _remote(mission, record, op, call, **fields):
    call = call or peers.call
    reply = call(mission, record["worker"], {"op": op, "dispatch": record["id"], **fields},
                 expected_fingerprint=record["fingerprint"],
                 expected_address=tuple(record["endpoint"]) if record.get("endpoint") else None)
    if not isinstance(reply, dict) or not reply.get("ok"):
        raise PermissionError(f"{record['worker']}: {_reason(reply)}")
    if reply.get("dispatch") != record["id"] or reply.get("commit") not in (None, record["commit"]):
        raise ValueError("Worker replied for a different task or commit")
    return reply


def status(mission, dispatch_id, *, call=None):
    record = load(mission, dispatch_id)
    if record["state"] in DONE and "checked_at" in record and (
            record["state"] != "finished" or "patch" in record):
        return record
    reply = _remote(mission, record, "agent_status", call)
    if reply.get("state") == "absent" and record["state"] in ("unknown", "submitting"):
        # Tombstone the ID so a delayed submission can never start afterwards.
        reply = _remote(mission, record, "agent_abandon", call)
        if reply.get("state") == "abandoned":
            reply = dict(reply, state="not-started")
    if reply.get("state") == "absent":
        raise LookupError(f"{record['worker']} has no record of this dispatch")
    record.update(_fields(reply), checked_at=time.time())
    return _save(mission, record)


def cancel(mission, dispatch_id, *, call=None):
    record = load(mission, dispatch_id)
    if record["state"] in ("unknown", "submitting"):
        record = status(mission, dispatch_id, call=call)
        if record["state"] not in ACTIVE:
            return record
    record.update(_fields(_remote(mission, record, "agent_cancel", call)), checked_at=time.time())
    return _save(mission, record)


def patch(mission, dispatch_id, *, call=None):
    """Retrieve the finished exported patch and verify it against the reported digest."""
    record = status(mission, dispatch_id, call=call)
    expected = record.get("patch")
    if record["state"] != "finished" or not expected:
        raise ValueError(record.get("patch_error") or "No finished patch for this dispatch")
    reply = _remote(mission, record, "agent_patch", call)
    try:
        data = base64.b64decode(reply.get("data", ""), validate=True)
    except (ValueError, TypeError):
        raise ValueError("Worker returned an invalid patch") from None
    if (len(data), hashlib.sha256(data).hexdigest()) != (expected["size"], expected["sha256"]):
        raise ValueError("Patch integrity check failed")
    return data


def _chat_record(mission, dispatch_id):
    record = load(mission, dispatch_id)
    if record.get("chat") is not True:
        raise PermissionError("Live chat was not enabled for this dispatch")
    return record


def chat_state(mission, dispatch_id, *, call=None):
    """Fetch this dispatch's current chat turn and visible conversation."""
    record = _chat_record(mission, dispatch_id)
    reply = _remote(mission, record, "agent_chat_state", call)
    return remote_chat.view(reply)


def chat_send(mission, dispatch_id, text, *, question_id, call=None):
    """Send to the specific chat turn previously shown to the controller."""
    record = _chat_record(mission, dispatch_id)
    text = remote_chat.validate(question_id, text)
    reply = _remote(mission, record, "agent_chat_send", call, turn=question_id, text=text)
    if reply.get("queued") is not True:
        raise ValueError("Worker did not confirm the message")
    return {"queued": True}
