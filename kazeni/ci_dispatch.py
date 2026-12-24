"""Opt-in, workflow-level CI dispatch to registered Kazeni workers.

The controller plans a workflow locally, chooses one registered worker and asks
it over the pinned mTLS peer channel to run that exact commit. The worker owner
grants inbound CI separately from the desktop scopes, names the workflows that
may run and the trusted local revision their definitions come from. The worker
never fetches code from the request: the exact commit must already exist in its
own checkout or mirror, and the requested workflow digest must match the one it
resolves from its trusted revision.

Every submission carries a controller-chosen dispatch ID. The worker claims it
atomically, so a refused submission has started nothing, a repeated submission
returns the existing claim and an uncertain one can be resolved later with
``ci remote status``.
"""
import base64
from contextlib import contextmanager, suppress
import fcntl
from itertools import islice
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from . import artifact_cache, ci_containers, peers
from .ci import CI, TERMINAL, plan, revision, single_job
from .controller import ROOT, acquire, atomic, reserve

DISPATCH_ID = re.compile(r"[0-9a-f]{32}")
COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
DIGEST = re.compile(r"[a-f0-9]{64}")
FINGERPRINT = re.compile(r"[a-f0-9]{64}")
WORKFLOW = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,100}\.ya?ml")
JOB = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}")
CLAIM = re.compile(r"[a-f0-9]{64}-[0-9a-f]{32}\.json")
MAX_RUNS = 4
MAX_WORKFLOWS = 16
MAX_JOB_COMMITS = 32
LOG_BYTES = 1024 * 1024
LOG_LINES = 2000
LOG_LINE_CHARS = 4096
LOG_TOTAL_CHARS = 64 * 1024 * 1024
RUN_BYTES = 256 * 1024
MAX_ABANDONED = 500
# Peer requests are cut off after seconds, so no submission can still arrive a day later.
ABANDONED_AGE = 24 * 3600
ACTIVE = {"starting", "running"}
DONE = TERMINAL | {"abandoned", "not-started"}
FIELDS = {
    "ci_capacity": (),
    "ci_submit": ("dispatch", "commit", "workflow", "workflow_sha256"),
    "ci_job_capacity": ("commit", "workflow", "workflow_sha256", "job"),
    "ci_submit_job": ("dispatch", "commit", "workflow", "workflow_sha256", "job"),
    "ci_status": ("dispatch",),
    "ci_logs": ("dispatch", "job", "offset"),
    "ci_cancel": ("dispatch",),
    "ci_abandon": ("dispatch",),
    "ci_artifact": ("dispatch", "job", "name"),
    "ci_artifact_check": ("dispatch", "job", "name"),
}
BOUND_CONTROLLER = {"ci_job_capacity", "ci_submit_job"}
TOO_LARGE = (f"The artifact exceeds the {artifact_cache.ARTIFACT_BYTES // 1024**2} MiB limit for transfers between "
             "workers. Download it on the worker that ran the job")
ENVIRONMENT = ("KAZENI_MAX_VMS", "OVMF_CODE", "OVMF_VARS", "KAZENI_WINDOWS_IMAGE", "KAZENI_CI_POLICY")


class Refused(Exception):
    """A definite refusal: the worker started nothing for this request."""

    def __init__(self, reason, *, retryable=False):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


class NoWorker(LookupError):
    def __init__(self, attempts):
        super().__init__("No registered worker accepted the workflow: " +
                         "; ".join(f"{name}: {reason}" for name, reason in attempts))
        self.attempts = attempts


class Ambiguous(OSError):
    def __init__(self, record):
        super().__init__(f"The submission to {record['worker']} may or may not have started. "
                         f"Run `ci remote status {record['id']}` to reconcile it before dispatching again.")
        self.record = record


