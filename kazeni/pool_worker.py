"""Worker-side claims for automatic placement over the authenticated peer channel."""
import base64
import hashlib
import json
import os
import re
import secrets
import stat
import time

from . import agent_dispatch as dispatch, gpu, peers, scheduler
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .agent_dispatch import POOL_GRANT_TERMS, POOL_LOOKUPS, POOL_SUBMIT, POOL_TERMS, POOL_VERSION
from .controller import Controller, atomic, reserve

SUBMIT_FIELDS = {"terms", "project", "commit", "prompt", "title", "gpu_policy", "min_vram_mib"}
WORKER_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def grant_digest(grant):
    """Bind the whole persisted inbound grant, including its project and reviewed commits."""
    return _digest(grant)


def _directory(mission):
    # Keep permanent pool tombstones outside the manual dispatch pruner's glob.
    return dispatch._claims(mission, create=False) / "pool-v2"


def claim_path(mission, fingerprint, request_id):
    return _directory(mission) / f"{fingerprint}-{request_id}.json"


def _open(directory):
    fd = os.open(directory, DIR_FLAGS)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _load(path):
    try:
        fd = _open(path.parent)
    except FileNotFoundError:
        return None
    try:
        try:
            claim = read_json(fd, path.name, 8192)
        except FileNotFoundError:
            return None
    finally:
        os.close(fd)
    if not isinstance(claim, dict) or f"{claim.get('origin')}-{claim.get('dispatch')}.json" != path.name:
        raise ValueError("Invalid worker claim")
    return claim


def _save(path, claim):
    """Persist the claim before a launch or a reply on which a controller can act."""
    directory = path.parent
    directory.mkdir(mode=0o700, exist_ok=True)
    # The first claim must survive loss of power along with its parent directories.
    for parent in (directory.parent.parent, directory.parent):
        fd = _open(parent)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    fd = _open(directory)
    try:
        write_json(fd, path.name, claim)
    finally:
        os.close(fd)


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _validate_submission(request):
    project, commit = request["project"], request["commit"]
    title, prompt, terms = request["title"], request["prompt"], request["terms"]
    if not _matches(dispatch.PROJECT, project) or not _matches(dispatch.COMMIT, commit):
        raise ValueError("Expected a project and full commit")
    if not isinstance(title, str) or len(title) > dispatch.TITLE_CHARS or (title and not title.isprintable()):
        raise ValueError("Invalid title")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > dispatch.PROMPT_BYTES:
        raise ValueError("Enter a task of up to 16 KiB")
    gpu.validate(request["gpu_policy"], request["min_vram_mib"])
    if (not isinstance(terms, dict) or set(terms) != set(POOL_TERMS)
            or not _matches(WORKER_NAME, terms["worker"])
            or not _matches(dispatch.FINGERPRINT, terms["fingerprint"])
            or not _matches(dispatch.FINGERPRINT, terms["grant_sha256"])
            or type(terms["pool_version"]) is not int or terms["pool_version"] != POOL_VERSION
            or any(type(terms[key]) is not int for key in ("max_agents", "max_turns", "lease"))
            or not all(isinstance(terms[key], str) for key in ("provider", "model", "model_destination"))
            or dispatch._model_destination(terms["provider"], terms["model"], terms["model_destination"])
            != terms["model_destination"]):
        raise ValueError("Invalid reviewed worker terms")
    endpoint = terms["endpoint"]
    if (not isinstance(endpoint, list) or len(endpoint) != 3 or type(endpoint[2]) is not bool
            or type(endpoint[1]) is not int or not 1 <= endpoint[1] <= 65535
            or peers._address(endpoint[0], endpoint[2]) != endpoint[0]):
        raise ValueError("Invalid reviewed worker endpoint")


