"""Schedule an approved workflow's expanded jobs on pinned remote workers."""
from collections import Counter
from contextlib import contextmanager
import fcntl
import os
import secrets
import time

from . import ci_dispatch as dispatch, ci_values, peers
from .ci import TERMINAL
from .controller import acquire


INTERVAL = 2.0


def _paths(engine, run_id):
    path = dispatch._record_path(engine, run_id)
    return path.with_suffix(".schedule.lock"), path.with_suffix(".schedule.cancel")


@contextmanager
def _control(lock_path):
    """Prevent status probes from racing with scheduler start or blocked exit."""
    with lock_path.with_suffix(".control").open("ab") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        yield


def _load(engine, run_id):
    run = dispatch.load(engine, run_id)
    if run.get("kind") != "distributed":
        raise ValueError("Only per-job dispatches have a scheduler to resume")
    return run


def create(engine, manifest, workers):
    """Record the reviewed commit, expanded graph, and eligible worker pins."""
    workflow = manifest["workflow"]
    if "manual" not in workflow["triggers"]:
        raise ValueError("Workflow does not accept manual runs")
    for name, spec in workflow["jobs"].items():
        if used := ci_values.shared(spec):
            raise ValueError(f"Job {name} {used}. Per-job dispatch starts a job only after the success of the jobs it "
                             "needs and moves no values between workers. Dispatch the whole workflow to one worker instead")
        if spec.get("inputs"):
            raise ValueError(f"Job {name} uses artifacts from other jobs, which per-job dispatch cannot move between "
                             "workers. Dispatch the whole workflow to one worker instead")
        if spec.get("services") or spec.get("container"):
            use = "uses service containers, whose images" if spec.get("services") else "runs in a container, whose image"
            raise ValueError(f"Job {name} {use} each worker approves for itself. "
                             "Per-job dispatch cannot check that they match. Dispatch the whole workflow to one worker instead")
    owner = dispatch.peer_owner(engine)
    pins = {name: peers.fingerprint(owner, name) for name in dict.fromkeys(workers)}
    if not pins:
        raise ValueError("Name at least one registered worker")
    _, controller = peers.identity(owner)
    jobs = {name: dict(state="pending", needs=spec["needs"], platform=spec["runs_on"],
                       timeout_minutes=spec["timeout_minutes"]) for name, spec in workflow["jobs"].items()}
    run = dict(id=secrets.token_hex(16), kind="distributed", state="running", created_at=time.time(),
               name=workflow["name"], commit=manifest["commit"], workflow=manifest["filename"],
               workflow_sha256=manifest["workflow_sha256"], local_workflow_commit=manifest["workflow_commit"],
               controller=controller, workers=pins, jobs=jobs)
    return dispatch._save(engine, run)


def resume(engine, run_id):
    """Start at most one detached scheduler for this run."""
    run = _load(engine, run_id)
    lock_path, _ = _paths(engine, run_id)
    with _control(lock_path), lock_path.open("ab") as lock:
        if acquire(lock):
            run = _load(engine, run_id)
            if run["state"] not in TERMINAL:
                dispatch.coordinator(engine, lock, "distributed", run_id, str(lock.fileno()), environment=())
    return run


def status(engine, run_id):
    lock_path, cancel_path = _paths(engine, run_id)
    with _control(lock_path), lock_path.open("ab") as lock:
        inactive = acquire(lock)
        run = _load(engine, run_id)
    if run["state"] not in TERMINAL:
        if inactive and run["state"] != "blocked":
            return dict(run, state="interrupted", error="Resume this dispatch to reconcile its jobs")
        if not inactive:
            if cancel_path.exists():
                return dict(run, state="cancelling")
            if run["state"] == "blocked":
                return dict(run, state="running", error=None)
    return run


def cancel(engine, run_id):
    run = _load(engine, run_id)
    if run["state"] in TERMINAL:
        return run
    _, cancel_path = _paths(engine, run_id)
    cancel_path.touch()
    run = resume(engine, run_id)
    return dict(run, state="cancelling") if run["state"] not in TERMINAL else run


