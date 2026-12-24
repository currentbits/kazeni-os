#!/usr/bin/env python3
"""Exercise backlog controls and checkpoint review with a real gateway and test records."""
import time

from studio_browser_trial import exercise
from kazeni import objective_backlog, objectives, studio_budget
from kazeni.controller import read, record
from tests.test_backlog import Backlog


def trial(case):
    case.setUp()
    owner = case.mission
    case.make_objective()
    now = time.time()
    for path in [case.directory, *owner._owner.tasks.glob("?" * 24)]:
        record(path, read(path), created_at=now-300, expires_at=now+1200)
    plan = studio_budget.plan(owner, "10", "2.50")
    studio_budget.configure(owner, "10", "2.50", plan["token"])
    first, second = case.enqueue("Verify Linux release"), case.enqueue("Repair release notes")
    exercise(owner, mode="backlog")
    state = objective_backlog.status(owner)
    assert state["paused"] and [row["session"] for row in state["items"]] == [second, first]
    assert objectives.detail(owner, case.session)["state"] == "ready"


if __name__ == "__main__":
    case = Backlog()
    try:
        trial(case)
    finally:
        case.doCleanups()
