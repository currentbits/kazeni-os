"""Verify a completed local objective fleet export with committed CI in disposable guests."""
import hashlib
import re

from . import agent, ci, ci_containers, repair_verify, studio_patch, windows_images
from .controller import TASK_ID

_COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
_SHA256 = re.compile(r"[a-f0-9]{64}")


def plan(mission, commit, filename, *, ready=True):
    """Build an eligible workflow from the exact base of the fleet.

    ``ready`` also requires a usable Windows image if a job needs one, so that a plan is refused
    before any agent works. Reading a finished check does not need the image.
    """
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise ValueError("Objective verification requires a full pinned commit ID.")
    if not isinstance(filename, str):
        raise ValueError("Choose a committed Kazeni workflow filename.")
    manifest = ci.plan(mission.repo, commit, filename)
    if manifest["commit"] != commit or manifest["workflow_commit"] != commit:
        raise ValueError("Objective verification requires the workflow at the pinned base.")
    workflow = manifest["workflow"]
    if "manual" not in workflow["triggers"]:
        raise ValueError("Objective verification requires a workflow with a manual trigger.")
    jobs = workflow["jobs"]
    if not jobs or any(job["runs_on"] not in ("linux-x64", "windows-x64") for job in jobs.values()):
        raise ValueError("Objective verification requires local Linux or Windows CI jobs.")
    if workflow.get("secrets") or any(job.get("secrets") or job.get("dependencies") for job in jobs.values()):
        raise ValueError("Objective verification cannot use secrets or private dependency inputs.")
    if ready:
        require_images(mission, manifest)
    return manifest


def require_images(mission, manifest):
    windows_images.require(mission._owner.tasks.parent, mission._owner.repo, manifest["workflow"]["jobs"])
    ci_containers.resolve(mission._owner.tasks, manifest["workflow"]["jobs"])


def read_leader_patch(mission, session, commit):
    """Read the bounded, supported patch of a successful leader at the pinned base."""
    if not isinstance(session, str) or not TASK_ID.fullmatch(session):
        raise ValueError("Invalid objective fleet session ID.")
    owner = mission._owner
    task = owner.status(session)
    if (task.get("id"), task.get("fleet_id"), task.get("mode"), task.get("state"),
            task.get("outcome"), task.get("commit")) != (session, session, "coding", "closed", "success", commit) or (
            not task.get("children") or task.get("parent_id") or task.get("remote_handoff")):
        raise ValueError("Objective verification requires a successful local fleet leader at the pinned base.")
    return _read_finished_patch(mission, session, commit, "fleet leader")


def _read_finished_patch(mission, task_id, commit, role):
    run = agent.snapshot(mission._owner.path(task_id))
    if not run or run.get("state") != "finished":
        raise ValueError(f"The {role} agent has not finished successfully.")
    export = studio_patch._read_export(mission, task_id)
    if export.commit != commit:
        raise ValueError(f"The {role} export does not match the pinned base.")
    repair_verify.validate_patch(export.patch)
    return export.patch


def read_result_patch(mission, session, commit, repair=None):
    """Read the objective's leader or a successful handoff from that leader."""
    if repair is None:
        return read_leader_patch(mission, session, commit)
    if not isinstance(session, str) or not TASK_ID.fullmatch(session):
        raise ValueError("Invalid objective fleet session ID.")
    if not isinstance(repair, str) or not TASK_ID.fullmatch(repair) or repair == session:
        raise ValueError("Invalid objective repair session ID.")
    task = mission._owner.status(repair)
    if (task.get("id"), task.get("restored_from"), task.get("mode"), task.get("state"),
            task.get("outcome"), task.get("commit")) != (repair, session, "coding", "closed", "success", commit) or (
            task.get("remote_handoff") or task.get("parent_id") or task.get("fleet_id") or task.get("children")):
        raise ValueError("Objective verification requires a successful local repair from the fleet leader at the pinned base.")
    return _read_finished_patch(mission, repair, commit, "repair")


def run(mission, session, manifest, sha256, *, started, cancelled, repair=None):
    """Run the pinned workflow on the authorized objective export."""
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise ValueError("Objective verification requires a SHA-256 patch digest.")
    approved = approved_plan(mission, manifest)
    patch = read_result_patch(mission, session, approved["commit"], repair)
    if hashlib.sha256(patch).hexdigest() != sha256:
        raise ValueError("The fleet export changed before verification.")
    engine = ci.CI(mission.repo, image=mission.image, state_dir=mission._owner.tasks.parent)
    origin = dict(kind="objective", task_id=session, patch_sha256=sha256)
    if repair is not None:
        origin["repair_id"] = repair
    return engine._run(approved, origin=origin, patch=patch, started=started, cancelled=cancelled)


def approved_plan(mission, manifest):
    if not isinstance(manifest, dict):
        raise ValueError("Objective verification requires an approved CI plan.")
    approved = plan(mission, manifest.get("commit"), manifest.get("filename"))
    if approved != manifest:
        raise ValueError("The committed workflow does not match the approved objective CI plan.")
    return approved