def wait(engine, run_id, *, interval=INTERVAL):
    while True:
        run = status(engine, run_id)
        if run["state"] in TERMINAL | {"blocked", "interrupted"}:
            return run
        time.sleep(interval)


def _remote_record(run, item):
    worker = item["worker"]
    return dict(id=item["dispatch_id"], worker=worker, fingerprint=run["workers"][worker],
                controller=run["controller"])


def _job_request(run, name):
    return dict(commit=run["commit"], workflow=run["workflow"], workflow_sha256=run["workflow_sha256"], job=name)


def _apply_reply(run, name, reply):
    item = run["jobs"][name]
    expected = _job_request(run, name)
    if (reply.get("dispatch") != item["dispatch_id"] or reply.get("state") not in dispatch.ACTIVE | TERMINAL
            or any(reply.get(key) != value for key, value in expected.items())):
        raise OSError("Worker returned a mismatched job status")
    state = reply["state"]
    worker_run = dispatch.checked_run(reply) or {}
    result = worker_run.get("jobs", {}).get(name, {})
    if state == "success" and result.get("state") != "success":
        raise OSError("Worker did not confirm the requested job succeeded")
    if state == "failed" and result.get("state") == "expired":
        state = "expired"
    item.update(state=state, workflow_commit=reply.get("workflow_commit"), run_id=worker_run.get("id"),
                artifacts=result.get("artifacts", []), images=worker_run.get("images", {}),
                dependencies=worker_run.get("dependencies", {}), error=result.get("error") or dispatch.checked_error(reply))


def _discard_placement(item):
    item.pop("worker")
    item.pop("dispatch_id")
    item.update(state="pending", error=None)


def _reconcile(engine, run, name, stopping, call):
    item = run["jobs"][name]
    record = _remote_record(run, item)
    reply = dispatch._remote(engine, record, {"op": "ci_status"}, call)
    if item["state"] in {"submitting", "unknown"}:
        if reply.get("state") == "absent":
            # A delayed submission may still arrive until the worker claims this tombstone.
            reply = dispatch._remote(engine, record, {"op": "ci_abandon"}, call)
        if reply.get("state") == "abandoned" and reply.get("dispatch") == record["id"]:
            _discard_placement(item)
            return
    _apply_reply(run, name, reply)
    if stopping and item["state"] in dispatch.ACTIVE:
        reply = dispatch._remote(engine, record, {"op": "ci_cancel"}, call)
        _apply_reply(run, name, reply)


def _place(engine, run, name, cancel_path, call):
    item = run["jobs"][name]
    request = dict(_job_request(run, name), controller=run["controller"])
    owner = dispatch.peer_owner(engine)
    active = Counter(job["worker"] for job in run["jobs"].values()
                     if job.get("worker") and job["state"] not in TERMINAL)
    attempts, retry = {}, False
    deadline = item["ready_at"] + 60 * item["timeout_minutes"]
    for worker in sorted(run["workers"], key=lambda worker: active[worker]):
        if cancel_path.exists() or time.time() >= deadline:
            break
        pin = run["workers"][worker]
        try:
            capacity = call(owner, worker, dict(request, op="ci_job_capacity"), expected_fingerprint=pin)
        except (OSError, LookupError) as exc:
            attempts[worker] = str(exc)[:200]
            retry = True
            continue
        if capacity.get("ok") is not True or capacity.get("accepting") is not True:
            attempts[worker] = dispatch._reason(capacity)
            retry |= capacity.get("retryable") is True
            continue
        if cancel_path.exists() or time.time() >= deadline:
            break
        item.update(worker=worker, dispatch_id=secrets.token_hex(16), state="submitting", error=None)
        item.pop("waiting", None)
        dispatch._save(engine, run)
        try:
            reply = call(owner, worker, dict(request, op="ci_submit_job", dispatch=item["dispatch_id"]),
                         expected_fingerprint=pin)
            if reply.get("ok") is True and reply.get("accepted") is True:
                _apply_reply(run, name, reply)
                return
            if reply.get("ok") is False and reply.get("refused") is True:
                _discard_placement(item)
                attempts[worker] = dispatch._reason(reply)
                retry |= reply.get("retryable") is True
                dispatch._save(engine, run)
                continue
        except (OSError, LookupError):
            pass
        item.update(state="unknown", error="Submission outcome is uncertain")
        return
    if cancel_path.exists():
        item.update(state="cancelled")
    elif time.time() >= deadline:
        item.update(state="expired", error="Timed out waiting for an eligible worker")
    elif retry:
        item["waiting"] = attempts
        return
    else:
        item.update(state="failed", error="No registered worker accepted the job")
    item.pop("waiting", None)
    item["attempts"] = attempts


