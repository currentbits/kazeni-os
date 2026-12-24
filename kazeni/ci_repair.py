"""Build owner-reviewable repair tasks from local CI failure observations."""
import re

from .ci_diagnostics import FAILURE_STATES, MAX_STEPS
from .controller import TASK_ID
from .workflow import _JOB_ID

_COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
_TEST_FAILURE = re.compile(r"^(?:FAILED?\s|--- FAIL\b|not ok\s)|\bAssertionError\b")

_GUIDANCE = {
    "expired": "Check the job timeout and look for a stalled command or unusually slow step. "
    "Establish the cause before proposing any timeout change.",
    "test": "Investigate the failing test and its implementation at this revision. "
    "Keep the test assertions and make the smallest correction that addresses the failure.",
    "lint": "Inspect the job's configured lint checks and correct the reported source issue. "
    "Keep the lint rules in force.",
    "source": "Inspect the failed command and trace the source error at this revision. "
    "Make the smallest correction that addresses the error.",
    "unknown": "Inspect the committed workflow and reproduce the failed job's relevant command locally. "
    "Use the result to identify the cause before changing files.",
}


def propose_repair(run, job, review):
    """Use fixed guidance and validated metadata. Never include log text or paths."""
    commit = run.get("commit")
    run_id = run.get("id")
    if (review.state not in FAILURE_STATES or not _JOB_ID.fullmatch(job)
            or not isinstance(commit, str) or not _COMMIT.fullmatch(commit)
            or not isinstance(run_id, str) or not TASK_ID.fullmatch(run_id)):
        return None

    if review.state == "expired":
        kind = "expired"
    elif any(_TEST_FAILURE.search(entry.message) for entry in review.diagnostics):
        kind = "test"
    elif any(entry.level == "lint" for entry in review.diagnostics):
        kind = "lint"
    elif any(entry.level == "error" and entry.location for entry in review.diagnostics):
        kind = "source"
    else:
        kind = "unknown"

    outcomes = []
    steps = run["jobs"][job].get("steps")
    if isinstance(steps, list):
        for number, step in enumerate(steps[:MAX_STEPS], 1):
            code = step.get("exit_code") if isinstance(step, dict) and not step.get("continued") else None
            if type(code) is int and code and abs(code) <= 2**31:
                outcomes.append(f"Step {number} exited with code {code}.")
                if len(outcomes) == 3:
                    break

    prompt = [
        f"Investigate CI job `{job}` from run {run_id} at commit {commit}.",
        *outcomes,
        _GUIDANCE[kind],
        "Scope changes to this job's failure. Keep existing checks intact and run the relevant "
        "verification if available. Report the cause, changes, and verification result. "
        "If the cause is outside the checkout, report the blocker and supporting evidence.",
    ]
    return {"job": job, "run_id": run_id, "commit": commit,
            "title": f"Repair CI job {job}", "prompt": "\n\n".join(prompt)}
