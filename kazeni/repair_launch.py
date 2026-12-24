"""Recheck the owner-local CI record at both agent review and submission."""
import re
from .controller import TASK_ID, read

_JOB = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")


def verify(owner, source, commit):
    if (not isinstance(source, dict) or set(source) != {"run_id", "job"}
            or not isinstance(source["run_id"], str) or not TASK_ID.fullmatch(source["run_id"])
            or not isinstance(source["job"], str) or not _JOB.fullmatch(source["job"])
            or not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit)):
        raise ValueError("Select a failed CI job in this project.")
    try:
        run = read(owner.tasks / "runs" / source["run_id"])
    except FileNotFoundError as exc:
        raise ValueError("The original CI run is unavailable.") from exc
    jobs = run.get("jobs") if isinstance(run, dict) else None
    job = jobs.get(source["job"]) if isinstance(jobs, dict) else None
    if (not isinstance(job, dict) or job.get("state") not in ("failed", "expired")
            or run.get("id") != source["run_id"] or run.get("commit") != commit):
        raise ValueError("The failed job or its commit changed. Review the CI run again.")
    return run
