"""Review and recover an interrupted objective from its existing records."""
import hashlib
import subprocess

from . import ci, objective_ci, objective_remote, objectives, studio_ops
from .controller import acquire, read, record


def _owner(mission):
    owner = mission._owner
    if owner.coding or owner.task_id or not owner.allow_run:
        raise PermissionError("Only the repository owner can recover an objective.")


def _team(mission, row):
    session = row["session"]
    children = row["children"]
    if not children or len(children) != len(row["assignments"]) or len(set(children)) != len(children):
        raise ValueError("The original objective team was not fully recorded.")
    if not (mission._owner.path(session) / "fleet.ready").is_file():
        raise ValueError("The original objective team did not finish launching.")
    members = []
    for key in [session, *children]:
        task = mission._owner.status(key)
        expected = (key, session, row["commit"], "coding", None if key == session else session)
        identity = tuple(task.get(field) for field in ("id", "fleet_id", "commit", "mode", "parent_id"))
        if identity != expected or task.get("remote_handoff") or task.get("restored_from"):
            raise ValueError("The original objective team changed.")
        if task.get("outcome") not in (None, "success"):
            raise ValueError("A member of the original objective team did not finish successfully.")
        members.append((key, task["state"], task.get("outcome")))
        if key == session and task.get("children") != children:
            raise ValueError("The original objective team changed.")
    return members


def _manifest(mission, row):
    if not row["workflow"]:
        return None
    manifest = objective_ci.plan(mission, row["commit"], row["workflow"], ready=False)
    studio_ops._check(studio_ops._digest(manifest), row["workflow_digest"])
    return manifest


def _completed_ci(mission, row, manifest, sha256):
    engine = ci.CI(mission.repo, image=mission.image, state_dir=mission.state_dir)
    key = row["ci"]["run_id"]
    # Read the durable result. Status reconciliation could cancel live jobs.
    path = engine.directory(key)
    run = read(path)
    origin = dict(kind="objective", task_id=row["session"], patch_sha256=sha256)
    if (run.get("id") != key or run.get("origin") != origin or run.get("retry_of") is not None
            or any(run.get(field) != value for field, value in manifest.items())
            or run.get("state") not in ("success", "failed") or not run.get("closed_at")
            or set(run["jobs"]) != set(manifest["workflow"]["jobs"])
            or any(job["state"] not in ci.TERMINAL for job in run["jobs"].values())
            or (run["state"] == "success" and any(job["state"] not in ("success", "skipped")
                                                  for job in run["jobs"].values()))):
        raise ValueError("The original CI run has no matching completed result.")
    return objectives._ci_summary(run)


def _checkpoint(mission, directory, row):
    if ((directory / "cancel").exists() or row.get("state") == "cancelled"
            or (directory / "publication.json").exists()):
        raise ValueError("This objective cannot be recovered.")
    if row["state"] in {"running", "verifying"}:
        phase = row["state"]
    elif row["state"] == "failed" and row.get("interrupted_from") in {"running", "verifying"}:
        phase = row["interrupted_from"]
    elif row["state"] == "failed" and row.get("error") == objectives.INTERRUPTED:
        # Older records retained the pinned export only after entering verification.
        phase = "verifying" if row.get("sha256") or row["ci"]["run_id"] else "running"
    else:
        raise ValueError("This objective has no recoverable coordinator checkpoint.")
    if row.get("repair_id") or row.get("previous_ci") or row.get("local_branch"):
        raise ValueError("The objective already moved beyond lead verification.")
    if row.get("workers") and not objective_remote.combining(mission, row):
        if phase != "running" or row["ci"]["run_id"] or row.get("sha256"):
            raise ValueError("The combining guest is missing for the recorded verification.")
        manifest = _manifest(mission, row)
        if manifest:
            objective_ci.require_images(mission, manifest)
        return objective_remote.checkpoint(mission, row), manifest, None, None
    members = _team(mission, row)
    manifest = _manifest(mission, row)
    sha256 = result = None
    run_id = row["ci"]["run_id"]
    if members[0][1] == "closed":
        patch = objective_ci.read_leader_patch(mission, row["session"], row["commit"])
        sha256 = hashlib.sha256(patch).hexdigest()
        if (row.get("sha256") not in (None, sha256) or row.get("recovery_export") not in (None, sha256)
                or row.get("export_id", row["session"]) != row["session"]):
            raise ValueError("The original lead export changed.")
        if run_id and manifest:
            result = _completed_ci(mission, row, manifest, sha256)
    elif phase != "running" or run_id or row.get("sha256"):
        raise ValueError("The lead export is unavailable for the recorded verification.")
    if phase == "verifying" and result is None:
        raise ValueError("The original CI attempt has no confirmed result.")
    if run_id and result is None:
        raise ValueError("The original CI run cannot be confirmed.")
    if manifest and result is None and (row.get("sha256") or row["ci"]["state"] not in ("pending", "failed")):
        raise ValueError("The objective may have already started verification.")
    if manifest and result is None:
        objective_ci.require_images(mission, manifest)
    return members, manifest, sha256, result