def validate_grant(workflows, workflow_ref, max_runs, *, job_commits=()):
    workflows = sorted(set(workflows))
    if not 1 <= len(workflows) <= MAX_WORKFLOWS or not all(
            isinstance(name, str) and WORKFLOW.fullmatch(name) for name in workflows):
        raise ValueError("Grant one to 16 workflow filenames from .kazeni/workflows/")
    if (not isinstance(workflow_ref, str) or not REF.fullmatch(workflow_ref) or ".." in workflow_ref
            or workflow_ref.endswith((".", "/", ".lock")) or "//" in workflow_ref):
        raise ValueError("Choose a trusted local workflow ref such as refs/heads/main")
    if type(max_runs) is not int or not 1 <= max_runs <= MAX_RUNS:
        raise ValueError(f"Remote run limit must be 1–{MAX_RUNS}")
    if len(job_commits) > MAX_JOB_COMMITS or any(
            not isinstance(commit, str) or not COMMIT.fullmatch(commit) for commit in job_commits):
        raise ValueError(f"Grant up to {MAX_JOB_COMMITS} reviewed full commit SHAs for individual jobs")
    grant = dict(workflows=workflows, workflow_ref=workflow_ref, max_runs=max_runs)
    if job_commits:
        grant["job_commits"] = sorted(set(job_commits))
    return grant


# Worker side ---------------------------------------------------------------

def _engine(mission):
    return CI(mission.repo, image=mission.image, state_dir=mission.state_dir)


def _claims(engine):
    directory = engine.owner.tasks / "dispatch-in"
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _claim(engine, fingerprint, dispatch):
    return _claims(engine) / f"{fingerprint}-{dispatch}.json"


@contextmanager
def _serial(engine):
    """Serialise admission so concurrent submissions cannot exceed a grant's run limit."""
    with (_claims(engine) / "submit.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _read(path):
    return json.loads(path.read_bytes())


def _create(path, data):
    """Publish a complete claim only if none exists."""
    pending = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    pending.write_bytes(json.dumps(data).encode())
    try:
        os.link(pending, path)
    finally:
        pending.unlink()


def prune_abandoned(directory, fingerprint):
    """Bound one controller's tombstones. The caller holds the submission lock."""
    count = 0
    for path in directory.glob(f"{fingerprint}-*.json"):
        try:
            claim = _read(path)
            if claim["state"] == "abandoned":
                if time.time() - claim["created_at"] > ABANDONED_AGE:
                    path.unlink()
                else:
                    count += 1
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return count < MAX_ABANDONED


def _audit(engine, actor, op, target, result):
    event = dict(at=int(time.time()), actor=actor, op=op, target=target, result=result)
    with (engine.owner.tasks / "access.jsonl").open("ab") as stream:
        stream.write(json.dumps(event).encode() + b"\n")


def _run_view(run):
    jobs = {}
    for name, item in run["jobs"].items():
        job = {"state": item["state"]}
        if item.get("error"):
            job["error"] = str(item["error"])[:500]
        if item.get("artifacts"):
            job["artifacts"] = [{k: entry[k] for k in ("name", "size", "sha256")} for entry in item["artifacts"]]
        jobs[name] = job
    return dict(id=run["id"], state=run["state"], commit=run["commit"],
                workflow_commit=run["workflow_commit"], workflow_sha256=run["workflow_sha256"],
                name=run["workflow"]["name"], images=run.get("images", {}),
                dependencies=run.get("dependencies", {}), jobs=jobs,
                error=run.get("error"), created_at=run.get("created_at"), closed_at=run.get("closed_at"))


def _state(engine, path):
    """Return (claim, run) with a stopped coordinator recorded as failed."""
    claim = _read(path)
    if claim.get("run_id"):
        return claim, engine.status(claim["run_id"])
    if claim["state"] != "starting":
        return claim, None
    try:
        lock = path.with_suffix(".lock").open("rb")
    except FileNotFoundError:
        lock = None
    try:
        if lock is None or acquire(lock):
            claim = _read(path)
            if claim.get("run_id"):
                return claim, engine.status(claim["run_id"])
            if claim["state"] == "starting":
                claim.update(state="failed", error="Coordinator stopped before the run started")
                atomic(path, json.dumps(claim).encode())
    finally:
        if lock is not None:
            lock.close()
    return claim, None


def _view(engine, path):
    claim, run = _state(engine, path)
    state = run["state"] if run else claim["state"]
    reply = dict(ok=True, dispatch=claim["dispatch"], state=state, commit=claim["commit"],
                 workflow=claim["workflow"], workflow_commit=claim["workflow_commit"],
                 workflow_sha256=claim["workflow_sha256"])
    if "job" in claim:
        reply["job"] = claim["job"]
    if run:
        reply["run"] = _run_view(run)
    if claim.get("error"):
        reply["error"] = claim["error"]
    return reply


def _active(engine, fingerprint):
    count = 0
    for path in _claims(engine).glob(f"{fingerprint}-*.json"):
        try:
            claim, run = _state(engine, path)
        except (OSError, ValueError, LookupError):
            continue
        if (run["state"] == "running") if run else claim["state"] in ACTIVE:
            count += 1
    return count


def platforms(engine):
    available = []
    if engine.owner.image.is_file():
        available.append("linux-x64")
    try:
        engine._images({"probe": {"runs_on": "windows-x64"}})
        available.append("windows-x64")
    except ValueError:
        pass
    return available


def admission(engine, platform=None):
    """Return a refusal reason if the worker cannot start a VM now."""
    from . import scheduler
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "KVM is unavailable on this worker"
    base = engine.owner.tasks.parent
    try:
        reserve(base).close()
    except BlockingIOError:
        return "Worker admission slots are full"
    if platform:
        resources = scheduler.summary(base, windows=platform == "windows-x64")
        return None if resources["available"] else resources["reason"]
    resources = scheduler.summary(base)
    if resources["active"] >= resources["limit"]:
        return "All worker VM slots are busy"
    if resources["available_mib"] < scheduler.VM_MIB + scheduler.HEADROOM_MIB:
        return "Insufficient worker memory"
    return None


def spawn(engine, claim_name, lock):
    """Start a detached coordinator that inherits the claim lock."""
    coordinator(engine, lock, "dispatched", claim_name, "--image", str(engine.owner.image))


def coordinator(engine, lock, *args, environment=ENVIRONMENT):
    """Run a CI helper with the repository identity and an inherited owner lock."""
    owner = engine.owner
    cmd = [sys.executable, "-I", "-c",
           "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('kazeni',run_name='__main__')",
           str(ROOT), "--repo", str(owner.repo), "ci", "--state-dir", str(owner.tasks.parent),
           *args]
    env = {key: os.environ[key] for key in environment if key in os.environ}
    process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True,
                               pass_fds=(lock.fileno(),), env=dict(env, PATH=os.defpath), cwd=ROOT)
    threading.Thread(target=process.wait, daemon=True).start()


