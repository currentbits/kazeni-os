"""Owner-local, commit-pinned CI. Only the detached VM workers evaluate steps."""
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import time

from . import ci_cache, ci_containers, ci_deps, ci_job_container, ci_values, guest_image, job_inputs
from .controller import Controller, IMAGE, TASK_ID, acquire, git_env, read, record, reserve

TERMINAL = {"success", "failed", "expired", "skipped", "cancelled"}
DEFAULT_WORKFLOW = "verify.yml"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], env=git_env(), timeout=12,
                                   stderr=subprocess.DEVNULL)


def revision(repo, ref):
    try:
        commit = git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError("Commit unavailable in the local repository") from exc
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
        raise ValueError("Expected a single commit")
    return commit


def workflow_blob(repo, source, directory, filename):
    from .workflow import MAX_WORKFLOW_BYTES
    if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,100}\.ya?ml", filename):
        raise ValueError(f"Choose a workflow filename in {directory}/")
    path = directory + "/" + filename
    entry = git(repo, "ls-tree", "-z", source, "--", path)
    if not entry.startswith((b"100644 blob ", b"100755 blob ")):
        raise ValueError(f"No regular file at {path} in the workflow revision")
    oid = entry.split(b"\t")[0].split()[2].decode("ascii")
    if int(git(repo, "cat-file", "-s", oid)) > MAX_WORKFLOW_BYTES:
        raise ValueError("Workflow exceeds size limit")
    return git(repo, "cat-file", "blob", oid)


def plan(repo, ref="HEAD", filename=DEFAULT_WORKFLOW, *, workflow_ref=None):
    try:
        from . import workflow
    except ModuleNotFoundError as exc:
        if exc.name != "yaml":
            raise
        raise ValueError("CI planning needs PyYAML. Run make mission-setup and use out/mission-venv/bin/python.") from exc
    commit = revision(repo, ref)
    source = revision(repo, workflow_ref) if workflow_ref is not None else commit
    raw = workflow_blob(repo, source, ".kazeni/workflows", filename)
    return dict(commit=commit, workflow_commit=source, filename=filename,
                workflow_sha256=hashlib.sha256(raw).hexdigest(), workflow=workflow.parse(raw))


def single_job(manifest, name, values=None):
    """Use a trusted expanded job after its controller has checked its prerequisites.

    values holds what the job may read from those prerequisites. Without it, a job that has a
    condition or exchanges values with other jobs is refused.
    """
    workflow = manifest["workflow"]
    if name not in workflow["jobs"]:
        raise ValueError("Unknown job in the trusted workflow")
    job = workflow["jobs"][name]
    if job.get("inputs"):
        raise ValueError(f"Job {name} uses artifacts from other jobs, so it cannot run on its own")
    if values is None and (used := ci_values.shared(job)):
        raise ValueError(f"Job {name} {used}, so it cannot run on its own")
    job = dict({key: value for key, value in job.items() if key not in ("if", "need_groups")}, needs=[])
    if values:
        job["values"] = values
    return dict(manifest, workflow=dict(workflow, jobs={name: job}))