def _review(row, checkpoint):
    members, manifest, sha256, result = checkpoint
    lines = [f'Recover objective {row["title"]} at {row["commit"]}.']
    if sha256:
        lines.append(f'Use the finished lead export with SHA-256 {sha256}.')
    elif isinstance(members, dict):
        lines.extend(objective_remote.recovery(row, members))
    else:
        lines.append("Wait for the existing team to finish and validate its lead export.")
    if result:
        lines.append(f'Use completed CI run {result["run_id"]} with result {result["state"]}.')
    elif manifest:
        lines.append(f'Run the original reviewed workflow {row["workflow"]} once after validating the lead export.')
    return dict(token=studio_ops._digest([row, members, manifest, sha256, result]),
                review="\n".join(lines))


def plan(mission, session):
    _owner(mission)
    directory = objectives._directory(mission, session)
    objectives._load(mission, session)
    with (directory / "owner").open("rb") as lock:
        if not acquire(lock):
            raise ValueError("The objective coordinator is still running.")
        row = read(directory)
        return _review(row, _checkpoint(mission, directory, row))


def recoverable(mission, session):
    try:
        plan(mission, session)
    except (OSError, ValueError, LookupError, subprocess.SubprocessError):
        return False
    return True


def resume(mission, session, reviewed):
    _owner(mission)
    directory = objectives._directory(mission, session)
    objectives._load(mission, session)
    with (directory / "owner").open("rb") as lock:
        row = read(directory)
        if ((directory / "cancel").exists() or row["state"] == "cancelled"):
            raise ValueError("The objective was cancelled.")
        if row.get("recovery_token") == reviewed and reviewed:
            return dict(session=session)
        if not acquire(lock):
            raise ValueError("The objective coordinator is still running.")
        row = read(directory)
        checkpoint = _checkpoint(mission, directory, row)
        studio_ops._check(_review(row, checkpoint)["token"], reviewed)
        _, manifest, sha256, result = checkpoint
        if result or (sha256 and not manifest):
            row.update(recovery_token=reviewed, sha256=sha256, export_id=session)
            if result:
                row["ci"] = result
            _finish(directory, row)
        else:
            record(directory, row, state="running", error=None, recovery_token=reviewed,
                   recovery_export=sha256)
            try:
                objectives._spawn(mission, directory, lock)
            except Exception:
                objectives._interrupted(directory, row)
                raise
        return dict(session=session)


def _finish(directory, row):
    if (directory / "cancel").exists() or row["ci"]["state"] == "cancelled":
        objectives._finish(directory, row, "cancelled")
    elif row["ci"]["state"] in ("success", "disabled"):
        objectives._finish(directory, row, "ready")
    else:
        objectives._finish(directory, row, "failed", "CI failed. Review the job results before applying changes.")


def coordinate(mission, directory, row):
    session = row["session"]
    if row.get("workers") and not objective_remote.coordinate(mission, directory, row):
        return
    outcome = objectives._wait(mission, directory, session)
    if outcome == "cancelled" or (directory / "cancel").exists():
        return objectives._finish(directory, row, "cancelled")
    if outcome != "success":
        return objectives._finish(directory, row, "failed", objective_remote.conflict(mission, row)
                                  or "The original team did not finish successfully.")
    _, manifest, sha256, _ = _checkpoint(mission, directory, row)
    row.update(sha256=sha256, export_id=session)
    if manifest:
        objectives._verify(mission, directory, row, manifest)
    _finish(directory, row)