def _capacity(engine, grant, fingerprint):
    active = _active(engine, fingerprint)
    reason = "Remote run limit reached" if active >= grant["max_runs"] else admission(engine)
    return dict(ok=True, accepting=reason is None, reason=reason, platforms=platforms(engine),
                workflows=grant["workflows"], workflow_ref=grant["workflow_ref"],
                max_runs=grant["max_runs"], active=active)


def _validate_submission(request):
    commit, workflow, expected = (request[k] for k in ("commit", "workflow", "workflow_sha256"))
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise Refused("Invalid commit")
    if not isinstance(expected, str) or not DIGEST.fullmatch(expected):
        raise Refused("Invalid workflow digest")
    if not isinstance(workflow, str) or not WORKFLOW.fullmatch(workflow):
        raise Refused("Invalid workflow")
    if "job" in request:
        job = request["job"]
        if not isinstance(job, str) or not JOB.fullmatch(job):
            raise Refused("Invalid job")


def _permitted(grant, request):
    if "job" in request and request["commit"] not in grant.get("job_commits", []):
        raise Refused("Commit not granted for individual jobs")
    if grant.get("job_commits") and request["commit"] not in grant["job_commits"]:
        raise Refused("Commit not granted to this controller")
    if request["workflow"] not in grant["workflows"]:
        raise Refused("Workflow not granted to this controller")


def _trusted_plan(engine, grant, request):
    commit, workflow, expected = (request[k] for k in ("commit", "workflow", "workflow_sha256"))
    try:
        trusted = revision(engine.owner.repo, grant["workflow_ref"])
    except (ValueError, subprocess.SubprocessError):
        raise Refused("Trusted workflow revision unavailable on this worker") from None
    try:
        if revision(engine.owner.repo, commit) != commit:
            raise ValueError
    except (ValueError, subprocess.SubprocessError):
        raise Refused("Commit not available on this worker") from None
    try:
        manifest = plan(engine.owner.repo, commit, workflow, workflow_ref=trusted)
    except (ValueError, subprocess.SubprocessError):
        raise Refused("Workflow missing or invalid at the trusted revision") from None
    if manifest["workflow_sha256"] != expected:
        raise Refused("Workflow differs from the worker's trusted revision")
    if "manual" not in manifest["workflow"]["triggers"]:
        raise Refused("Workflow does not accept manual runs")
    if "job" in request:
        try:
            manifest = single_job(manifest, request["job"])
        except ValueError as exc:
            raise Refused(str(exc)) from None
        if manifest["workflow"]["jobs"][request["job"]].get("services"):
            raise Refused(f"Job {request['job']} uses service containers, which need a dispatch of the whole workflow")
        if manifest["workflow"]["jobs"][request["job"]].get("container"):
            raise Refused(f"Job {request['job']} runs in a container, which needs a dispatch of the whole workflow")
    return manifest


