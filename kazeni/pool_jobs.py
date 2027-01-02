"""One private placement journal per project. Only a queued entry can select a destination."""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
import time

from . import agent_dispatch as dispatch, compute_pool as pool, gpu, peers, pool_placement
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .controller import Controller, ROOT, TASK_ID, acquire, atomic, reserve

TERMINAL = {"blocked", "expired", "cancelled", "finished", "failed"}
PENDING = {"queued", "checking", "cancelling"}
PUBLIC = ("id", "state", "created_at", "deadline", "title", "commit", "worker",
          "task", "reason", "local_reason", "local_only", "patch_sha256", "patch_size")
LIMIT = 256 * 1024
MAX_PENDING = 16
WORKER_RETRY_SECONDS = 30


@contextmanager
def _directory(mission):
    with pool._directory(mission) as parent:
        try:
            os.mkdir("pool-jobs", 0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
        fd = os.open("pool-jobs", DIR_FLAGS, dir_fd=parent)
        try:
            check_private(fd, "directory", stat.S_ISDIR)
            yield fd
        finally:
            os.close(fd)


@contextmanager
def _lock(fd, name, *, wait=True):
    lock = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(lock, "rb") as stream:
        check_private(lock, "file", stat.S_ISREG)
        if wait:
            fcntl.flock(lock, fcntl.LOCK_EX)
        elif not acquire(stream):
            yield None
            return
        yield lock


def _check_id(value):
    if not isinstance(value, str) or not dispatch.DISPATCH_ID.fullmatch(value):
        raise ValueError("Use a request ID of 32 lowercase hexadecimal characters")


def _read(fd, request_id):
    _check_id(request_id)
    try:
        job = read_json(fd, request_id + ".json", LIMIT)
    except FileNotFoundError:
        raise LookupError("Unknown pool request") from None
    if (not isinstance(job, dict) or job.get("id") != request_id or job.get("version") != 1
            or job.get("state") not in TERMINAL | PENDING | {"running"}):
        raise ValueError("Invalid placement record")
    return job


def _all(fd):
    jobs = [_read(fd, name[:-5]) for name in os.listdir(fd) if name.endswith(".json")]
    return sorted(jobs, key=lambda row: (row["created_at"], row["id"]))


def _save(fd, job, state, reason):
    job.update(state=state, reason=reason)
    if state in TERMINAL or state == "running":
        job.pop("prompt", None)
    write_json(fd, job["id"] + ".json", job)


def _public(job, queue):
    result = {key: job.get(key) for key in PUBLIC}
    if "last_worker_reply_at" in job:
        result["last_worker_reply_at"] = job["last_worker_reply_at"]
    result["position"] = queue.index(job["id"]) + 1 if job["id"] in queue else None
    return result


def _queue(jobs):
    return [j["id"] for j in jobs if j["state"] == "queued"]


def settings(mission):
    policy = pool.status(mission)
    if not policy.get("local"):
        return dict(enabled=False)
    return policy


def records(mission):
    with _directory(mission) as fd:
        jobs = _all(fd)
    if any(job["state"] in PENDING for job in jobs):
        _wake(mission)
    queue = _queue(jobs)
    return [_public(job, queue) for job in reversed(jobs)]


def _assignment(prompt, title, commit, local_only, committed_only, gpu_policy, min_vram_mib, timeout):
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > dispatch.PROMPT_BYTES
            or not isinstance(title, str) or len(title) > dispatch.TITLE_CHARS or (title and not title.isprintable())
            or not isinstance(commit, str) or not dispatch.COMMIT.fullmatch(commit)
            or type(local_only) is not bool or type(committed_only) is not bool
            or type(timeout) is not int or not 1 <= timeout <= 3600):
        raise ValueError("Check the task, full commit and placement timeout (1 to 3600 seconds)")
    gpu.validate(gpu_policy, min_vram_mib)
    fields = dict(prompt=prompt, title=title, commit=commit, local_only=local_only, committed_only=committed_only,
                  gpu_policy=gpu_policy, min_vram_mib=min_vram_mib, timeout=timeout)
    fields["digest"] = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    fields["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    return fields


def submit(mission, request_id, prompt, *, commit, title="", local_only=False, committed_only=False,
           gpu_policy="any", min_vram_mib=0, timeout=600, expected_review=None):
    """Retrying the same ID only observes or advances its original placement."""
    _check_id(request_id)
    args = _assignment(prompt, title, commit, local_only, committed_only, gpu_policy, min_vram_mib, timeout)
    with _directory(mission) as fd, _lock(fd, "enqueue.lock"):
        try:
            prior = _read(fd, request_id)
        except LookupError:
            policy = settings(mission)
            if not policy["enabled"] or policy["commit"] != commit or pool._head(mission) != commit:
                raise ValueError("Review and enable task placement for this commit and local model")
            if expected_review is not None and policy["review"] != expected_review:
                raise ValueError("Pool settings changed. Review the current approval.")
            if not committed_only and pool.Store(mission.repo).status():
                raise ValueError("Review uncommitted changes before submitting a task")
            if sum(j["state"] in PENDING for j in _all(fd)) >= MAX_PENDING:
                raise ValueError("Too many pending placement requests")
            if local_only:
                policy["workers"] = []
            now = time.time()
            job = dict(args, id=request_id, version=1, policy=policy, project=dispatch.project_identity(mission.repo),
                       created_at=now, deadline=now+timeout, worker=None, task=None, local_reason="", excluded=[])
            _save(fd, job, "queued", "Waiting for placement")
        else:
            if prior["digest"] != args["digest"]:
                raise ValueError("Request ID already belongs to a different assignment")
    return status(mission, request_id)


def _local_start(mission, job):
    """Allocate the exact ID persisted before launch, without granting child delegation."""
    from . import agent, vault
    model = job["policy"]["local"]
    provider = model["provider"]
    key = vault.lookup(provider, mission.state_dir) if provider in dispatch.CLOUD else ""
    args = dict(provider=provider, prompt=job["prompt"], model=model["model"], key=key,
                limit=model["max_turns"])
    if provider == "local":
        args["endpoint"] = model["model_destination"]
    agent.validate(**args)
    control = Controller(mission.repo, image=mission.image, state_dir=mission.state_dir,
                         coding=True, lease=model["lease"], device_model=provider == "device")
    if control.prepare() != job["commit"]:
        raise ValueError("Project changed before launch")
    minimum = job["min_vram_mib"] if job["gpu_policy"] == "reserve" else None
    with reserve(control.tasks.parent) as slot, gpu.reserve(control.tasks.parent, minimum) as card:
        meta = dict(pool_request=job["id"])
        if card is not None:
            meta["gpu_reservation"] = dict(min_vram_mib=minimum, vram_mib=card[1])
        control._start(job["commit"], slot, task_id=job["task"], fleet=meta, gpu_fd=card[0] if card else None)
    control.task_id = job["task"]
    try:
        atomic(control.path(job["task"]) / "title", (job["title"] or "Pool " + job["id"][:8]).encode())
        agent.start(control, job["task"], **args)
    except Exception:
        mission.cancel(job["task"])
        raise


def _local_status(mission, fd, job):
    try:
        task = mission._owner.status(job["task"])
        if task.get("pool_request") != job["id"] or task["commit"] != job["commit"]:
            raise ValueError("Session identity changed")
        if task["state"] != "closed" and (job["state"] == "cancelling" or
                (job["state"] == "checking" and dispatch.agent_state(mission, job["task"]) is None)):
            mission.cancel(job["task"])
        state, _ = dispatch._task_state(mission, dict(state="launched", task=job["task"]))
        if state == "finished":
            try:
                data = mission.patch(job["task"])
            except (OSError, ValueError, LookupError):
                return _save(fd, job, state, "Local task finished without an available patch")
            job.update(patch_sha256=hashlib.sha256(data).hexdigest(), patch_size=len(data))
    except (OSError, LookupError, ValueError):
        # A recorded start can never return to placement, including after a crash.
        if job["state"] != "cancelling":
            _save(fd, job, "failed", "Local session unavailable. Check the original session.")
        return
    if state in TERMINAL:
        _save(fd, job, state, "Local task " + state)
    elif job["state"] != "cancelling":
        _save(fd, job, "running", "Local session " + state)


def _terms(job):
    return next(row for row in job["policy"]["workers"] if row["worker"] == job["worker"])


def _dispatch_id(job):
    return job.get("dispatch_id", job["id"])


def _call(mission, job, request):
    terms = _terms(job)
    reply = peers.call(mission, job["worker"], request, expected_fingerprint=terms["fingerprint"],
                       expected_address=tuple(terms["endpoint"]))
    if not isinstance(reply, dict) or reply.get("ok") is not True or reply.get("dispatch") != request["dispatch"]:
        raise ValueError("Worker reply does not confirm the original request")
    if reply.get("state") in ("absent", "abandoned"):
        if (request["op"] == dispatch.POOL_LOOKUPS["patch"] or
                any(reply.get(key) is not None for key in ("task", "commit", "prompt_sha256"))):
            raise ValueError("Invalid worker tombstone")
    else:
        if reply.get("commit") != job["commit"] or reply.get("prompt_sha256") != job["prompt_sha256"]:
            raise ValueError("Worker reply does not match the assignment")
    return reply


def _remote(mission, fd, job, *, submit_request=None):
    cancelling = job["state"] == "cancelling"
    dispatch_id = _dispatch_id(job)
    try:
        request = submit_request or dispatch.pool_lookup("cancel" if cancelling else "status", dispatch_id)
        reply = _call(mission, job, request)
        if reply.get("state") == "absent" and not job["task"]:
            # An absent status may race a delayed submit. Fence that ID before fallback.
            reply = _call(mission, job, dispatch.pool_lookup("abandon", dispatch_id))
        state = reply.get("state")
        if state in ("refused", "abandoned", "not-started") and not job["task"] and not reply.get("task"):
            if cancelling:
                job["last_worker_reply_at"] = time.time()
                return _save(fd, job, "cancelled", "Worker confirmed no launch")
            if state == "refused":
                # This ID is durably closed on the worker. A fresh capacity
                # check may permit a new claim there after the retry delay.
                job.setdefault("retry_after", {})[job["worker"]] = time.time() + WORKER_RETRY_SECONDS
            else:
                job["excluded"].append(job["worker"])
            job["worker"] = None
            job.pop("dispatch_id", None)
            job.pop("last_worker_reply_at", None)
            return _save(fd, job, "queued", "Original worker confirmed no launch. Checking other capacity.")
        task = reply.get("task")
        if not isinstance(task, str) or not TASK_ID.fullmatch(task) or (job["task"] and job["task"] != task):
            raise ValueError("Unconfirmed worker session")
        if state == "finished":
            if reply.get("patch_error"):
                job.update(task=task, last_worker_reply_at=time.time())
                return _save(fd, job, state, "Worker task finished without an available patch")
            digest, size = reply.get("patch_sha256"), reply.get("patch_size")
            if (not isinstance(digest, str) or not dispatch.FINGERPRINT.fullmatch(digest)
                    or type(size) is not int or not 0 <= size <= dispatch.PATCH_LIMIT):
                raise ValueError("Invalid patch receipt")
            job.update(patch_sha256=digest, patch_size=size)
        if state not in ("running", "queued", "finished", "failed", "cancelled"):
            raise ValueError("Checking worker")
        # Timestamp only a validated response for this claim, on our clock.
        job.update(task=task, last_worker_reply_at=time.time())
        if state in TERMINAL:
            _save(fd, job, state, "Worker task " + state)
        elif cancelling:
            _save(fd, job, "cancelling", "Cancellation pending")
        else:
            _save(fd, job, "running", "Worker session " + state)
    except (OSError, LookupError, ValueError, TypeError):
        _save(fd, job, "cancelling" if cancelling else "checking",
              "Cancellation pending" if cancelling else "Checking original worker")


def _held(fd, job, local):
    job["local_reason"] = reason = local["reason"]
    if local["blocked"]:
        state = "queued" if reason == "Scheduler busy. Preview again." else "blocked"
        _save(fd, job, state, reason)
        return True
    if job["policy"]["workers"] and not local["available"] and (hold := pool._controller_hold(local)):
        _save(fd, job, "queued", hold)
        return True
    return False


def _place(mission, fd, job):
    if time.time() >= job["deadline"]:
        return _save(fd, job, "expired", "Placement deadline reached")
    if _queue(_all(fd))[0] != job["id"]:
        return
    policy = job["policy"]
    current = settings(mission)
    if not current["enabled"] or current["review"] != policy["review"]:
        return _save(fd, job, "blocked", "Placement approval changed")
    opts = dict(device_model=policy["local"]["provider"] == "device", gpu_policy=job["gpu_policy"],
                min_vram_mib=job["min_vram_mib"])
    if pool._head(mission) != job["commit"] or (not job["committed_only"] and pool.Store(mission.repo).status()):
        return _save(fd, job, "blocked", "Project changed before placement")
    # A supervisor reserves its VM asynchronously. Count its pending start
    # until the shared scheduler can see a live allocation.
    pending = 0
    for other in _all(fd):
        if other["worker"] == "local" and other["state"] not in TERMINAL:
            try:
                if mission._owner.status(other["task"])["state"] == "queued":
                    pending += 1
            except (OSError, LookupError, ValueError):
                continue
    def estimate_local():
        estimate = pool_placement.local_capacity(mission, **opts)
        if pending and estimate["available"] and pending >= estimate["available"]:
            estimate = dict(estimate, available=0, reason="Waiting for a local supervisor slot")
        return estimate

    local = estimate_local()
    if _held(fd, job, local):
        return
    probe = not local["available"] and bool(policy["workers"])
    rows = pool._worker_capacity(mission, current, job["commit"]) if probe else []
    retry_after = job.get("retry_after", {})
    with peers._lock(peers._directory(mission)):
        if settings(mission).get("review") != policy["review"] or pool._head(mission) != job["commit"]:
            return _save(fd, job, "blocked", "Placement approval changed")
        if probe:
            if not job["committed_only"] and pool.Store(mission.repo).status():
                return _save(fd, job, "blocked", "Project changed before placement")
            # A peer probe may take seconds. Honor a new local hold or policy
            # block before sharing the assignment and prefer recovered local capacity.
            local = estimate_local()
            if _held(fd, job, local):
                return
        now = time.time()
        if now >= job["deadline"]:
            return _save(fd, job, "expired", "Placement deadline reached")
        rows = [row for row in rows if row["worker"] not in job["excluded"]
                and retry_after.get(row["worker"], 0) <= now]
        placement = pool_placement.choose(local, rows, gpu_policy=job["gpu_policy"],
                                          min_vram_mib=job["min_vram_mib"])
        if placement["decision"] in ("wait", "blocked"):
            state = "queued" if placement["decision"] == "wait" else "blocked"
            return _save(fd, job, state, placement["reason"])
        chosen = placement["worker"] or "local"
        job["worker"] = chosen
        if chosen == "local":
            job["task"] = secrets.token_hex(12)
        elif chosen in retry_after:
            job["dispatch_id"] = secrets.token_hex(16)
        _save(fd, job, "checking", "Starting local session" if chosen == "local" else "Checking original worker")
    if chosen == "local":
        try:
            _local_start(mission, job)
        except BlockingIOError:
            if not (mission._owner.tasks / job["task"]).exists():
                job.update(worker=None, task=None)
                return _save(fd, job, "queued", "Waiting for a local supervisor slot")
        except (ValueError, LookupError, OSError, subprocess.SubprocessError):
            return _save(fd, job, "failed", "Check the local model, credentials and VM image")
        return _local_status(mission, fd, job)
    request = dispatch.pool_request(_terms(job), request_id=_dispatch_id(job), project=job["project"],
                                    commit=job["commit"], prompt=job["prompt"], title=job["title"],
                                    gpu_policy=job["gpu_policy"], min_vram_mib=job["min_vram_mib"])
    _remote(mission, fd, job, submit_request=request)


def _advance(mission, fd, request_id, *, cancelling=False):
    _check_id(request_id)
    with _lock(fd, request_id + ".lock"):
        job = _read(fd, request_id)
        if job["state"] in TERMINAL:
            return job
        if cancelling:
            if job["state"] == "queued":
                _save(fd, job, "cancelled", "Cancelled before placement")
                return job
            _save(fd, job, "cancelling", "Cancellation pending")
        if job["state"] == "queued":
            try:
                with _lock(fd, "placement.lock"):
                    _place(mission, fd, job)
            except (ValueError, LookupError, OSError, subprocess.SubprocessError):
                if job["state"] != "queued":
                    raise
                _save(fd, job, "blocked", "Could not recheck placement approval or capacity")
        elif job["worker"] == "local":
            _local_status(mission, fd, job)
        else:
            _remote(mission, fd, job)
        return job


def _check(mission, request_id, cancelling):
    with _directory(mission) as fd:
        job = _advance(mission, fd, request_id, cancelling=cancelling)
        queue = _queue(_all(fd))
    if queue or job["state"] in PENDING:
        _wake(mission)
    return _public(job, queue)


def status(mission, request_id):
    return _check(mission, request_id, False)


def cancel(mission, request_id):
    return _check(mission, request_id, True)


def patch(mission, request_id):
    from . import pool_patch
    with _directory(mission) as fd:
        job = _advance(mission, fd, request_id)
    if job["state"] != "finished" or not job.get("patch_sha256"):
        raise ValueError("This request has no completed patch")
    if job["worker"] == "local":
        task = mission._owner.status(job["task"])
        if task.get("pool_request") != request_id or task["commit"] != job["commit"]:
            raise ValueError("Local session identity changed")
        data = mission.patch(job["task"])
    else:
        response = _call(mission, job, dispatch.pool_lookup("patch", _dispatch_id(job)))
        encoded = response.get("data")
        if (response.get("sha256") != job["patch_sha256"] or type(response.get("size")) is not int
                or response["size"] != job["patch_size"] or not isinstance(encoded, str)
                or len(encoded) > 4 * ((dispatch.PATCH_LIMIT + 2) // 3)):
            raise ValueError("Worker patch does not match the completion receipt")
        data = base64.b64decode(encoded, validate=True)
    verified = pool_patch.verify(mission.repo, job["commit"], data,
                                 size=job["patch_size"], sha256=job["patch_sha256"])
    return dict(verified, id=request_id, worker=job["worker"])


def _wake(mission):
    """Pass an exclusive lock to at most one detached queue runner per project."""
    with _directory(mission) as fd, _lock(fd, "runner.lock", wait=False) as lock:
        if lock is None:
            return
        command = [sys.executable, "-I", "-c",
                   "import sys; sys.path.insert(0,sys.argv.pop(1)); from kazeni.pool_jobs import _run; _run()",
                   str(ROOT), str(mission.repo), str(mission.image), str(mission._owner.tasks.parent), str(lock)]
        subprocess.Popen(command, pass_fds=(lock,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


def _run():
    from .mission import Mission
    _, repo, image, state, lock = sys.argv
    mission = Mission(repo, image=image, state_dir=state)
    with _directory(mission) as fd:
        while True:
            with _lock(fd, "enqueue.lock"):
                now = time.time()
                pending = [j for j in _all(fd) if j["state"] == "queued" or
                           (j["state"] in ("checking", "cancelling") and
                            now < j["deadline"] + 6 * 3600)]
                if not pending:
                    # Release before a concurrent submitter checks for a runner.
                    os.close(int(lock))
                    return
            for job in pending:
                _advance(mission, fd, job["id"])
            time.sleep(5)
