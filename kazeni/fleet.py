"""Owner-defined task trees with one Git revision, lease and model-turn budget."""
import base64
from contextlib import ExitStack
import secrets
import time

from . import agent
from .controller import ADMISSIONS, MAX_ASSIGNMENTS, Controller, TASK_ID, atomic, reconcile, record, reserve

LEAD = ("Your team completed the following assignments in separate VMs. Their patches have "
        "been applied in this fresh checkout. Inspect git diff and git status, run integration "
        "checks and finish with the combined changes.\n")


def connections(lead, count, overrides):
    if overrides is None:
        return [lead] * (count + 1)
    if not isinstance(overrides, list) or len(overrides) != count:
        raise ValueError("Choose a model or inherit the lead for each child.")
    result = [lead]
    for config in overrides:
        if config is None:
            result.append(lead)
            continue
        if (not isinstance(config, dict) or not {"model", "provider"} <= config.keys()
                or config.keys() - {"provider", "model", "key", "endpoint"}):
            raise ValueError("Invalid child model settings.")
        # An override is a complete connection. Never merge credentials across providers.
        result.append(dict(config))
    return result


def validate_needs(needs, count):
    """Dependency rules for a team of ``count`` children; returns a clean copy.

    Each child may wait for earlier children only, listed in ascending order.
    A child can be the input of at most one later child: patches are
    cumulative, so two successors of one precursor would each carry it and
    the lead could not combine them.
    """
    if type(count) is not int or not 2 <= count <= MAX_ASSIGNMENTS:
        raise ValueError("Provide two to six child assignments.")
    if not isinstance(needs, list) or len(needs) != count:
        raise ValueError("List the dependencies of every assignment.")
    used, result = set(), []
    for index, entry in enumerate(needs):
        if not isinstance(entry, list) or any(type(n) is not int for n in entry):
            raise ValueError("Dependencies refer to assignments by number.")
        if any(not 0 <= n < index for n in entry):
            raise ValueError(f"Assignment {index + 1} can only wait for earlier assignments.")
        if entry != sorted(set(entry)):
            raise ValueError(f"List the dependencies of assignment {index + 1} once each, in order.")
        for n in entry:
            if n in used:
                raise ValueError(f"Assignment {n + 1} already feeds another assignment. "
                                 "Each patch can continue in only one later VM.")
            used.add(n)
        result.append(list(entry))
    return result


def final_steps(needs):
    consumed = {index for sources in needs for index in sources}
    return [i for i in range(len(needs)) if i not in consumed]


def with_memory(prompt, memory, context=""):
    return (prompt + ("\n\n" + context if context else "")
            + ("\n\nOwner-provided workspace notes:\n" + memory if memory else ""))


def plan(prompt, children, limit, *, strategy="parallel", needs=None, overrides=None, memory=None,
         agent_context="", **connection):
    if strategy not in ("parallel", "sequence", "workflow"):
        raise ValueError("Choose parallel, sequential or workflow assignments.")
    if not isinstance(children, list) or not 2 <= len(children) <= MAX_ASSIGNMENTS:
        raise ValueError("Provide two to six child assignments.")
    if type(limit) is not int or not len(children)+1 <= limit <= 40:
        raise ValueError("Allow at least one turn per agent and at most 40 total.")
    if strategy == "workflow":
        validate_needs(needs, len(children))
    elif needs is not None:
        raise ValueError("Only a workflow accepts custom dependencies.")
    agent.validate(prompt, limit=limit, **connection)
    share, remainder = divmod(limit, len(children)+1)
    tasks = []
    models = connections(connection, len(children), overrides)
    for child, model in zip(children, models[1:]):
        agent.validate(child, limit=share, **model)
        if (strategy == "sequence" and tasks) or (strategy == "workflow" and needs[len(tasks)]):
            child += ("\n\nEarlier assignments are already applied in your checkout. "
                      "Inspect git status and preserve their changes when completing your task.")
        child = with_memory(child, memory, agent_context)
        agent.validate(child, limit=share, **model)
        tasks.append((child, share))
    combined = LEAD + "".join(f"- {child}\n" for child in children) + "\nLead task: " + prompt
    combined = with_memory(combined, memory, agent_context)
    agent.validate(combined, limit=share+remainder, **connection)
    return [(combined, share+remainder)] + tasks