def _check_review(mission, grant, request):
    terms, project, commit = request["terms"], request["project"], request["commit"]
    cert = peers._directory(mission) / "identity" / "certificate.pem"
    if peers._certificate(cert)[1] != terms["fingerprint"]:
        raise dispatch._Refused("Worker certificate differs from review")
    actual = dispatch._pool_capability(mission, grant)
    actual.update(provider=grant["provider"], model=grant["model"], lease=grant["lease"],
                  max_turns=grant["max_turns"])
    if any(terms[key] != actual[key] for key in POOL_GRANT_TERMS):
        raise dispatch._Refused("Worker grant or model destination changed since review")
    if commit not in grant["commits"]:
        raise dispatch._Refused("Commit is not in the worker's reviewed list")
    if actual["head"] != commit or not dispatch._has_commit(mission.repo, commit):
        raise dispatch._Refused("Worker checkout is not at the reviewed commit")
    if project != grant.get("project") or dispatch.project_identity(mission.repo) != project:
        raise dispatch._Refused("Different project")


def _check_capacity(mission, grant, fingerprint, request):
    if not dispatch.accepting(mission):
        raise dispatch._Refused("Worker owner paused agent dispatch")
    if dispatch._active(mission, fingerprint) >= grant["max_agents"]:
        raise dispatch._Refused("Grant concurrency limit reached")
    policy, minimum = request["gpu_policy"], request["min_vram_mib"]
    if policy == "require" and not gpu.eligible(gpu.inventory(), policy, minimum):
        raise dispatch._Refused("Worker GPU requirement not met")
    # Detached supervisors still reserve VMs in the normal scheduler. Count newly
    # accepted pool sessions that may not yet be visible as scheduler tickets.
    tasks = mission._owner.tasks
    estimate = scheduler.preview(tasks.parent, tasks.name, device_model=grant["provider"] == "device")
    if estimate["available"] <= _pending(mission):
        reason = estimate["reason"] if not estimate["available"] else "Worker has pending VM admissions"
        raise dispatch._Refused(reason or "Worker has no free capacity")


def _prepare(mission, grant, request):
    from . import agent, vault

    provider = grant["provider"]
    key = vault.lookup(provider, mission.state_dir) if provider in dispatch.CLOUD else ""
    if provider in dispatch.CLOUD and not key:
        raise ValueError("The worker has no stored credential for its granted provider")
    settings = dict(prompt=request["prompt"], provider=provider, model=grant["model"], key=key,
                    endpoint=grant["endpoint"], limit=grant["max_turns"])
    agent.validate(**settings)
    control = Controller(mission.repo, image=mission.image, state_dir=mission.state_dir, coding=True,
                         device_model=provider == "device")
    if control.prepare() != request["commit"]:
        raise ValueError("Worker checkout changed before launch")
    return control, settings


def _start(mission, control, settings, claim, reservation, slot):
    from . import agent

    # The task ID is recorded before spawning, so a restarting peer can find
    # the exact session without looking through other owners' launches.
    minimum = claim["min_vram_mib"]
    meta = {"pool_dispatch": claim["assignment_sha256"]}
    if slot is not None:
        meta["gpu_reservation"] = dict(min_vram_mib=minimum, vram_mib=slot[1])
    task = control._start(claim["commit"], reservation, task_id=claim["task"], fleet=meta,
                          expires_at=time.time() + claim["lease"],
                          **({"gpu_fd": slot[0]} if slot is not None else {}))
    try:
        title = claim["title"] or f"Pooled agent {claim['dispatch'][:8]}"
        atomic(mission._owner.path(task["id"]) / "title", title.encode())
        agent.start(mission._owner, task["id"], can_delegate=False, **settings)
    except Exception:
        mission.cancel(task["id"])
        raise


