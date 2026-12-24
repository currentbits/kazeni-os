"""Verify an owner-authorized repair with the original local CI job."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from . import ci, ci_containers, ci_values, repair_launch, windows_images
from .ci_diagnostics import FAILURE_STATES
from .controller import acquire, atomic, git_env, read

PATCH_LIMIT = 512 * 1024
RESULT = "repair-verification.json"
_COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
_SHA256 = re.compile(r"[a-f0-9]{64}")


def eligible(owner, source, commit):
    """Rebuild the selected job from the recorded, committed workflow."""
    run = repair_launch.verify(owner, source, commit)
    if run.get("origin") is not None or run.get("state") != "failed":
        raise ValueError("Verification requires an original, completed local CI failure.")
    workflow_commit = run.get("workflow_commit")
    filename = run.get("filename")
    fingerprint = run.get("workflow_sha256")
    if (not isinstance(workflow_commit, str) or not _COMMIT.fullmatch(workflow_commit)
            or not isinstance(filename, str)
            or not isinstance(fingerprint, str) or not _SHA256.fullmatch(fingerprint)):
        raise ValueError("The original workflow and its digest are required for verification.")
    manifest = ci.plan(owner.repo, commit, filename, workflow_ref=workflow_commit)
    if (manifest["commit"] != commit or manifest["workflow_commit"] != workflow_commit
            or manifest["workflow_sha256"] != fingerprint or manifest["workflow"] != run.get("workflow")):
        raise ValueError("The committed workflow does not match the saved CI plan.")
    name = source["job"]
    job = manifest["workflow"]["jobs"].get(name)
    if not job or job["runs_on"] not in ("linux-x64", "windows-x64"):
        raise ValueError("Verification requires a local Linux or Windows CI job.")
    if (job.get("dependencies") or run.get("secrets") or run["jobs"][name].get("secrets")
            or run["jobs"][name].get("dependencies")):
        raise ValueError("Verification cannot use secret or private dependency inputs.")
    for key in job["needs"]:
        requirement = run["jobs"].get(key)
        if not isinstance(requirement, dict) or requirement.get("state") != "success":
            raise ValueError("Verification requires the original job prerequisites to have succeeded.")
    windows_images.require(owner.tasks.parent, owner.repo, {name: job})
    ci_containers.resolve(owner.tasks, {name: job})
    return ci.single_job(manifest, name, ci_values.needed(run, job))


def read_patch(path):
    """Read a single bounded regular export without following links."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > PATCH_LIMIT:
            raise ValueError("Verification requires a regular patch of at most 512 KiB.")
        data = stream.read(PATCH_LIMIT + 1)
    if not data or len(data) > PATCH_LIMIT or len(data) != info.st_size:
        raise ValueError("Verification requires a complete, nonempty patch of at most 512 KiB.")
    return data


# Forges start these from a pushed branch, before anyone reviews the pull request.
_FORGE_CI = {f"{forge}/{kind}" for forge in (".github", ".forgejo", ".gitea") for kind in ("workflows", "actions")}


def validate_patch(patch):
    """Inspect text diff paths without applying anything or opening the host project."""
    from .studio_patch import _MAX_CHANGES, _patch_files, _path

    count = _patch_files(patch)
    if count > _MAX_CHANGES:
        raise ValueError(f"Verification supports at most {_MAX_CHANGES} changed files.")
    stats = subprocess.run(
        ["git", "-C", "/", "apply", "--numstat", "-z", "--no-unsafe-paths", "-"],
        input=patch, capture_output=True, timeout=12, env=git_env(), check=False,
    )
    if stats.returncode or not stats.stdout.endswith(b"\0"):
        raise ValueError("Verification requires an unambiguous Git text patch.")
    paths = set()
    for row in stats.stdout.removesuffix(b"\0").split(b"\0"):
        added, deleted, raw_path = row.split(b"\t", 2)
        path = _path(raw_path)
        parts = path.split("/")
        if not added.isdigit() or not deleted.isdigit() or path in paths:
            raise ValueError("Verification requires distinct text patch paths.")
        if parts[0].casefold() in {".kazeni", ".kazeni-deps"} or (
                "/".join(parts[:2]).casefold() in _FORGE_CI):
            raise ValueError("Verification cannot change workflow or runner inputs.")
        paths.add(path)
    if len(paths) != count:
        raise ValueError("Verification requires unambiguous patch paths.")