def _platform_ready(engine, jobs, *, individual):
    needed = {spec["runs_on"] for spec in jobs.values()}
    if needed - set(platforms(engine)):
        raise Refused("Required runner platform unavailable on this worker")
    if individual:
        from . import vm
        if not shutil.which("qemu-system-x86_64", path=os.defpath):
            raise Refused("QEMU is unavailable on this worker")
        try:
            vm.find_firmware()
            if "windows-x64" in needed:
                from . import windows
                windows.check_image(engine._images(jobs)["windows-x64"])
            elif not os.access(engine.owner.image, os.R_OK):
                raise ValueError("Linux runner image is unreadable")
        except ValueError as exc:
            raise Refused(str(exc)) from None
        except (OSError, subprocess.SubprocessError):
            raise Refused("Worker could not check the runner image") from None


def _ready(engine, grant, fingerprint, manifest, *, individual=False):
    jobs = manifest["workflow"]["jobs"]
    _platform_ready(engine, jobs, individual=individual)
    try:
        ci_containers.resolve(engine.owner.tasks, jobs)
    except ci_containers.Missing:
        raise Refused("This worker's owner has not approved every container image that the workflow uses") from None
    except (OSError, ValueError):
        raise Refused("This worker could not check its container images") from None
    if individual and _active(engine, fingerprint) >= grant["max_runs"]:
        raise Refused("Remote run limit reached", retryable=True)
    platform = next(iter(jobs.values()))["runs_on"]
    reason = admission(engine, platform) if individual else admission(engine)
    if reason:
        raise Refused(reason, retryable=individual)


def _job_capacity(engine, grant, fingerprint, request):
    _validate_submission(request)
    _permitted(grant, request)
    manifest = _trusted_plan(engine, grant, request)
    _ready(engine, grant, fingerprint, manifest, individual=True)
    return dict(ok=True, accepting=True)


def _submit(engine, grant, fingerprint, request):
    with _serial(engine):
        return _admit(engine, grant, fingerprint, request)


def _admit(engine, grant, fingerprint, request):
    _validate_submission(request)
    dispatch, commit, workflow, expected = (request[k] for k in FIELDS["ci_submit"])
    path = _claim(engine, fingerprint, dispatch)
    if path.exists():
        if "job" in request:
            _permitted(grant, request)
        return _existing(engine, path, request)
    _permitted(grant, request)
    if "job" not in request and _active(engine, fingerprint) >= grant["max_runs"]:
        raise Refused("Remote run limit reached")
    manifest = _trusted_plan(engine, grant, request)
    _ready(engine, grant, fingerprint, manifest, individual="job" in request)
    lock_path = path.with_suffix(".lock")
    lock = lock_path.open("ab")
    try:
        if not acquire(lock):
            raise Refused("Dispatch already in progress")
        claim = dict(dispatch=dispatch, origin=fingerprint, commit=commit, workflow=workflow,
                     workflow_ref=grant["workflow_ref"], workflow_commit=manifest["workflow_commit"],
                     workflow_sha256=expected, state="starting", created_at=time.time())
        if "job" in request:
            claim["job"] = request["job"]
        try:
            _create(path, claim)
        except FileExistsError:
            return _existing(engine, path, request)
        try:
            spawn(engine, path.name, lock)
        except (OSError, subprocess.SubprocessError):
            claim.update(state="failed", error="Worker could not start the coordinator")
            atomic(path, json.dumps(claim).encode())
            raise Refused("Worker could not start the coordinator") from None
    finally:
        lock.close()
    return dict(_view(engine, path), accepted=True)


def _existing(engine, path, request):
    claim = _read(path)
    if claim["state"] == "abandoned":
        raise Refused("Dispatch was abandoned by the controller")
    if any(claim.get(key) != request.get(key) for key in FIELDS["ci_job_capacity"]):
        raise Refused("Dispatch ID already used for a different workflow")
    return dict(_view(engine, path), accepted=True, duplicate=True)


