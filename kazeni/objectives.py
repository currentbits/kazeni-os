"""Owner-reviewed fleet launches, detached verification and local pull request drafts."""
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

from . import (ci, objective_branch, objective_ci, objective_plan, objective_remote, objective_repair,
               repair_verify, studio_ops, studio_patch, windows_images)
from .controller import ROOT, TASK_ID, acquire, read, record
from .mission import Mission

ACTIVE = {"queued", "starting", "running", "verifying", "repairing"}
GUEST_REPORTED = ("The CI guest reported this result. It also ran the code under test, so a pass does not prove "
                  "that the code is safe.")
INTERRUPTED = "Coordinator interrupted. Check the original team before retrying."


def _plan(mission, workflow, settings, *, queue=False, repair=False, branch=False, workers=(), remote=None):
    if any(type(value) is not bool for value in (queue, repair, branch)):
        raise ValueError("Invalid automation option")
    if (repair or branch) and not workflow:
        raise ValueError("Repair and branch creation require a CI workflow")
    if (workers or remote) and settings.get("strategy") != "parallel":
        raise ValueError("Remote workers run independent assignments only. Choose the parallel strategy.")
    proposal = objective_plan.plan(mission, **settings)
    manifest = objective_ci.plan(mission, proposal["commit"], workflow) if workflow else None
    token = proposal.pop("token")
    reviewed = [token, manifest, queue, repair, branch]
    if workers or remote:
        # A queued objective passes the saved review. Placement checks each worker against it.
        remote = remote or objective_remote.review(mission, proposal["commit"], workers)
        proposal.update(workers=remote, notice=objective_remote.NOTICE)
        reviewed.append([remote, objective_remote.NOTICE])
    proposal.update(workflow=workflow, jobs=list(manifest["workflow"]["jobs"]) if manifest else [],
                    queue=queue, repair=repair, branch=branch,
                    token=studio_ops._digest(reviewed))
    return proposal, token, manifest


def plan(mission, workflow="", queue=False, repair=False, branch=False, workers=(), **settings):
    return _plan(mission, workflow, settings, queue=queue, repair=repair, branch=branch, workers=workers)[0]


def _directory(mission, session):
    if not isinstance(session, str) or not TASK_ID.fullmatch(session):
        raise ValueError("Invalid objective")
    return mission._owner.tasks / "objectives" / session


def _spawn(mission, directory, lock):
    # The lock passes directly to the supervisor. No credentials or prompts in argv.
    keys = ("OVMF_CODE", "OVMF_VARS", "KAZENI_MAX_VMS", "KAZENI_WINDOWS_IMAGE")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env["PATH"] = os.defpath
    process = subprocess.Popen(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0,sys.argv.pop(1)); from kazeni.objectives import main; main()",
         str(ROOT), str(mission.repo), str(mission.image), str(lock.fileno())],
        cwd=directory, env=env, pass_fds=(lock.fileno(),), start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Thread(target=process.wait, daemon=True).start()


def _finish(directory, row, state, error=None):
    if row["ci"]["state"] in ("running", "pending"):
        row["ci"]["state"] = "cancelled" if state == "cancelled" else "failed"
    record(directory, row, state=state, error=error)


def _interrupted(directory, row, error=INTERRUPTED):
    row["interrupted_from"] = row["state"]
    _finish(directory, row, "failed", error)


def start(mission, reviewed, workflow="", queue=False, repair=False, branch=False, workers=(), **settings):
    from . import objective_queue
    proposal, token, manifest = _plan(mission, workflow, settings, queue=queue, repair=repair, branch=branch,
                                      workers=workers)
    studio_ops._check(proposal.pop("token"), reviewed)
    session = secrets.token_hex(12)
    directory = _directory(mission, session)
    directory.parent.mkdir(mode=0o700, exist_ok=True)
    directory.mkdir(mode=0o700)
    jobs = [dict(name=name, state="pending") for name in proposal.pop("jobs")]
    remote = proposal.pop("workers", None)
    proposal.pop("notice", None)
    row = dict(proposal, session=session, created_at=time.time(), state="queued" if queue else "starting",
               children=[], repair_id=None, previous_ci=None, local_branch=None, branch_error=None,
               error=None, sha256=None, ci=dict(state="pending" if manifest else "disabled", jobs=jobs, run_id=None))
    with (directory / "owner").open("xb") as lock:
        if not acquire(lock):
            raise RuntimeError("Unable to reserve the objective")
        row["internal"] = dict(endpoint=settings.get("endpoint"))
        if remote:
            # Pins and endpoints stay internal. Only the names are visible in the objective.
            row["workers"] = [worker["name"] for worker in remote]
            row["internal"]["remote"] = remote
        if queue:
            row["internal"].update(objective_queue.pin(mission, reviewed))
        record(directory, row, workflow_digest=studio_ops._digest(manifest))
        if not queue:
            _launch(mission, directory, lock, row, token, settings)
    if queue:
        objective_queue.kick(mission)
    return dict(session=session)