def _submit(mission, path, claim, grant, fingerprint, request):
    prompt_sha256 = hashlib.sha256(request["prompt"].encode()).hexdigest()
    assignment = _digest(dict(request, prompt=prompt_sha256))
    if claim is not None:
        if claim["state"] == "abandoned" and not claim.get("assignment_sha256"):
            return _view(mission, path, claim)
        if claim.get("assignment_sha256") != assignment:
            raise dispatch._Refused("Dispatch ID already used for a different assignment")
        return _view(mission, path, claim)
    claim = _new(request, fingerprint)
    claim.update(commit=request["commit"], project=request["project"], title=request["title"],
                 provider=request["terms"]["provider"], model=request["terms"]["model"],
                 prompt_sha256=prompt_sha256, assignment_sha256=assignment,
                 min_vram_mib=request["min_vram_mib"], lease=request["terms"]["lease"])
    policy, minimum = request["gpu_policy"], request["min_vram_mib"]
    try:
        _check_review(mission, grant, request)
        control, settings = _prepare(mission, grant, request)
        _check_capacity(mission, grant, fingerprint, request)
        with reserve(control.tasks.parent) as reservation, gpu.reserve(
                control.tasks.parent, minimum if policy == "reserve" else None) as slot:
            claim.update(state="starting", task=secrets.token_hex(12))
            _save(path, claim)
            _start(mission, control, settings, claim, reservation, slot)
    except (dispatch._Refused, OSError, ValueError, LookupError) as exc:
        if claim["state"] == "starting":
            # The outcome of spawning may be uncertain. Resolve via the task ID
            # on a later call and never return a refusal that authorizes reroute.
            raise
        claim.update(state="refused", error=dispatch._text(str(exc)) or "Worker admission refused")
    else:
        claim["state"] = "launched"
    _save(path, claim)
    return _view(mission, path, claim)


def _new(request, fingerprint):
    return dict(dispatch=request["dispatch"], origin=fingerprint, state="abandoned", task=None,
                commit=None, prompt_sha256=None, created_at=time.time())


def _bound_task(mission, claim):
    try:
        task = mission._owner.status(claim["task"])
    except LookupError:
        return None
    if (task["id"] != claim["task"] or task["commit"] != claim["commit"]
            or task.get("pool_dispatch") != claim["assignment_sha256"]):
        raise ValueError("Worker task does not match the pool claim")
    return task


def _advance(mission, path, claim):
    if claim["state"] not in dispatch.OPEN_CLAIMS:
        return claim["state"], {}
    task = _bound_task(mission, claim)
    if task is None:
        claim.update(state="failed", error="Worker task is unavailable after admission")
        _save(path, claim)
        return "failed", {}
    if claim["state"] == "starting":
        # This call holds the submission lock, so the original launcher is gone.
        # If it never installed an agent, clean up the already identified VM.
        claim["state"] = "launched"
        if dispatch.agent_state(mission, claim["task"]) in (None, "failed", "stopped"):
            claim["cancel_requested"] = True
        _save(path, claim)
    state, detail = dispatch._task_state(mission, claim, task=task)
    if claim.get("cancel_requested") and state in dispatch.ACTIVE:
        mission.cancel(claim["task"])
        state, detail = dispatch._task_state(mission, claim)
    if state in dispatch.DONE:
        claim.update(state=state, detail=detail)
        _save(path, claim)
    return state, detail


def _read_patch(mission, claim):
    data = mission.patch(claim["task"])
    if len(data) > dispatch.PATCH_LIMIT:
        raise ValueError("Task patch exceeds 512 KiB")
    return data, {"patch_size": len(data), "patch_sha256": hashlib.sha256(data).hexdigest()}


def _view(mission, path, claim, *, patch=False):
    state, detail = _advance(mission, path, claim)
    view = {key: claim.get(key) for key in ("dispatch", "commit", "task", "prompt_sha256", "created_at",
                                           "provider", "model")}
    view.update(ok=True, state=state, **(detail or claim.get("detail", {})))
    if "error" in claim:
        view["error"] = claim["error"]
    if state != "finished":
        if patch:
            raise dispatch._Refused("No finished patch for this dispatch")
        return view
    result = claim.get("result")
    if result is None or patch:
        try:
            data, actual = _read_patch(mission, claim)
        except (OSError, ValueError, LookupError):
            if patch:
                raise dispatch._Refused("Worker patch is unavailable") from None
            return dict(view, patch_error="Worker patch is unavailable")
        if result is None:
            claim["result"] = result = actual
            _save(path, claim)
        elif actual != result:
            raise dispatch._Refused("Worker patch changed after completion")
    if patch:
        return dict(ok=True, dispatch=claim["dispatch"], commit=claim["commit"], prompt_sha256=claim["prompt_sha256"],
                    size=result["patch_size"], sha256=result["patch_sha256"], data=base64.b64encode(data).decode())
    return dict(view, **result)