def _known(engine, fingerprint, dispatch):
    path = _claim(engine, fingerprint, dispatch)
    if not path.exists():
        raise Refused("Unknown dispatch")
    return path


def _logs(engine, path, job, offset):
    if job is not None and not isinstance(job, str):
        raise Refused("Invalid job")
    if type(offset) is not int or not 0 <= offset <= 10_000_000:
        raise Refused("Invalid offset")
    claim, run = _state(engine, path)
    if not run:
        return dict(ok=True, state=claim["state"], entries=[], next_offset=None)
    if job is not None and job not in run["jobs"]:
        raise Refused("Unknown job")
    entries, size = [], 0
    for line in islice(engine.logs(run["id"], job), offset, None):
        line = line[:LOG_LINE_CHARS]
        length = len(line.encode("utf-8", "replace")) + 8
        if len(entries) >= LOG_LINES or size + length > LOG_BYTES:
            return dict(ok=True, state=run["state"], entries=entries, next_offset=offset + len(entries))
        entries.append(line)
        size += length
    return dict(ok=True, state=run["state"], entries=entries, next_offset=None)


def _artifact(engine, grant, path, job, name, *, check_only):
    if not isinstance(job, str) or not isinstance(name, str):
        raise Refused("Invalid artifact")
    claim, run = _state(engine, path)
    if not run:
        raise Refused("Run has not started")
    _permitted(grant, claim)
    if claim.get("job", job) != job:
        raise Refused("Unknown artifact")
    item = run["jobs"].get(job)
    entry = next((e for e in (item or {}).get("artifacts", []) if e["name"] == name), None)
    if entry is None:
        raise Refused("Unknown artifact")
    if type(entry["size"]) is int and entry["size"] > artifact_cache.ARTIFACT_BYTES:
        raise Refused(TOO_LARGE)
    if not artifact_cache.valid_key(entry["sha256"], entry["size"]):
        raise Refused("Unknown artifact")
    # Status retains the manifest even after the underlying artifact disappears.
    # Both replies require the live source to pass the normal artifact check.
    try:
        data = engine.artifact(run["id"], job, name)
    except ValueError as exc:
        raise Refused(str(exc)) from None
    reply = dict(ok=True, name=name, size=len(data), sha256=entry["sha256"])
    if not check_only:
        reply["data"] = base64.b64encode(data).decode("ascii")
    return reply


def handle(mission, request, entry, fingerprint):
    """Serve one inbound CI request from an authenticated peer registration."""
    # Refusals before a claim exists are definite, so the controller may route elsewhere.
    grant = entry.get("ci")
    if not grant or not FINGERPRINT.fullmatch(fingerprint):
        return dict(ok=False, refused=True, error="Permission denied")
    op = request.get("op")
    if not isinstance(op, str) or op not in FIELDS:
        return dict(ok=False, refused=True, error="Invalid request")
    fields = {"op", *FIELDS[op]}
    if "controller" in request or op in BOUND_CONTROLLER:
        fields.add("controller")
        if request.get("controller") != fingerprint:
            return dict(ok=False, refused=True, error="Controller certificate changed")
    if set(request) != fields or (
            "dispatch" in request and not (isinstance(request["dispatch"], str)
                                           and DISPATCH_ID.fullmatch(request["dispatch"]))):
        return dict(ok=False, refused=True, error="Invalid request")
    actor, dispatch = "peer:" + fingerprint, request.get("dispatch")
    try:
        engine = _engine(mission)
        if op == "ci_capacity":
            return _capacity(engine, grant, fingerprint)
        if op == "ci_job_capacity":
            return _job_capacity(engine, grant, fingerprint, request)
        if op in ("ci_submit", "ci_submit_job"):
            try:
                reply = _submit(engine, grant, fingerprint, request)
            except Refused:
                _audit(engine, actor, op, dispatch, "refused")
                raise
            _audit(engine, actor, op, dispatch, "accepted")
            return reply
        if op == "ci_abandon":
            path = _claim(engine, fingerprint, dispatch)
            with _serial(engine):
                if not path.exists():
                    if not prune_abandoned(_claims(engine), fingerprint):
                        raise Refused("Too many abandoned dispatches. Try again later", retryable=True)
                    with suppress(FileExistsError):
                        _create(path, dict(dispatch=dispatch, origin=fingerprint, commit=None, workflow=None,
                                           workflow_ref=None, workflow_commit=None, workflow_sha256=None,
                                           state="abandoned", created_at=time.time()))
            return _view(engine, path)
        if op == "ci_status":
            path = _claim(engine, fingerprint, dispatch)
            return _view(engine, path) if path.exists() else dict(ok=True, dispatch=dispatch, state="absent")
        path = _known(engine, fingerprint, dispatch)
        if op == "ci_logs":
            return _logs(engine, path, request["job"], request["offset"])
        if op in ("ci_artifact", "ci_artifact_check"):
            return _artifact(engine, grant, path, request["job"], request["name"],
                             check_only=op == "ci_artifact_check")
        # ci_cancel
        claim, run = _state(engine, path)
        if run and run["state"] == "running":
            engine.cancel(run["id"])
        elif claim["state"] == "starting":
            path.with_suffix(".cancel").touch()
        _audit(engine, actor, op, dispatch, "requested")
        return _view(engine, path)
    except Refused as exc:
        reply = dict(ok=False, refused=True, error=exc.reason)
        if exc.retryable:
            reply["retryable"] = True
        return reply