def _launch(mission, directory, lock, row, token, settings):
    session = row["session"]
    try:
        if row.get("workers"):
            leader = objective_remote.launch(mission, row)
        else:
            leader = objective_plan.launch(mission, session, token, **settings)
        record(directory, row, children=leader["children"], state="running")
    except BlockingIOError:
        if row.get("queue") and not (mission._owner.tasks / session).exists():
            record(directory, row, state="queued")
            return
        _finish(directory, row, "failed", "The worker could not reserve the team.")
        if row["children"]:
            mission.cancel(session)
        raise
    except Exception:
        _finish(directory, row, "failed", "The team could not start. Check capacity and model settings.")
        if row["children"]:
            mission.cancel(session)
        raise
    else:
        try:
            _spawn(mission, directory, lock)
        except Exception:
            _interrupted(directory, row)
            raise


def _ci_summary(run):
    return dict(run_id=run["id"], state=run["state"],
                jobs=[dict(name=k, state=v["state"]) for k, v in run["jobs"].items()])


def _wait(mission, directory, session):
    while True:
        task = mission._owner.status(session)
        if task["state"] == "closed":
            return task.get("outcome")
        if (directory / "cancel").exists():
            mission.cancel(session)
        time.sleep(.5)


def _verify(mission, directory, row, manifest):
    record(directory, row, state="verifying")

    def started(run):
        record(directory, row, ci=_ci_summary(run))

    result = objective_ci.run(mission, row["session"], manifest, row["sha256"],
                              started=started, cancelled=(directory / "cancel").exists,
                              repair=row.get("repair_id"))
    row["ci"] = _ci_summary(result)
    return result


def _repair(mission, directory, row, manifest, failed):
    previous = row["ci"]
    record(directory, row, state="repairing", previous_ci=previous)
    task = objective_repair.launch(mission, row["session"], manifest, row["sha256"], previous["run_id"],
                                   row["provider"], row["model"], endpoint=row["internal"]["endpoint"])
    key = task["id"]
    record(directory, row, repair_id=key)
    outcome = _wait(mission, directory, key)
    if outcome == "cancelled" or (directory / "cancel").exists():
        return _finish(directory, row, "cancelled")
    if outcome != "success" or not repair_verify._agent_finished(mission._owner.path(key)):
        return _finish(directory, row, "failed", "The repair guest did not finish. Check its session.")
    patch = objective_ci.read_result_patch(mission, row["session"], row["commit"], key)
    row["sha256"] = hashlib.sha256(patch).hexdigest()
    row["export_id"] = key
    row["ci"] = dict(run_id=None, state="pending", jobs=[dict(name=j, state="pending")
                                                        for j in manifest["workflow"]["jobs"]])
    result = _verify(mission, directory, row, manifest)
    if result["state"] == "success" and (reason := repair_verify.evaded(failed, result)):
        row["ci"]["state"] = "failed"
        return _finish(directory, row, "failed", reason)
    return patch


def _coordinate(mission, directory, row):
    session = row["session"]
    cancelled = (directory / "cancel").exists
    if row.get("workers") and not objective_remote.coordinate(mission, directory, row):
        return
    outcome = _wait(mission, directory, session)
    if cancelled() or outcome == "cancelled":
        return _finish(directory, row, "cancelled")
    if outcome != "success" or not repair_verify._agent_finished(mission._owner.path(session)):
        return _finish(directory, row, "failed", objective_remote.conflict(mission, row)
                       or "The team did not finish. Check the lead session.")
    try:
        patch = objective_ci.read_leader_patch(mission, session, row["commit"])
    except (OSError, ValueError, LookupError, subprocess.SubprocessError):
        return _finish(directory, row, "failed", "No supported text patch was exported. Check the lead session.")
    row.update(sha256=hashlib.sha256(patch).hexdigest(), export_id=session)
    if row["workflow"]:
        manifest = objective_ci.plan(mission, row["commit"], row["workflow"])
        studio_ops._check(studio_ops._digest(manifest), row["workflow_digest"])
        result = _verify(mission, directory, row, manifest)
        if row["ci"]["state"] == "failed" and row.get("repair") and not cancelled():
            patch = _repair(mission, directory, row, manifest, result)
            if patch is None:
                return
        if row["ci"]["state"] == "cancelled" or cancelled():
            return _finish(directory, row, "cancelled")
        if row["ci"]["state"] != "success":
            return _finish(directory, row, "failed", "CI failed. Review the job results before applying changes.")
        if row.get("branch"):
            try:
                row["local_branch"] = objective_branch.create(mission, session, row["commit"], patch,
                                                              row["sha256"], row["title"])
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                row["branch_error"] = "Could not create the branch. Check its name and the export on the host."
    _finish(directory, row, "cancelled" if cancelled() else "ready")