def evaded(before, after):
    """Say which failed check a passing rerun skipped, or return None. A patch can influence conditions."""
    for name, old in before["jobs"].items():
        if old.get("state") not in FAILURE_STATES:
            continue
        new = after["jobs"].get(name, {})
        if new.get("state") != "success":
            return f"The repair made CI skip the job {name}, which had failed."
        steps = new.get("steps", [])
        for index, step in enumerate(old.get("steps", [])):
            if step.get("skipped") or step.get("continued") or step.get("exit_code") == 0:
                continue
            if index >= len(steps) or steps[index].get("skipped") or steps[index].get("exit_code") != 0:
                return f"The repair made CI skip step {index+1} of the job {name}, which had failed."
    return None


def _result(directory, state, **fields):
    value = dict(state=state, updated_at=time.time(), **fields)
    atomic(directory / RESULT, json.dumps(value).encode())
    return value


def _read_result(directory):
    try:
        return json.loads((directory / RESULT).read_bytes())
    except FileNotFoundError:
        return {"state": "pending"}


def status(owner, task_id, *, task=None):
    directory = owner.path(task_id)
    task = owner.status(task_id) if task is None else task
    if not task.get("repair_verification_plan"):
        return None
    value = _read_result(directory)
    if task["state"] != "closed" or value["state"] not in ("pending", "running"):
        return value
    with (directory / "owner").open("rb") as lock:
        if not acquire(lock):
            return value
        value = _read_result(directory)
        if value["state"] not in ("pending", "running"):
            return value
        if task.get("outcome") != "success":
            return _result(directory, "skipped", error="The repair VM did not finish successfully.")
        details = {"run_id": value["run_id"]} if value.get("run_id") else {}
        return _result(directory, "interrupted", error="The verification coordinator stopped.", **details)


def _agent_finished(directory):
    try:
        with (directory / "agent.lock").open("rb") as lock:
            # The coding worker may finish cleanup before the agent persists its reply.
            stop = time.monotonic() + 5
            while not acquire(lock) and time.monotonic() < stop:
                time.sleep(.05)
            return json.loads((directory / "agent.json").read_bytes()).get("state") == "finished"
    except FileNotFoundError:
        return False


def run(directory: Path, repo: Path, image: Path, cancelled):
    """Run once from the detached coding supervisor after the repair VM exits."""
    task = read(directory)
    approved = task.get("repair_verification_plan")
    if not approved or task["state"] != "closed" or _read_result(directory)["state"] != "pending":
        return
    details = {}
    try:
        if task.get("outcome") != "success" or not _agent_finished(directory):
            _result(directory, "skipped", error="The repair agent did not finish successfully.")
            return
        if cancelled():
            _result(directory, "cancelled")
            return
        engine = ci.CI(repo, image=image, state_dir=directory.parent.parent)
        source = task["repair_source"]
        if eligible(engine.owner, source, task["commit"]) != approved:
            raise ValueError("The original run changed after the repair launch.")
        patch = read_patch(directory / "report.patch")
        digest = hashlib.sha256(patch).hexdigest()
        if digest != task.get("repair_patch_sha256"):
            raise ValueError("The exported patch changed before verification.")
        validate_patch(patch)
        origin = dict(kind="repair-verification", **source, task_id=task["id"], patch_sha256=digest)

        def started(rerun):
            details.update(run_id=rerun["id"], patch_sha256=digest)
            _result(directory, "running", **details)

        result = engine._run(approved, origin=origin, patch=patch, started=started, cancelled=cancelled)
        job = result["jobs"][source["job"]]
        reason = None
        if job["state"] == "success":
            failed = repair_launch.verify(engine.owner, source, task["commit"])["jobs"][source["job"]]
            reason = evaded({"jobs": {source["job"]: failed}}, result)
        _result(directory, "failed" if reason else job["state"], error=reason or job.get("error"), **details)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        _result(directory, "failed", error=str(exc)[:300], **details)