def run_dispatched(engine, claim_name):
    """Coordinator body for an accepted claim. Holds the inherited claim lock."""
    if not CLAIM.fullmatch(claim_name):
        raise ValueError("Invalid dispatch claim")
    path = _claims(engine) / claim_name
    claim = _read(path)
    if claim["state"] != "starting" or claim.get("run_id"):
        raise ValueError("Dispatch is not waiting to start")
    cancel = path.with_suffix(".cancel")

    def stopped():
        return cancel.exists()

    def notify(run):
        if not claim.get("run_id"):
            claim.update(run_id=run["id"], state="running")
            atomic(path, json.dumps(claim).encode())

    if stopped():
        claim.update(state="cancelled", error="Cancelled before start")
        atomic(path, json.dumps(claim).encode())
        return 1
    try:
        manifest = plan(engine.owner.repo, claim["commit"], claim["workflow"],
                        workflow_ref=claim["workflow_commit"])
        if (manifest["commit"], manifest["workflow_sha256"]) != (claim["commit"], claim["workflow_sha256"]):
            raise ValueError("Workflow changed before start")
        origin = dict(kind="peer", fingerprint=claim["origin"], dispatch=claim["dispatch"])
        if "job" in claim:
            manifest = single_job(manifest, claim["job"])
            origin["job"] = claim["job"]
        result = engine.run(manifest, started=notify, notify=notify, cancelled=stopped, origin=origin)
    except Exception as exc:
        if not claim.get("run_id"):
            message = str(exc)[:300] if isinstance(exc, ValueError) else "Worker could not prepare the run"
            claim.update(state="failed", error=message)
            atomic(path, json.dumps(claim).encode())
            return 1
        raise
    return 0 if result["state"] == "success" else 1


# Controller side -----------------------------------------------------------

def peer_owner(engine):
    """The peer registry belongs to the same private project state as CI."""
    return SimpleNamespace(_owner=engine.owner, repo=engine.owner.repo)


def _records(engine):
    directory = engine.owner.tasks / "dispatch-out"
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _record_path(engine, dispatch):
    if not isinstance(dispatch, str) or not DISPATCH_ID.fullmatch(dispatch):
        raise ValueError("Invalid dispatch ID")
    return _records(engine) / f"{dispatch}.json"


def _save(engine, record):
    atomic(_record_path(engine, record["id"]), json.dumps(record).encode())
    return record


def load(engine, dispatch):
    path = _record_path(engine, dispatch)
    try:
        return _read(path)
    except FileNotFoundError:
        raise LookupError("Unknown dispatch") from None


def records(engine):
    return sorted((_read(p) for p in _records(engine).glob("*.json")),
                  key=lambda r: r["created_at"], reverse=True)


def _reason(reply):
    error = reply.get("error") if isinstance(reply, dict) else None
    return _clean(error, 200) if isinstance(error, str) else "Worker refused the request"


def _clean(text, limit):
    """Worker text reaches the owner's terminal, so drop its control characters."""
    return "".join(c for c in text[:limit] if c.isprintable() or c == "\t")