def main():
    directory = Path.cwd()
    repo, image, descriptor = sys.argv[1:]
    with os.fdopen(int(descriptor), "wb") as lock:
        if not acquire(lock):
            raise RuntimeError("Objective already running")
        row = read(directory)
        try:
            mission = Mission(repo, image, directory.parents[2])
            if _directory(mission, row["session"]) != directory or row["state"] != "running":
                raise ValueError("Objective does not match the project")
            if row.get("recovery_token"):
                from . import objective_resume
                objective_resume.coordinate(mission, directory, row)
            else:
                _coordinate(mission, directory, row)
        except Exception as exc:
            # Recover from the last durable phase, including a possible CI start.
            _interrupted(directory, read(directory),
                         str(exc) + " The finished work is kept. Fix the image, then recover this objective if offered."
                         if isinstance(exc, windows_images.Unavailable) else
                         "The coordinator stopped. Check team and CI status on the worker.")
            raise


def _load(mission, session):
    directory = _directory(mission, session)
    try:
        row = read(directory)
    except FileNotFoundError:
        raise LookupError("Unknown objective") from None
    if row["session"] != session:
        raise ValueError("Unexpected objective")
    if row["state"] in ACTIVE and row["state"] != "queued":
        with (directory / "owner").open("rb") as lock:
            if acquire(lock):
                row = read(directory)
                if row["state"] in ACTIVE - {"queued"}:
                    _interrupted(directory, row)
    return row


def listing(mission, offset=0):
    root = mission._owner.tasks / "objectives"
    items = []
    for path in root.glob("*/status.json"):
        row = _load(mission, path.parent.name)
        items.append({k: row[k] for k in ("session", "title", "state", "created_at", "commit")})
    items.sort(key=lambda item: item["created_at"], reverse=True)
    return studio_ops._page(items, offset, 20)


def detail(mission, session):
    row = _load(mission, session)
    from .objective_delivery import publication
    row.pop("workflow_digest")
    row.pop("internal", None)
    row["publication"] = publication(_directory(mission, session))
    members = []
    for i, key in enumerate([session, *row.pop("children")]):
        try:
            task = mission._owner.status(key)
        except LookupError:
            continue
        if task.get("fleet_id") != session or task["commit"] != row["commit"]:
            raise ValueError("Unexpected team member")
        members.append(dict(id=key, title=row["assignments"][i-1] if i else row["title"],
                            role="worker" if i else "lead", state=task["state"], outcome=task.get("outcome")))
    if row.get("repair_id"):
        try:
            repair = mission._owner.status(row["repair_id"])
        except LookupError:
            pass
        else:
            if repair.get("restored_from") != session or repair["commit"] != row["commit"]:
                raise ValueError("Unexpected repair task")
            members.append(dict(id=repair["id"], title="Repair objective CI", role="repair",
                                state=repair["state"], outcome=repair.get("outcome")))
    if row["state"] in ACTIVE:
        # Publish one immutable draft with the final verification result.
        row["sha256"] = None
    if row["state"] == "verifying" and row["ci"]["run_id"]:
        engine = ci.CI(mission.repo, image=mission.image, state_dir=mission.state_dir)
        row["ci"] = _ci_summary(engine.status(row["ci"]["run_id"]))
    from . import objective_resume
    row.pop("recovery_token", None)
    row.pop("recovery_export", None)
    row.pop("interrupted_from", None)
    recoverable = row["state"] == "failed" and objective_resume.recoverable(mission, session)
    return dict(row, members=members, recoverable=recoverable)


def cancel(mission, session):
    row = _load(mission, session)
    if row["state"] not in ACTIVE:
        raise ValueError("This objective already ended")
    directory = _directory(mission, session)
    (directory / "cancel").touch()
    if row["state"] == "queued":
        with (directory / "owner").open("rb") as lock:
            if acquire(lock) and (pending := read(directory))["state"] == "queued":
                _finish(directory, pending, "cancelled")
    return dict(ok=True)


def review(mission, session):
    row = _load(mission, session)
    if row["state"] in ACTIVE or not row["sha256"]:
        raise ValueError("No patch is ready")
    export_id = row.get("export_id", session)
    patch = objective_ci.read_result_patch(mission, session, row["commit"],
                                           None if export_id == session else export_id)
    studio_ops._check(hashlib.sha256(patch).hexdigest(), row["sha256"])
    check = row["ci"]
    result = "No CI workflow selected." if not row["workflow"] else f'{row["workflow"]} · {check["state"]}'
    lines = ["## Objective", "", row["goal"], "", "## Assignments", ""]
    lines.extend("- " + item.replace("\n", "\n  ") for item in row["assignments"])
    lines.extend(["", "## Verification", "", result])
    if row["workflow"]:
        lines.append(GUEST_REPORTED)
    if row.get("previous_ci"):
        lines.append("The first check failed. One automatic repair was attempted.")
    lines.extend(f'- {job["name"]} · {job["state"]}' for job in check["jobs"])
    lines.extend(["", f'Base commit `{row["commit"]}`', f'Export SHA-256 `{row["sha256"]}`',
                  f'Changed files · {studio_patch._patch_files(patch)}'])
    return dict(title=row["title"], body="\n".join(lines), patch=patch.decode("utf-8"),
                commit=row["commit"], sha256=row["sha256"])