def advance(engine, run, *, call=None):
    """Reconcile all in-flight jobs before dispatching any newly ready jobs."""
    call = call or peers.call
    _, cancel_path = _paths(engine, run["id"])
    stopping = cancel_path.exists()
    run.update(state="running", error=None)
    unresolved = []
    jobs = run["jobs"]
    for name, item in jobs.items():
        if item["state"] in TERMINAL or "dispatch_id" not in item:
            continue
        try:
            _reconcile(engine, run, name, stopping, call)
        except (OSError, LookupError) as exc:
            item["error"] = str(exc)[:300]
            unresolved.append(name)
    # Persist completed reconciliation before using it to satisfy prerequisites.
    dispatch._save(engine, run)
    for name, item in jobs.items():
        if item["state"] != "pending":
            continue
        if cancel_path.exists():
            item.update(state="cancelled", error=None)
            item.pop("waiting", None)
            continue
        needs = [jobs[dependency]["state"] for dependency in item["needs"]]
        if any(state in TERMINAL - {"success"} for state in needs):
            item.update(state="skipped", error="Dependency did not succeed")
        elif not unresolved and all(state == "success" for state in needs):
            item.setdefault("ready_at", time.time())
            _place(engine, run, name, cancel_path, call)
            dispatch._save(engine, run)
            if item["state"] == "unknown":
                break  # reconcile this claim before sending another submission
    states = {job["state"] for job in jobs.values()}
    if states <= TERMINAL:
        outcome = "cancelled" if cancel_path.exists() else "success" if states == {"success"} else "failed"
        run.update(state=outcome, closed_at=time.time())
    elif unresolved:
        run.update(state="blocked", error="Resume to reconcile jobs on their original workers: "
                   + ", ".join(unresolved))
    return dispatch._save(engine, run)


def coordinate(engine, run_id, lock_fd):
    lock_path, cancel_path = _paths(engine, run_id)
    with os.fdopen(lock_fd, "rb") as lock:
        if not os.path.samestat(os.fstat(lock_fd), lock_path.stat()) or not acquire(lock):
            raise ValueError("The distributed coordinator requires its owner lock")
        run = _load(engine, run_id)
        while run["state"] not in TERMINAL:
            cancelling = cancel_path.exists()
            advance(engine, run)
            if run["state"] == "blocked":
                with _control(lock_path):
                    if cancelling or not cancel_path.exists():
                        lock.close()
                        break
            if run["state"] not in TERMINAL:
                time.sleep(INTERVAL)
    return 0 if run["state"] == "success" else 2 if run["state"] == "blocked" else 1


def logs(engine, run_id, job=None, *, call=None):
    run = _load(engine, run_id)
    for name in (job,) if job is not None else run["jobs"]:
        item = run["jobs"].get(name)
        if item is None:
            raise ValueError("Unknown job")
        if item.get("dispatch_id") and item["state"] not in {"submitting", "unknown"}:
            yield from dispatch.worker_logs(engine, _remote_record(run, item), name, call=call)
        else:
            yield f"=== {name} [{item['state']}] ==="
        if item.get("error"):
            yield item["error"]


def artifact(engine, run_id, job, name, *, call=None):
    run = _load(engine, run_id)
    item = run["jobs"].get(job)
    if not item or item["state"] != "success":
        raise ValueError("Choose a successful job")
    expected = next((entry for entry in item.get("artifacts", []) if entry["name"] == name), None)
    return dispatch.worker_artifact(engine, _remote_record(run, item), job, name, expected, call=call)