def checked_run(reply):
    """The run a worker reported, or OSError when it is malformed or oversized."""
    run = reply.get("run")
    if run is None:
        return None
    jobs = run.get("jobs", {}) if isinstance(run, dict) else None
    if (not isinstance(jobs, dict) or len(json.dumps(run)) > RUN_BYTES
            or any(not isinstance(run.get(key, {}), dict) for key in ("images", "dependencies"))):
        raise OSError("Worker returned an invalid run")
    for job in jobs.values():
        if not isinstance(job, dict) or not isinstance(job.get("state"), str):
            raise OSError("Worker returned an invalid job")
        artifacts = job.get("artifacts", [])
        if not isinstance(artifacts, list) or any(
                not isinstance(entry, dict) or not isinstance(entry.get("name"), str) for entry in artifacts):
            raise OSError("Worker returned invalid artifacts")
        if job.get("error"):
            job["error"] = _clean(str(job["error"]), 500)
    return run


def checked_error(reply):
    return _clean(str(reply["error"]), 500) if reply.get("error") else None


def dispatch(engine, manifest, workers, *, call=None):
    """Submit to the first worker, in the given order, that definitely accepts."""
    call = call or peers.call
    owner = peer_owner(engine)
    if not workers:
        raise ValueError("Name at least one registered worker")
    if "manual" not in manifest["workflow"]["triggers"]:
        raise ValueError("Workflow does not accept manual runs")
    needed = {spec["runs_on"] for spec in manifest["workflow"]["jobs"].values()}
    attempts = []
    for name in dict.fromkeys(workers):
        try:
            pin = peers.fingerprint(owner, name)
        except LookupError:
            attempts.append((name, "not a registered worker"))
            continue
        try:
            capacity = call(owner, name, {"op": "ci_capacity"}, expected_fingerprint=pin)
        except OSError:
            attempts.append((name, "unreachable"))
            continue
        if not capacity.get("ok"):
            attempts.append((name, _reason(capacity)))
            continue
        if not capacity.get("accepting"):
            attempts.append((name, str(capacity.get("reason"))[:200]))
            continue
        if needed - set(capacity.get("platforms", [])):
            attempts.append((name, "missing " + ", ".join(sorted(needed - set(capacity["platforms"])))))
            continue
        if manifest["filename"] not in capacity.get("workflows", []):
            attempts.append((name, "workflow not granted"))
            continue
        record = dict(id=secrets.token_hex(16), worker=name, fingerprint=pin, commit=manifest["commit"],
                      workflow=manifest["filename"], workflow_sha256=manifest["workflow_sha256"],
                      local_workflow_commit=manifest["workflow_commit"],
                      platforms=sorted(needed), created_at=time.time(), state="submitting")
        _save(engine, record)  # persisted first so an uncertain outcome is never lost
        request = dict(op="ci_submit", dispatch=record["id"], commit=record["commit"],
                       workflow=record["workflow"], workflow_sha256=record["workflow_sha256"])
        try:
            reply = call(owner, name, request, expected_fingerprint=pin)
        except OSError:
            raise Ambiguous(_save(engine, dict(record, state="unknown"))) from None
        if reply.get("ok") and reply.get("accepted"):
            record.update(state=reply["state"], workflow_commit=reply.get("workflow_commit"),
                          error=checked_error(reply), checked_at=time.time())
            try:
                _confirm(record, reply)
                record["run"] = checked_run(reply)
            except OSError:
                raise Ambiguous(_save(engine, dict(record, state="unknown", run=None))) from None
            return _save(engine, record)
        if reply.get("refused"):
            _record_path(engine, record["id"]).unlink()
            attempts.append((name, _reason(reply)))
            continue
        # Any other failure happened after the worker read the request.
        raise Ambiguous(_save(engine, dict(record, state="unknown")))
    raise NoWorker(attempts)


def _remote(engine, record, request, call=None, *, allow_unsupported=False):
    call = call or peers.call
    message = dict(request, dispatch=record["id"])
    if "controller" in record:
        message["controller"] = record["controller"]
    reply = call(peer_owner(engine), record["worker"], message,
                 expected_fingerprint=record["fingerprint"])
    if allow_unsupported and reply == dict(ok=False, refused=True, error="Invalid request"):
        return None
    if not reply.get("ok"):
        raise PermissionError(f"{record['worker']}: {_reason(reply)}")
    return reply


def _confirm(record, reply):
    """Reject a reply about another dispatch or commit, or with an unknown state."""
    if (reply.get("dispatch") != record["id"] or not isinstance(reply.get("state"), str)
            or reply["state"] not in ACTIVE | DONE | {"absent"}
            or reply["state"] not in ("absent", "abandoned", "not-started")
            and reply.get("commit") != record["commit"]):
        raise OSError(f"{record['worker']} returned a mismatched dispatch status")