def _lookup(mission, path, claim, fingerprint, request):
    op = request["op"]
    if claim is None:
        if op == POOL_LOOKUPS["status"]:
            return dict(ok=True, dispatch=request["dispatch"], state="absent", commit=None,
                        task=None, prompt_sha256=None)
        if op == POOL_LOOKUPS["patch"]:
            raise dispatch._Refused("No finished patch for this dispatch")
        claim = _new(request, fingerprint)
        _save(path, claim)
    elif op == POOL_LOOKUPS["cancel"] and claim["state"] in dispatch.OPEN_CLAIMS:
        claim["cancel_requested"] = True
        _save(path, claim)
    return _view(mission, path, claim, patch=op == POOL_LOOKUPS["patch"])


def handle(mission, request, fingerprint):
    """Serialize claims, launches, reconciliation, and cancellation for this checkout."""
    op, request_id = request["op"], request.get("dispatch")
    required = {"op", "dispatch", "pool_version"} | (SUBMIT_FIELDS if op == POOL_SUBMIT else set())
    if (set(request) != required or not _matches(dispatch.DISPATCH_ID, request_id)
            or type(request["pool_version"]) is not int or request["pool_version"] != POOL_VERSION):
        return dict(ok=False, error="Invalid pool request")
    try:
        if op == POOL_SUBMIT:
            _validate_submission(request)
        with dispatch._serial(mission):
            directory = peers._directory(mission)
            with peers._lock(directory):
                entry = peers._incoming(directory).get(fingerprint, {})
                grant = entry.get("agents")
                if not isinstance(grant, dict):
                    raise PermissionError("Permission denied")
                path = claim_path(mission, fingerprint, request_id)
                claim = _load(path)
                if claim is None and dispatch._claim(mission, fingerprint, request_id).exists():
                    raise dispatch._Refused("Dispatch ID already used by manual dispatch")
                if claim is not None and claim.get("project") not in (None, grant.get("project")):
                    raise PermissionError("Permission denied")
                if op == POOL_SUBMIT:
                    reply = _submit(mission, path, claim, grant, fingerprint, request)
                else:
                    reply = _lookup(mission, path, claim, fingerprint, request)
            if op != POOL_LOOKUPS["status"]:
                dispatch._audit(mission, "peer:" + fingerprint, op, request_id, reply.get("state", "exported"))
            return reply
    except (dispatch._Refused, PermissionError, ValueError) as exc:
        return dict(ok=False, error=dispatch._text(str(exc)) or "Invalid pool request")


def _claims(mission, pattern):
    for path in _directory(mission).glob(pattern):
        claim = _load(path)
        if claim is not None:
            yield path, claim


def active(mission, fingerprint):
    return sum(claim["state"] in dispatch.OPEN_CLAIMS and dispatch._task_state(mission, claim)[0] in dispatch.ACTIVE
               for _, claim in _claims(mission, f"{fingerprint}-*.json"))


def _pending(mission):
    return sum(claim["state"] in dispatch.OPEN_CLAIMS
               and dispatch._task_state(mission, claim)[0] in {"starting", "queued"}
               for _, claim in _claims(mission, "*-*.json"))


def inbound(mission):
    """Read pool admissions for the worker owner's dispatch history."""
    rows = []
    for _, claim in _claims(mission, "*-*.json"):
        state = (dispatch._task_state(mission, claim)[0]
                 if claim["state"] in dispatch.OPEN_CLAIMS else claim["state"])
        rows.append(dict(claim, ok=True, state=state))
    return rows