def launch(owner, title, lease, children, *, prompt, limit=24, strategy="parallel", needs=None,
           overrides=None, workspace_id=None, memory=None, agent_context="", fleet_id=None, team_chat=False,
           automatic_worktree=False, expected_commit=None, **connection):
    if type(automatic_worktree) is not bool:
        raise ValueError("Choose whether to prepare agent worktrees.")
    if owner.coding or owner.task_id or not owner.allow_run:
        raise PermissionError("Only the repository owner can launch a fleet.")
    if type(team_chat) is not bool or (team_chat and not owner.allow_input):
        raise ValueError("Team chat needs local owner approval.")
    if type(lease) is not int or len(title.encode()) > 1024:
        raise ValueError("Expected integer seconds and a short fleet title.")
    if fleet_id is not None and (not isinstance(fleet_id, str) or not TASK_ID.fullmatch(fleet_id)):
        raise ValueError("Invalid reserved fleet ID")
    assignments = plan(prompt, children, limit, strategy=strategy, needs=needs, overrides=overrides,
                       memory=memory, agent_context=agent_context, **connection)
    models = connections(connection, len(children), overrides)
    controller = Controller(owner.repo, image=owner.image, state_dir=owner.tasks.parent,
                            coding=True, lease=lease)
    commit = controller.prepare()
    if expected_commit is not None and commit != expected_commit:
        raise ValueError("The project changed. Review the workflow launch again.")
    ids = [fleet_id or secrets.token_hex(12)] + [secrets.token_hex(12) for _ in children]
    root = owner.tasks / ids[0]
    with ExitStack() as stack:
        # Reserve the complete tree before publishing or dispatching any task.
        try:
            locks = [stack.enter_context(reserve(owner.tasks.parent, large_fleet=i >= ADMISSIONS))
                     for i in range(len(ids))]
        except BlockingIOError as exc:
            raise BlockingIOError(
                f"This fleet needs {len(ids)} free task slots across projects. Wait for another task to finish."
            ) from exc
        expires = time.time() + lease
        started = []
        try:
            for i, (task_id, (instruction, turns)) in enumerate(zip(ids, assignments)):
                meta = dict(fleet_id=ids[0], turn_budget=turns, strategy=strategy)
                if team_chat:
                    meta["team_chat"] = True
                if workspace_id:
                    meta["workspace_id"] = workspace_id
                if i == 0:
                    meta.update(children=ids[1:], total_turns=limit, waiting="Preparing fleet")
                    if strategy == "workflow":
                        meta["needs"] = needs
                else:
                    meta.update(parent_id=ids[0], stage=1 if strategy == "parallel" else i)
                controller.device_model = models[i]["provider"] == "device"
                data = controller._start(commit, locks[i], task_id=task_id, fleet=meta, expires_at=expires)
                started.append(data)
                label = (title.strip() or prompt.strip().splitlines()[0][:64]) if i == 0 else (
                    f"{i} · {instruction.strip().splitlines()[0][:60]}")
                atomic(owner.path(task_id) / "title", label.encode())
                agent.start(owner, task_id, prompt=instruction, limit=turns,
                            team_chat=team_chat, automatic_worktree=automatic_worktree, **models[i])
            (root / "fleet.ready").touch()
            return started[0]
        except BaseException:
            for data in started:
                (owner.tasks / data["id"] / "cancel").touch()
            raise


def members(root, data):
    if data["id"] != root.name or data["fleet_id"] != root.name:
        raise ValueError("Invalid fleet leader")
    if data.get("strategy") == "workflow":
        validate_needs(data.get("needs"), len(data["children"]))
    for index, child in enumerate(data["children"], 1):
        if not TASK_ID.fullmatch(child) or child == root.name:
            raise ValueError("Invalid child ID")
        directory = root.parent / child
        info = reconcile(directory)
        if (info["id"] != child or info.get("parent_id") != root.name or info.get("fleet_id") != root.name
                or info.get("strategy") != data.get("strategy")
                or info.get("stage", 1) != (index if data.get("strategy") in ("sequence", "workflow") else 1)
                or info["commit"] != data["commit"] or info["expires_at"] != data["expires_at"]):
            raise ValueError("Mismatched child task")
        yield directory, info