def status(engine, dispatch_id, *, call=None):
    record = load(engine, dispatch_id)
    if record["state"] in DONE and "checked_at" in record:
        return record
    reply = _remote(engine, record, {"op": "ci_status"}, call)
    _confirm(record, reply)
    if reply["state"] == "absent" and record["state"] in ("unknown", "submitting"):
        # Tombstone the ID so a delayed submission can never start afterwards.
        reply = _remote(engine, record, {"op": "ci_abandon"}, call)
        _confirm(record, reply)
        if reply["state"] == "abandoned":
            reply = dict(reply, state="not-started")
    if reply["state"] == "absent":
        raise LookupError(f"{record['worker']} has no record of this dispatch")
    record.update(state=reply["state"], run=checked_run(reply), error=checked_error(reply),
                  workflow_commit=reply.get("workflow_commit") or record.get("workflow_commit"),
                  checked_at=time.time())
    return _save(engine, record)


def cancel(engine, dispatch_id, *, call=None):
    record = load(engine, dispatch_id)
    reply = _remote(engine, record, {"op": "ci_cancel"}, call)
    _confirm(record, reply)
    record.update(state=reply["state"], run=checked_run(reply), checked_at=time.time())
    return _save(engine, record)


def logs(engine, dispatch_id, job=None, *, call=None):
    yield from worker_logs(engine, load(engine, dispatch_id), job, call=call)


def worker_logs(engine, record, job, *, call=None):
    offset = total = 0
    while offset is not None:
        reply = _remote(engine, record, {"op": "ci_logs", "job": job, "offset": offset}, call)
        entries, following = reply.get("entries"), reply.get("next_offset")
        if not isinstance(entries, list) or not all(isinstance(line, str) for line in entries):
            raise ValueError("Worker returned an invalid log page")
        for line in entries:
            line = _clean(line, LOG_LINE_CHARS)
            total += len(line) + 1
            if total > LOG_TOTAL_CHARS:
                raise ValueError("Worker log exceeds the display limit")
            yield line
        if following is not None and (type(following) is not int or not entries
                                      or following != offset + len(entries)):
            raise ValueError("Worker log pagination did not advance")
        offset = following


def artifact(engine, dispatch_id, job, name, *, call=None):
    record = status(engine, dispatch_id, call=call)
    expected = next((e for e in ((record.get("run") or {}).get("jobs", {}).get(job) or {}).get("artifacts", [])
                     if e["name"] == name), None)
    return worker_artifact(engine, record, job, name, expected, call=call)


def worker_artifact(engine, record, job, name, expected, *, call=None):
    if expected is None:
        raise ValueError("Unknown artifact")
    digest, size = expected.get("sha256"), expected.get("size")
    if type(size) is int and size > artifact_cache.ARTIFACT_BYTES:
        raise ValueError(TOO_LARGE)
    if not artifact_cache.valid_key(digest, size):
        raise ValueError("Invalid artifact metadata")
    request = dict(job=job, name=name)
    cached = False
    with suppress(OSError):
        cached = artifact_cache.contains(engine, digest, size)
    if cached:
        # A local copy cannot confer permission to fetch any claim or job.
        reply = _remote(engine, record, dict(request, op="ci_artifact_check"), call, allow_unsupported=True)
        if reply is not None:
            if (not artifact_cache.valid_key(reply.get("sha256"), reply.get("size"))
                    or (reply.get("name"), reply["sha256"], reply["size"]) != (name, digest, size)):
                raise ValueError("Artifact metadata changed on the worker")
            with suppress(OSError):
                data = artifact_cache.load(engine, digest, size)
                if data is not None:
                    return data
    reply = _remote(engine, record, dict(request, op="ci_artifact"), call)
    data = base64.b64decode(reply["data"], validate=True)
    if not artifact_cache.matches(data, digest, size):
        raise ValueError("Artifact integrity check failed")
    with suppress(OSError):
        artifact_cache.store(engine, digest, size, data)
    return data


def wait(engine, dispatch_id, *, interval=2.0, call=None):
    while True:
        record = status(engine, dispatch_id, call=call)
        if record["state"] in DONE:
            return record
        time.sleep(interval)