def step_result(step):
    """Describe a recorded step outcome for logs and result views."""
    if step.get("skipped"):
        return "skipped"
    code = step.get("exit_code")
    result = "exit pending" if code is None else f"exit {code}"
    if step.get("timed_out"):
        result = f"timed out, {result}"
    return result + ", continued" if step.get("continued") else result


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def image_identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class CI:
    def __init__(self, repo, *, image=IMAGE, state_dir=None):
        self.owner = Controller(repo, image=image, state_dir=state_dir)
        self.runs = self.owner.tasks / "runs"
        self.runs.mkdir(mode=0o700, exist_ok=True)

    def directory(self, run_id):
        if not TASK_ID.fullmatch(run_id):
            raise ValueError("Invalid run ID")
        path = self.runs / run_id
        if not (path / "status.json").is_file():
            raise LookupError("Unknown CI run")
        return path

    def _refresh(self, run, cancel=False):
        for name, item in run["jobs"].items():
            if item["state"] in TERMINAL:
                continue
            key = item.get("task_id")
            if not key:
                if cancel:
                    item.update(state="cancelled")
                continue
            try:
                status = self.owner.status(key)
            except LookupError:
                item.update(state="failed", error="Worker launch interrupted")
                continue
            if (status.get("ci_run"), status.get("ci_job"), status["commit"]) != (run["id"], name, run["commit"]):
                raise ValueError("Mismatched CI task")
            if cancel and status["state"] not in ("cleaning", "closed"):
                status = self.owner.cancel(key)
            item.update(state=status["outcome"] if status["state"] == "closed" else status["state"])
            for field in ("waiting", "error", "runner", "steps", "artifacts", "inputs", "services", "container", "cleanup",
                          "started_at", "closed_at", "cache", "outputs"):
                if field in status:
                    item[field] = status[field]
            if item.get("cache") and item["state"] in TERMINAL:
                item["cache"] = ci_cache.settle(item["cache"], item["state"])

    def status(self, run_id):
        path = self.directory(run_id)
        run = read(path)
        if run["state"] == "running":
            with (path / "owner").open("rb") as lock:
                if acquire(lock):
                    run = read(path)
                    if run["state"] == "running":
                        self._refresh(run, cancel=True)
                        if all(j["state"] in TERMINAL for j in run["jobs"].values()):
                            record(path, run, state="failed", error="CI coordinator interrupted",
                                   closed_at=time.time())
        return run

    def cancel(self, run_id):
        run = self.status(run_id)
        if run["state"] == "running":
            (self.directory(run_id) / "cancel").touch()
        return run

    def list(self):
        return sorted((self.status(p.parent.name) for p in self.runs.glob("*/status.json")),
                      key=lambda x: x["created_at"], reverse=True)

    def _step_log(self, item, index, step):
        path = self.owner.path(item["task_id"]) / f"step-{index}.log"
        try:
            return path.read_text().splitlines()
        except (FileNotFoundError, IsADirectoryError):
            if item["state"] in TERMINAL and ("finished_at" in step or "log_bytes" in step):
                return ["[Step output file is unavailable]"]
            return []

    def _service_logs(self, item):
        """Service logs are kept only for a failed job. A job can also end before a service is ready."""
        if item["state"] not in TERMINAL:  # Clients save how many lines they have read.
            return
        for index, service in enumerate(item.get("services", [])):
            if "log_bytes" not in service and service["state"] != "waiting":
                continue
            yield f"--- Service {service['name']} ({service['state']}) ---"
            if "log_bytes" not in service:
                continue
            try:
                yield from (self.owner.path(item["task_id"]) / f"service-{index}.log").read_text().splitlines()
            except FileNotFoundError:
                yield "[Service output file is unavailable]"

    def logs(self, run_id, job=None):
        run = self.status(run_id)
        if job is not None and job not in run["jobs"]:
            raise ValueError("Unknown job")
        for name, item in run["jobs"].items():
            if job is not None and job != name:
                continue
            yield f"=== {name} [{item['state']}] ==="
            if item.get("reused_from"):
                yield f"Reused from run {item['reused_from']}"
            yield from map(ci_cache.describe, item.get("cache", []))
            if item.get("container"):
                yield ci_job_container.describe(item["container"])
            for index, step in enumerate(item.get("steps", [])):
                yield f"--- {step['name']} ({step_result(step)}) ---"
                yield from self._step_log(item, index, step)
            yield from self._service_logs(item)
            yield from ci_values.describe(item.get("outputs"))
            if item.get("error"):
                yield item["error"]

    def follow(self, run_id, job=None):
        cursors, closed = {}, set()
        while True:
            run = self.status(run_id)
            if job is not None and job not in run["jobs"]:
                raise ValueError("Unknown job")
            for name, item in run["jobs"].items():
                if (job is not None and name != job) or name in closed:
                    continue
                for index, step in enumerate(item.get("steps", [])):
                    key = (name, index)
                    if key not in cursors:
                        yield f"[{name}] {step['name']}"
                        cursors[key] = 0
                    lines = self._step_log(item, index, step)
                    for line in lines[cursors[key]:]:
                        yield f"[{name}] {line}"
                    cursors[key] = len(lines)
                    outcome = any(step.get(field) for field in ("skipped", "timed_out", "continued"))
                    if outcome and (key, "outcome") not in cursors:
                        cursors[key, "outcome"] = True
                        yield f"[{name}] {step['name']} ({step_result(step)})"
                if item["state"] in TERMINAL:
                    closed.add(name)
                    for line in self._service_logs(item):
                        yield f"[{name}] {line}"
                    yield from (f"[{name}] {ci_cache.describe(cache)}" for cache in item.get("cache", []))
                    yield from (f"[{name}] {line}" for line in ci_values.describe(item.get("outputs")))
                    yield f"[{name}] {item['state']} {item.get('error') or ''}".rstrip()
            if run["state"] != "running":
                return
            time.sleep(.35)

    def artifact(self, run_id, job, name):
        item = self.status(run_id)["jobs"].get(job)
        if not item or item["state"] != "success":
            raise ValueError("Choose a successful job")
        entry, path = job_inputs.locate(self.owner, item, name)
        data = io.BytesIO()
        try:
            with job_inputs.opened(path) as stream:
                job_inputs.verify(stream, entry["size"], entry["sha256"], data)
        except FileNotFoundError as exc:
            raise ValueError("The artifact file is unavailable. Its hash and size remain in run history.") from exc
        return data.getvalue()

    def _dispatch(self, path, run, images, patch=None):
        for name, spec in run["workflow"]["jobs"].items():
            item = run["jobs"][name]
            if item["state"] != "pending" or (path / "cancel").exists():
                continue
            if any(run["jobs"][key]["state"] not in TERMINAL for key in spec["needs"]):
                continue
            if "ready_at" not in item:
                try:
                    reason = ci_values.refusal(run, name)
                except ValueError as exc:
                    item.update(state="failed", error=str(exc)[:300])
                    continue
                if reason:
                    item.update(state="skipped", error=reason)
                    continue
            item.setdefault("ready_at", time.time())
            expires = item["ready_at"] + spec["timeout_minutes"] * 60
            if time.time() >= expires:
                item.update(state="expired", error="Timed out waiting for admission")
                continue
            try:
                slot = reserve(self.owner.tasks.parent)
            except BlockingIOError:
                item.update(waiting="Waiting for a free task slot")
                continue
            with slot:
                image, identity = images[spec["runs_on"]]
                if image_identity(image) != identity:
                    raise ValueError("Runner image changed during this workflow")
                try:
                    inputs = job_inputs.resolve(self.owner, run, spec)
                except ValueError as exc:
                    item.update(state="failed", error=str(exc)[:300], waiting=None)
                    continue
                task_id = secrets.token_hex(12)
                item.update(task_id=task_id, state="queued", waiting=None)
                record(path, run)
                deps = {key: run["dependencies"][key] for key in spec.get("dependencies", [])}
                if environment := {**run["workflow"].get("env", {}), **spec.get("env", {})}:
                    spec = dict(spec, env=environment)
                if values := spec.get("values") or ci_values.needed(run, spec):
                    spec = dict(spec, values=values)
                config = dict(run=run["id"], job=name, spec=spec, image=image,
                              image_identity=identity, dependencies=deps)
                if inputs:
                    config["inputs"] = inputs
                if names := ci_containers.wanted({name: spec}):
                    config["containers"] = {key: run["containers"][key] for key in names}
                options = {}
                if patch is not None:
                    config["patch_sha256"] = run["origin"]["patch_sha256"]
                    options["restore"] = patch
                with ci_cache.selected(self.owner, run, name) as caches:
                    if caches:
                        config["cache"] = caches
                    self.owner._start(run["commit"], slot, task_id=task_id, expires_at=expires, ci=config, **options)

    def _images(self, jobs):
        platforms = {spec["runs_on"] for spec in jobs.values()}
        if not platforms or platforms - {"linux-x64", "windows-x64"}:
            raise ValueError("No matching runner platform")
        paths = {}
        if "windows-x64" in platforms:
            from . import windows_images
            paths["windows-x64"] = windows_images.select(self.owner.tasks.parent, self.owner.repo)
        if "linux-x64" in platforms:
            paths["linux-x64"] = self.owner.image
        return paths

    @contextmanager
    def _outputs_kept(self):
        """Hold off retention and image removal until a run that uses older files is recorded."""
        fd = os.open(self.owner.tasks, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)

    def _reuse(self, manifest, previous, images, dependencies, containers):
        """Return the successful jobs of a previous run, or refuse if anything they depend on differs."""
        if previous["state"] == "running":
            raise ValueError("Run is still active")
        for field in ("commit", "workflow_commit", "workflow_sha256", "workflow"):
            if manifest[field] != previous.get(field):
                raise ValueError("The commit or workflow differs from that run. Start a new run instead.")
        if previous.get("dependencies", {}) != dependencies:
            raise ValueError("Dependency pins changed. Review a new run instead.")
        if {key: previous.get("images", {}).get(key) for key in images} != images:
            raise ValueError("The runner image changed since that run. Start a new run instead.")
        if {key: previous.get("containers", {}).get(key) for key in containers} != containers:
            raise ValueError("A container image changed since that run. Start a new run instead.")
        failed, again = ci_values.repeated(previous)
        if not failed:
            raise ValueError(("Every job in that run succeeded" if previous["state"] == "success" else
                              "No job in that run failed") + ", so there is nothing to retry.")
        reused = {}
        for name, item in previous["jobs"].items():
            if name in again:
                continue
            for artifact in item.get("artifacts", []):
                try:
                    job_inputs.check(self.owner, item, artifact["name"])
                except ValueError as exc:
                    raise ValueError(f"Cannot reuse job {name}, artifact {artifact['name']}: {exc} "
                                     "Start a new run or retry every job.") from exc
            reused[name] = dict(item, reused_from=item.get("reused_from") or previous["id"])
        return reused

    def run(self, manifest, *, event=None, notify=None, retry_of=None, cancelled=None, origin=None, started=None,
            failed_only=False):
        previous_run = self.status(retry_of) if retry_of else None
        if failed_only and previous_run is None:
            raise ValueError("Choose a run whose failed jobs to retry")
        previous_origin = (previous_run or {}).get("origin") or {}
        if previous_origin.get("kind") == "objective":
            raise ValueError("An objective check requires the original reviewed team export.")
        if previous_origin.get("kind") == "repair-verification":
            raise ValueError("Repair verification requires a reviewed repair launch.")
        trigger = event["event"] if event else "manual"
        if trigger not in manifest["workflow"]["triggers"]:
            raise ValueError(f"Workflow does not accept {trigger} events")
        if event and event["commit"] != manifest["commit"]:
            raise ValueError("Event commit mismatch")
        if previous_origin.get("kind") == "peer" and "job" in previous_origin:
            manifest = single_job(manifest, previous_origin["job"])
            origin = previous_origin
        return self._run(manifest, event=event, notify=notify, previous_run=previous_run,
                         cancelled=cancelled, origin=origin, started=started, failed_only=failed_only)

    def _run(self, manifest, *, event=None, notify=None, previous_run=None, cancelled=None, origin=None,
             started=None, patch=None, failed_only=False):
        jobs = manifest["workflow"]["jobs"]
        # A platform whose jobs are all reused starts no guest, so it needs no usable image.
        again = jobs
        if failed_only:
            repeated = ci_values.repeated(previous_run)[1]
            again = {name: spec for name, spec in jobs.items() if name in repeated or name not in previous_run["jobs"]}
        ci_containers.resolve(self.owner.tasks, again)  # Refuse before the slower checks.
        paths = self._images(again or jobs)
        if "windows-x64" in paths:
            from . import windows, windows_images
            windows.check_image(paths["windows-x64"])
        if self.owner.prepare(manifest["commit"], image=next(iter(paths.values()))) != manifest["commit"]:
            raise ValueError("Commit changed")
        if "linux-x64" in paths:
            guest_image.check(paths["linux-x64"])
        images = {key: (image, image_identity(image)) for key, image in paths.items()}
        hashes = {key: windows_images.digest(self.owner.tasks.parent, path) if key == "windows-x64" else digest(path)
                  for key, path in paths.items()}
        dependencies = ci_deps.prepare(self.owner, jobs)
        if previous_run and previous_run.get("dependencies", {}) != dependencies:
            raise ValueError("Dependency pins changed. Review a new run instead.")
        caches = ci_cache.requests(self.owner, manifest, again, patch)
        run_id = secrets.token_hex(12)
        path = self.runs / run_id
        with self._outputs_kept() if failed_only or ci_containers.wanted(again) else nullcontext():
            containers = ci_containers.resolve(self.owner.tasks, again)
            reused = self._reuse(manifest, previous_run, hashes, dependencies, containers) if failed_only else {}
            if failed_only:
                hashes = {**previous_run["images"], **hashes}
                containers = {**previous_run.get("containers", {}), **containers}
            path.mkdir(mode=0o700)
            run = dict(**manifest, id=run_id, state="running", created_at=time.time(), event=event,
                       image_sha256=next(iter(hashes.values())) if len(hashes) == 1 else None,
                       images=hashes, dependencies=dependencies,
                       retry_of=previous_run["id"] if previous_run else None,
                       jobs={name: reused.get(name, dict(state="pending")) for name in manifest["workflow"]["jobs"]})
            if any(spec.get("cache") for spec in jobs.values()):  # Later retries follow this decision.
                run["cache"] = ci_cache.policy(event, origin, previous_run)
            for name, items in caches.items():
                run["jobs"][name]["cache"] = items
            if origin is not None:
                run["origin"] = origin  # for example a registered peer's dispatch
            if containers:
                run["containers"] = containers
            lock = (path / "owner").open("xb")
            if not acquire(lock):
                raise RuntimeError("Unable to lock new CI run")
            record(path, run)
        with lock:
            previous = None
            try:
                if started:
                    started(run)
                while True:
                    stop = (path / "cancel").exists() or (cancelled is not None and cancelled())
                    self._refresh(run, cancel=stop)
                    if not stop:
                        self._dispatch(path, run, images, patch)
                    states = {job["state"] for job in run["jobs"].values()}
                    if states <= TERMINAL:
                        passed = "success" in states and states <= {"success", "skipped"}
                        run.update(state="cancelled" if stop else "success" if passed else "failed",
                                   closed_at=time.time())
                        if states == {"skipped"} and not stop:
                            run["error"] = "Every job was skipped, so this run checked nothing"
                    current = json.dumps(run)
                    if previous != current:
                        record(path, run)
                        previous = current
                        if notify:
                            notify(run)
                    if run["state"] != "running":
                        return run
                    time.sleep(.25)
            except BaseException:
                (path / "cancel").touch()
                self._refresh(run, cancel=True)
                record(path, run)
                raise