def cancel_children(root, data):
    # A cancellation during startup also prevents later workers from booting.
    (root / "fleet.cancel").touch()
    for child in data["children"]:
        if TASK_ID.fullmatch(child) and (root.parent / child / "status.json").exists():
            path = root.parent / child
            info = reconcile(path)
            if info.get("parent_id") == root.name and info["state"] not in ("cleaning", "closed"):
                (path / "cancel").touch()


def dependencies(task, data):
    if data.get("delegated_from"):
        from .delegation import source
        return [source(task, data)]
    if data.get("children"):
        return list(members(task, data))
    if data.get("strategy") not in ("sequence", "workflow"):
        return []
    # Derive the permitted inputs from the owner's tree, never a path from an agent.
    root = task.parent / data["fleet_id"]
    lead = reconcile(root)
    jobs = list(members(root, lead))
    stage = data.get("stage")
    if (lead.get("strategy") != data["strategy"] or lead["state"] == "closed"
            or type(stage) is not int or not 1 <= stage <= len(jobs) or jobs[stage - 1][0] != task):
        raise ValueError("Invalid assignment order")
    if data["strategy"] == "workflow":
        return [jobs[i] for i in lead["needs"][stage - 1]]
    return jobs[:stage - 1]


def wait_for_children(task, data, deadline, check):
    """Wait before acquiring a slot, so a one-slot machine can always progress."""
    from .worker import Stopped
    root = task.parent / data["fleet_id"]
    start_limit = time.monotonic() + 30
    while not (root / "fleet.ready").exists():
        check(task, deadline)
        if time.monotonic() >= start_limit:
            raise RuntimeError("Fleet launch interrupted")
        time.sleep(0.1)
    if (root / "fleet.cancel").exists():
        raise Stopped("cancelled")
    while True:
        check(task, deadline)
        jobs = [info for _, info in dependencies(task, data)]
        closed = [job for job in jobs if job["state"] == "closed"]
        if len(closed) == len(jobs):
            failed = [job["id"] for job in closed if job["outcome"] != "success"]
            if failed:
                if task != root:
                    raise RuntimeError("Assignment skipped. An earlier assignment failed.")
                raise RuntimeError("Integration skipped. Unsuccessful child: " + ", ".join(failed))
            return
        reason = f"Waiting for child tasks · {len(closed)}/{len(jobs)} complete"
        if task != root and data.get("strategy") == "sequence":
            reason = f"Waiting for assignment {len(jobs)}"
        if reason != data.get("waiting"):
            record(task, data, waiting=reason)
        time.sleep(0.35)


def integrate(task, data, send, check):
    """Transport opaque patches into a dependent guest. Never apply on the host."""
    jobs = dependencies(task, data)
    if any(info["state"] != "closed" or info["outcome"] != "success" for _, info in jobs):
        raise RuntimeError("Child patch unavailable")
    # Every export is relative to the original snapshot, so the final patch
    # in a sequence already contains the earlier stages.
    inputs = jobs[-1:] if data.get("strategy") == "sequence" else jobs
    if data.get("children") and data.get("strategy") == "workflow":
        inputs = [jobs[i] for i in final_steps(data["needs"])]
    for directory, _ in inputs:
        with (directory / "report.patch").open("rb") as stream:
            patch = stream.read(512*1024+1)
        apply_patch(patch, send, check)
    record(task, data, integrated=len(jobs))


def apply_patch(patch, send, check):
    """Apply a bounded export inside a new guest only."""
    def run(command):
        check()
        result = send("exec", command=command)
        if not result.get("ok") or result.get("exit_code") != 0:
            raise RuntimeError("Child patches could not be combined. Review the individual patches.")

    if len(patch) > 512*1024:
        raise ValueError("Child patch exceeds 512 KiB")
    if not patch:
        return
    # The guest receives each command as a separate argv string. Stay well
    # below Linux's per-argument limit and keep staging outside the checkout.
    file = "/tmp/kazeni-" + secrets.token_hex(16)
    for offset in range(0, len(patch), 48*1024):
        chunk = base64.b64encode(patch[offset:offset+48*1024]).decode("ascii")
        run(f"printf %s '{chunk}' | base64 -d >> {file}")
    run(f"git apply --whitespace=nowarn {file} && rm -- {file}")
