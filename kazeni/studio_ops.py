"""Owner-only Studio operations. The CLI, local HTTP and MCP adapters share this contract."""
import base64
from dataclasses import asdict
import hashlib
import json
import os
import re
import time

from . import (agent, agent_dispatch, agent_workflows, ci, desktop_capture, fleet, fleet_timeline,
               providers, remote_chat, remote_workflow, studio_patch, studio_threads, workspace_sync, workspaces)
from .agent_memory import MemoryLibrary
from .studio_git_store import GitStore

SPECS = {}
_HANDLERS = {}


def _operation(description, required=None, optional=None, *, write=False, private=True, admin=False):
    def register(func):
        SPECS[func.__name__] = dict(description=description, required=required or {}, optional=optional or {},
                                    write=write, private=private)
        if admin:
            SPECS[func.__name__]["admin"] = True
        _HANDLERS[func.__name__] = func
        return func
    return register


def _text(limit, pattern=None):
    schema = dict(type="string", minLength=1, maxLength=limit)
    if pattern:
        schema["pattern"] = f"^{pattern}$"
    return schema


def _int(minimum, maximum):
    return dict(type="integer", minimum=minimum, maximum=maximum)


def _array(items, minimum, maximum):
    return dict(type="array", minItems=minimum, maxItems=maximum, items=items)


def _valid(value, spec):
    kind = spec["type"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "integer":
        return type(value) is int and spec["minimum"] <= value <= spec["maximum"]
    if kind == "array":
        return (isinstance(value, list) and spec["minItems"] <= len(value) <= spec["maxItems"]
                and all(_valid(v, spec["items"]) for v in value))
    if kind == "object":
        return (isinstance(value, dict) and set(value) == set(spec["required"])
                and all(_valid(v, spec["properties"][k]) for k, v in value.items()))
    return (kind == "string" and isinstance(value, str) and "\0" not in value
            and spec.get("minLength", 0) <= len(value) <= spec["maxLength"]
            and ("pattern" not in spec or re.fullmatch(spec["pattern"], value)))


def call(mission, operation_name, arguments, *, allow_write=False, allow_private=False, allow_admin=False):
    """Validate the same allowlist at the execution boundary, even for direct callers."""
    if not isinstance(operation_name, str) or operation_name not in SPECS:
        raise LookupError("Unknown Studio operation")
    spec = SPECS[operation_name]
    if spec.get("admin") and allow_admin is not True:
        raise PermissionError("Connect administration is disabled")
    if spec["write"] and allow_write is not True:
        raise PermissionError("Studio writes are disabled")
    if spec["private"] and allow_private is not True:
        raise PermissionError("Private Studio data is disabled")
    if mission._owner.task_id or mission._owner.coding:
        raise PermissionError("Studio requires a project owner session")
    fields = spec["required"] | spec["optional"]
    if (not isinstance(arguments, dict) or not set(spec["required"]) <= arguments.keys() <= fields.keys()
            or any(not _valid(value, fields[name]) for name, value in arguments.items())):
        raise ValueError(f"Invalid arguments for {operation_name}. Check the Studio tool schema.")
    json.dumps(arguments, ensure_ascii=False).encode("utf-8")
    return _HANDLERS[operation_name](mission, **arguments)


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _check(actual, reviewed):
    if actual != reviewed:
        raise ValueError("The reviewed data changed. Review it again before continuing.")


TASK = _text(24, "[0-9a-f]{24}")
ID = _text(32, "[0-9a-f]{32}")
TEMPLATE = _text(16, "[0-9a-f]{16}")
DIGEST = _text(64, "[0-9a-f]{64}")
PEER = _text(63, "[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}")
FLAG = {"type": "boolean"}
PAGE = dict(offset=_int(0, 2**31 - 1), limit=_int(1, 100))
SESSION = dict(session=_text(32, "(?:[0-9a-f]{24}|[0-9a-f]{32})"))


def _page(items, offset=0, limit=50):
    return dict(total=len(items), offset=offset, items=items[offset:offset + limit])


def _session(row, remote=False):
    info = row.get("agent") or {}
    return dict(id=row["id"], kind="dispatch" if remote else "local", state=row["state"],
                outcome=row.get("outcome"), created_at=row.get("created_at"), agent_state=info.get("state"),
                chat=bool(row.get("chat") if remote else info.get("conversation")))


@_operation("List local sessions and saved remote dispatch IDs without prompts or network calls.",
            optional=PAGE, private=False)
def sessions(mission, **page):
    items = [_session(task) for task in mission.tasks()]
    items.extend(_session(row, True) for row in agent_dispatch.records(mission))
    return _page(sorted(items, key=lambda x: x["created_at"] or 0, reverse=True), **page)


@_operation("Read local host capacity and counts of open workflows and registered workers.", private=False)
def capacity(mission):
    from . import peers
    runs = remote_workflow.workflows(mission)
    return dict(resources=mission.resources(), workers=len(peers.names(mission)),
                running=sum(r["state"] == "running" for r in runs), held=sum(r["state"] == "held" for r in runs))


@_operation("Read the fleet dashboard's saved activity timeline, including CI and handoffs.", optional=PAGE)
def timeline(mission, **page):
    extras = fleet_timeline.SavedActivity().read(mission._owner.tasks)
    events = fleet_timeline.chronology(mission.tasks(), agent_dispatch.records(mission), extras)
    return _page([asdict(e) for e in events], **page)


@_operation("Read the owner's recent Agent Studio projects and selected sessions.", admin=True)
def connect_projects(mission):
    from . import studio_projects
    return dict(items=studio_projects.recent(mission.state_dir))


@_operation("Remember this checkout and optionally select one of its conversations in Agent Studio.",
            optional=dict(session=TASK), write=True, admin=True)
def connect_remember_project(mission, session=None):
    from . import studio_projects
    options = {}
    if session is not None:
        studio_threads.get_thread(mission, session)
        options["session"] = session
    return dict(items=studio_projects.remember(mission.repo, mission.state_dir, **options))


@_operation("Forget this checkout in Agent Studio without removing files or history.", write=True, admin=True)
def connect_forget_project(mission):
    from . import studio_projects
    return dict(items=studio_projects.forget(mission.repo, mission.state_dir))


@_operation("Read the selected local conversation and the latest provisional model text.", dict(session=TASK))
def live_conversation(mission, session):
    from . import agent_stream
    view = conversation(mission, session)
    partial = ""
    if view["state"] == "thinking" and not view["queued"]:
        directory = mission._owner.path(session)
        run = agent.snapshot(directory)
        if run and run.get("reply_id") == view["turn"] and run.get("step") == view["step"]:
            partial = agent_stream.read(directory, run)
    return dict(view, partial=partial)


@_operation("Search project conversations without returning drafts or transcripts.",
            optional=dict(PAGE, include_archived=FLAG, query=dict(_text(studio_threads.QUERY_LIMIT), minLength=0)))
def threads(mission, include_archived=False, query="", **page):
    rows = studio_threads.list_threads(mission, include_archived=include_archived, query=query)
    return _page(rows, **page)


@_operation("Read a local conversation's title, flags, saved draft and revision stamp.", dict(session=TASK))
def thread(mission, session):
    return studio_threads.get_thread(mission, session)


@_operation("Edit local conversation metadata at a reviewed stamp. An empty draft or title resets it.",
            dict(session=TASK, stamp=DIGEST),
            dict(title=dict(_text(studio_threads.TITLE_LIMIT), minLength=0), pinned=FLAG, archived=FLAG,
                 draft=dict(_text(studio_threads.DRAFT_LIMIT), minLength=0)), write=True)
def update_thread(mission, session, stamp, **changes):
    if not changes:
        raise ValueError("Choose a thread field to update.")
    return studio_threads.update_thread(mission, session, stamp, **changes)


@_operation("Read a chat turn. A 32-character dispatch ID contacts its pinned remote worker.", SESSION)
def conversation(mission, session):
    if len(session) == 32:
        return agent_dispatch.chat_state(mission, session)
    result = remote_chat.state(mission, session)
    run = agent.snapshot(mission._owner.path(session))
    return dict(result, prompt=run.get("prompt", ""))


@_operation("Queue one owner message for a specific local or remote conversation turn.",
            dict(SESSION, turn=ID, text=_text(4096)), write=True)
def reply(mission, session, turn, text):
    if len(session) == 32:
        return agent_dispatch.chat_send(mission, session, text, question_id=turn)
    remote_chat.send(mission, session, turn, text)
    return dict(queued=True)


@_operation("Request cancellation of a local task or fleet, or contact the pinned worker for a dispatch.",
            SESSION, write=True)
def cancel(mission, session):
    if len(session) == 32:
        return _session(agent_dispatch.cancel(mission, session), remote=True)
    return _session(mission.cancel(session))


@_operation("Read a team conversation for a local fleet leader.", dict(session=TASK))
def team(mission, session):
    for task in mission.tasks():
        if task["id"] == session and task.get("team_chat") and task.get("children"):
            return dict(members=task["children"], posts=task.get("team_posts", []))
    raise LookupError("Select a fleet leader with team communication enabled.")


@_operation("Send a message to every member of an enabled local team.",
            dict(session=TASK, text=_text(4096)), write=True)
def broadcast(mission, session, text):
    mission.broadcast(session, text)
    return dict(sent=True)


@_operation("Request a fresh local desktop frame. Poll while viewing. Returns base64 PNG or pending.",
            dict(session=TASK))
def preview(mission, session):
    state = mission._owner.status(session)
    if state.get("mode") != "coding" or state["state"] != "running":
        raise ValueError("Choose a running coding desktop.")
    try:
        frame = mission.live_preview(session, time.time() - desktop_capture.FRESHNESS)
    except FileNotFoundError:
        frame = None
    if not frame:
        return dict(pending=True)
    captured, png = frame
    desktop_capture.validate_png(png)
    return dict(pending=False, captured_at=captured, mime_type="image/png", data=base64.b64encode(png).decode())


@_operation("Review a successful local export or fetch the verified patch of a remote dispatch.", SESSION)
def patch(mission, session):
    if len(session) == 32:
        data = agent_dispatch.patch(mission, session)
        commit = agent_dispatch.load(mission, session)["commit"]
    else:
        export = studio_patch.read_export(mission, session)
        data, commit = export.patch, export.commit
    return dict(commit=commit, patch=data.decode("utf-8"), sha256=hashlib.sha256(data).hexdigest())


@_operation("Verify an agent patch against the working tree and inspect its files before applying.",
            dict(session=TASK))
def review_patch(mission, session):
    return _review_result(studio_patch.review_export(mission, session))


def _review_result(review):
    result = dict(session=review.export.task_id, commit=review.export.commit, patch=review.export.patch.decode("utf-8"),
                  files=[dict(path=f.path, kind=f.kind, added=f.added, deleted=f.deleted) for f in review.files])
    return dict(result, token=_digest(result))


@_operation("Apply a reviewed local export to the working tree. Leaves the index and HEAD unchanged.",
            dict(session=TASK, reviewed=DIGEST), write=True)
def apply_patch(mission, session, reviewed):
    review = studio_patch.review_export(mission, session)
    _check(_review_result(review)["token"], reviewed)
    # apply_export checks the exact export, HEAD, index and working files under its checkout lock.
    studio_patch.apply_export(mission, review.export)
    return dict(applied=True, commit=review.export.commit)


@_operation("List changed files, staging state and recent commits for the local checkout.", optional=PAGE)
def git_status(mission, **page):
    view = GitStore(mission.repo).snapshot()
    items = [dict(path=e.path.decode("utf-8", "replace"), code=e.code, staged=e.staged, unstaged=e.unstaged)
             for e in view.entries]
    return dict(_page(items, **page), branch=os.fsencode(view.head.label).decode("utf-8", "replace"),
                commit=view.head.oid.decode(), blocked=view.blocked,
                history=[dict(commit=h.oid.decode(), date=h.date, subject=h.subject) for h in view.history[:20]])


def _file(mission, path, staged):
    git = GitStore(mission.repo)
    snapshot = git.snapshot()
    raw = path.encode()
    if not any(item.path == raw and (item.staged if staged else item.unstaged) for item in snapshot.entries):
        raise ValueError("Select a changed file shown by git_status.")
    review = git.file_review(snapshot, raw, staged=staged)
    data = dict(path=path, staged=staged, patch=review.patch.decode(), commit=review.head.oid.decode(),
                index=review.index)
    return git, review, dict(data, token=_digest(data))


@_operation("Review the staged or unstaged diff of one changed file.", dict(path=_text(4096), staged=FLAG))
def git_diff(mission, path, staged):
    return _file(mission, path, staged)[2]


@_operation("Stage an unstaged diff or unstage a staged diff using the token from git_diff.",
            dict(path=_text(4096), staged=FLAG, reviewed=DIGEST), write=True)
def git_update_index(mission, path, staged, reviewed):
    git, review, data = _file(mission, path, staged)
    _check(data["token"], reviewed)
    git.apply_file_review(review)
    return dict(path=path, staged=not staged)


_FIELDS = dict(title=_text(80), prompt=_text(16384), children=_array(_text(1024), 2, 6),
               needs=_array(_array(_int(0, 5), 0, 5), 2, 6), limit=_int(4, 40), minutes=_int(1, 60))
GRAPH = dict(type="object", required=list(_FIELDS), properties=_FIELDS, additionalProperties=False)


@_operation("List saved workflow templates with their revision stamps.", optional=PAGE)
def workflows(mission, **page):
    return _page(agent_workflows.Templates(mission).list(), **page)


@_operation("Validate a workflow graph and compute zero-based assignment levels and lead inputs.",
            dict(workflow=GRAPH))
def validate_workflow(mission, workflow):
    clean = agent_workflows.normalize(workflow)
    needs = clean["needs"]
    return dict(workflow=clean, shape=agent_workflows.shape(needs), levels=agent_workflows.depths(needs),
                lead_inputs=fleet.final_steps(needs))


@_operation("Create a reusable workflow or update a template using its ID and current stamp.",
            dict(workflow=GRAPH), dict(template_id=TEMPLATE, stamp=DIGEST), write=True)
def save_workflow(mission, workflow, template_id=None, stamp=None):
    if (template_id is None) != (stamp is None):
        raise ValueError("Provide both template_id and stamp when editing a workflow.")
    store = agent_workflows.Templates(mission)
    if template_id:
        stamp = store.save(template_id, workflow, stamp)
    else:
        template_id, stamp = store.create(workflow)
    return dict(template_id=template_id, stamp=stamp)


@_operation("Delete one saved template at its reviewed revision.", dict(template_id=TEMPLATE, stamp=DIGEST), write=True)
def delete_workflow(mission, template_id, stamp):
    agent_workflows.Templates(mission).delete(template_id, stamp)
    return dict(deleted=True)


def _library(mission):
    return MemoryLibrary(mission.repo, mission.state_dir)


def _memory(entry):
    data = asdict(entry)
    return dict(data, stamp=_digest(data))


@_operation("Search saved project memories, including their pin state.", optional=dict(PAGE, query=_text(256)))
def memories(mission, query="", **page):
    return _page([_memory(entry) for entry in _library(mission).list(query)], **page)


@_operation("Create or update a memory. A changed pin affects future interactive launch defaults.",
            dict(title=_text(120), text=_text(8192)), dict(memory_id=ID, stamp=DIGEST, pinned=FLAG), write=True)
def save_memory(mission, title, text, memory_id=None, stamp=None, pinned=None):
    if (memory_id is None) != (stamp is None):
        raise ValueError("Provide both memory_id and stamp when editing a memory.")
    library = _library(mission)
    if not memory_id:
        return _memory(library.create(title, text, pinned=bool(pinned)))
    original = library.get(memory_id)
    _check(_memory(original)["stamp"], stamp)
    return _memory(library.update(memory_id, title, text, expected=original, pinned=pinned))


@_operation("Delete a project memory at the reviewed revision.", dict(memory_id=ID, stamp=DIGEST), write=True)
def delete_memory(mission, memory_id, stamp):
    library = _library(mission)
    original = library.get(memory_id)
    _check(_memory(original)["stamp"], stamp)
    library.delete(memory_id, expected=original)
    return dict(deleted=True)


@_operation("List saved local workspace names, revisions and notes.", optional=PAGE)
def workspace_list(mission, **page):
    return _page(workspaces.list_workspaces(mission), **page)


@_operation("Create a named local workspace with empty notes.", dict(name=_text(workspaces.NAME_LIMIT)), write=True)
def workspace_create(mission, name):
    return workspaces.create(mission, name)


@_operation("Rename a workspace at its current revision.",
            dict(workspace=ID, revision=ID, name=_text(workspaces.NAME_LIMIT)), write=True)
def workspace_rename(mission, workspace, revision, name):
    return workspaces.rename(mission, workspace, name, revision)


@_operation("Replace workspace notes at the reviewed revision. An empty string clears the notes.",
            dict(workspace=ID, revision=ID, notes=dict(type="string", maxLength=workspaces.MEMORY_LIMIT)), write=True)
def workspace_notes(mission, workspace, revision, notes):
    return workspaces.save_memory(mission, workspace, notes, revision)


@_operation("Delete a workspace and its notes at the reviewed revision. Sessions remain available.",
            dict(workspace=ID, revision=ID), write=True)
def workspace_delete(mission, workspace, revision):
    workspaces.delete(mission, workspace, revision)
    return dict(deleted=True)


@_operation("Review the saved workspace and inbound controller before publication.", dict(controller=PEER, workspace=ID))
def workspace_offer(mission, controller, workspace):
    return workspace_sync.offer(mission, controller, workspace)


@_operation("Publish exactly the reviewed workspace version to the named controller.",
            dict(controller=PEER, workspace=ID, reviewed=DIGEST), write=True)
def workspace_publish(mission, controller, workspace, reviewed):
    return workspace_sync.publish(mission, controller, workspace, reviewed)


@_operation("Stop sharing a workspace with one controller.", dict(controller=PEER, workspace=ID), write=True)
def workspace_unpublish(mission, controller, workspace):
    workspace_sync.unpublish(mission, controller, workspace)
    return dict(unpublished=True)


@_operation("Contact a pinned worker to list its published workspace versions.", dict(worker=PEER))
def workspace_available(mission, worker):
    return dict(items=workspace_sync.available(mission, worker))


@_operation("Compare local and published notes on a pinned worker.", dict(worker=PEER, workspace=ID))
def workspace_preview(mission, worker, workspace):
    return workspace_sync.preview(mission, worker, workspace)


@_operation("Import the compared name and notes after checking both revisions.",
            dict(worker=PEER, workspace=ID, reviewed=DIGEST), write=True)
def workspace_pull(mission, worker, workspace, reviewed):
    return workspace_sync.pull(mission, worker, workspace, reviewed)


@_operation("Read saved remote workflow stages and coordinator recovery settings.", optional=PAGE)
def remote_runs(mission, **page):
    return dict(_page(remote_workflow.workflows(mission), **page), recovery=remote_workflow.recovery_settings(mission))


@_operation("Set recovery permission for a single run, or for this project when run_id is omitted.",
            dict(enabled=FLAG), dict(run_id=ID), write=True)
def set_recovery(mission, enabled, run_id=None):
    if run_id:
        return remote_workflow.set_recovery(mission, run_id, enabled)
    return remote_workflow.set_recovery_setting(mission, enabled)


@_operation("Check for interrupted workflows and restart opted-in coordinators.", write=True)
def recover(mission):
    return dict(results=remote_workflow.recover(mission))


_LAUNCH = dict(model=_text(256))
_OPTIONS = dict(prompt=_text(16384), title=_text(120), turns=_int(1, 40), minutes=_int(1, 60),
                template_id=TEMPLATE, endpoint=_text(512), workspace_id=ID, include_notes=FLAG,
                memory_ids=_array(ID, 0, 100), team_chat=FLAG, stream=FLAG, gpu_min_mib=_int(0, 1048576))


def _plan(mission, model, *, prompt=None, title="", turns=None, minutes=None, template_id=None,
          endpoint=providers.DEFAULT_ENDPOINT, workspace_id=None, include_notes=False, memory_ids=None,
          team_chat=False, stream=None, gpu_min_mib=None):
    """Only explicit memory IDs are attached. Owner credentials are never transport arguments."""
    context = _library(mission).render(memory_ids or [])
    if include_notes and not workspace_id:
        raise ValueError("Choose a workspace before including its notes.")
    workspace = workspaces.get(mission, workspace_id) if workspace_id else None
    notes = workspace["memory"] if include_notes else None
    commit = ci.revision(mission.repo, "HEAD")
    settings = dict(provider="local", endpoint=endpoint, model=model)
    if template_id:
        if stream is not None or prompt is not None or title or turns is not None or minutes is not None or gpu_min_mib is not None:
            raise ValueError("Use the saved workflow's tasks, title, turns and deadline.")
        template, stamp = agent_workflows.Templates(mission).read(template_id)
        settings.update(children=template["children"], strategy="workflow", needs=template["needs"],
                        limit=template["limit"], prompt=template["prompt"], agent_context=context, memory=notes)
        fleet.plan(**settings)
        settings.update(team_chat=team_chat, title=template["title"], lease=template["minutes"] * 60)
    else:
        if not prompt or not prompt.strip() or team_chat:
            raise ValueError("Provide a single task or select a saved template for team chat.")
        task = fleet.with_memory(prompt.strip(), None, context)
        agent.validate(prompt=fleet.with_memory(task, notes), limit=turns or 16, **settings)
        settings.update(prompt=task, title=title, limit=turns or 16, lease=(minutes or 30) * 60, chat=True,
                        memory=notes, gpu_min_mib=gpu_min_mib)
    if stream is not None:
        settings["stream"] = stream
    settings.update(workspace_id=workspace_id, expected_commit=commit)
    plan = dict(kind="workflow" if template_id else "agent", template_id=template_id,
                stamp=stamp if template_id else None, settings=settings)
    return dict(plan, token=_digest(plan))


@_operation("Review a local model launch for one task or saved graph, with explicit context and pinned HEAD.",
            _LAUNCH, _OPTIONS)
def plan_launch(mission, **options):
    return _plan(mission, **options)


@_operation("Start the exact plan returned by plan_launch. Pass the original arguments plus its token as reviewed.",
            dict(_LAUNCH, reviewed=DIGEST), _OPTIONS, write=True)
def launch(mission, reviewed, **options):
    plan = _plan(mission, **options)
    _check(plan["token"], reviewed)
    create = mission.launch_fleet if plan["kind"] == "workflow" else mission.launch_agent
    result = create(**plan["settings"])
    return {key: result[key] for key in ("id", "state", "commit", "children", "expires_at") if key in result}


@_operation("Read saved project activity after an opaque cursor.", optional=dict(cursor=_text(4096), limit=_int(1, 100)))
def events(mission, cursor=None, limit=50):
    from . import studio_events
    return studio_events.events(mission, cursor=cursor, limit=limit)


def _desktop(mission, session):
    from . import remote
    state = mission._owner.status(session)
    if state.get("mode") != "coding" or not remote.standalone(state):
        raise ValueError("Choose a standalone local coding desktop.")
    return state


@_operation("Review a standalone local desktop state before changing it.", dict(session=TASK))
def desktop_status(mission, session):
    state = _desktop(mission, session)
    result = {key: state.get(key) for key in ("id", "state", "paused", "pending_package",
                                              "started_at", "suspended_at", "resumed_at", "expires_at")}
    result["controlled"] = bool(state.get("operator"))
    reviewed = dict(result, operator=state.get("operator"), vm_pid=state.get("vm_pid"))
    return dict(result, token=_digest(reviewed))


_DESKTOP_REVIEW = dict(session=TASK, reviewed=DIGEST)


@_operation("Request suspension of a reviewed local desktop.", _DESKTOP_REVIEW, write=True)
def suspend(mission, session, reviewed):
    _check(desktop_status(mission, session)["token"], reviewed)
    mission.suspend(session)
    return dict(requested=True)


@_operation("Resume a reviewed local desktop within its original lease.", _DESKTOP_REVIEW, write=True)
def resume(mission, session, reviewed):
    _check(desktop_status(mission, session)["token"], reviewed)
    mission.suspend(session, resume=True)
    return dict(requested=True)


def _control(mission, session, control, op, **params):
    from . import coding
    state = _desktop(mission, session)
    if state["state"] != "running":
        raise ValueError("Choose a running local coding desktop.")
    actor = f"studio/{control}"
    if op != "take" and state.get("operator") != actor:
        raise ValueError("Take control of this desktop again.")
    result = coding.operator_action(mission._owner, session, actor, op, **params)
    if result.get("ok") is not True:
        raise ValueError(result.get("error", "Desktop rejected the action."))
    return dict(ok=True)


@_operation("Take short-lived exclusive input for a reviewed local desktop.", _DESKTOP_REVIEW, write=True)
def desktop_take(mission, session, reviewed):
    import secrets
    state = desktop_status(mission, session)
    _check(state["token"], reviewed)
    if state["controlled"]:
        raise ValueError("Desktop already controlled.")
    control = secrets.token_hex(16)
    _control(mission, session, control, "take")
    return dict(control=control)


_CONTROL = dict(session=TASK, control=ID)


@_operation("Release the current Studio input lease.", _CONTROL, write=True)
def desktop_release(mission, session, control):
    return _control(mission, session, control, "release")


@_operation("Send a key chord under the current Studio input lease.", dict(_CONTROL, key=_text(64)), write=True)
def desktop_key(mission, session, control, key):
    return _control(mission, session, control, "key", key=key)


@_operation("Type US keyboard characters under the current Studio input lease.",
            dict(_CONTROL, text=_text(256)), write=True)
def desktop_type(mission, session, control, text):
    return _control(mission, session, control, "type", text=text)


@_operation("Click desktop pixel coordinates under the current Studio input lease.",
            dict(_CONTROL, x=_int(0, 2**31 - 1), y=_int(0, 2**31 - 1)), write=True)
def desktop_click(mission, session, control, x, y):
    return _control(mission, session, control, "click", x=x, y=y)


@_operation("List pending local package, conversation and delegation requests.", optional=PAGE)
def pending_requests(mission, **page):
    return _page(_requests(mission.tasks()), **page)


def _requests(tasks):
    items = []
    for task in tasks:
        if task["state"] != "running":
            continue
        session = task["id"]
        if task.get("pending_package"):
            items.append(dict(session=session, kind="package", package=task["pending_package"],
                              request_id=task.get("request_id")))
        if task.get("delegation"):
            items.append(dict(session=session, kind="delegation", request_id=task["delegation"]["id"]))
        agent_info = task.get("agent") or {}
        if agent_info.get("conversation") and agent_info.get("state") == "question":
            items.append(dict(session=session, kind="question", turn=agent_info.get("reply_id")))
    return items


@_operation("Approve or deny the current request for a bundled offline package.",
            dict(session=TASK, package=_text(7, "(?:tree|ripgrep)"), request_id=ID, approve=FLAG), write=True)
def package_decide(mission, session, package, request_id, approve):
    state = mission._owner.status(session)
    if (state.get("mode") != "coding" or state["state"] != "running"
            or (state.get("pending_package"), state.get("request_id")) != (package, request_id)):
        raise ValueError("The package request changed. Review it again.")
    result = mission.decide(session, package, approve, request_id=request_id)
    if result.get("ok") is not True:
        raise ValueError(result.get("error", "Desktop rejected the package decision."))
    return result


def _ci_summary(row):
    summary = {key: row[key] for key in ("id", "commit", "state", "created_at")}
    return dict(summary, workflow=row["workflow"]["name"])


@_operation("List local CI runs with their workflow, revision and state.", optional=PAGE)
def ci_runs(mission, **page):
    return _page([_ci_summary(row) for row in mission.ci_runs()], **page)


@_operation("Read the status and job results of a local CI run.", dict(run_id=TASK))
def ci_status(mission, run_id):
    row = ci.CI(mission.repo, image=mission.image, state_dir=mission.state_dir).status(run_id)
    return dict(_ci_summary(row), jobs=row["jobs"], closed_at=row.get("closed_at"), error=row.get("error"))


@_operation("List locally registered worker names without contacting workers.", optional=PAGE)
def workers(mission, **page):
    from . import peers
    return _page([dict(name=name) for name in peers.names(mission)], **page)


@_operation("Read the local Agent Command Centre. Page sessions, requests and CI independently.",
            optional=dict(PAGE, request_offset=PAGE["offset"], ci_offset=PAGE["offset"], focus=TASK))
def command_overview(mission, offset=0, limit=50, request_offset=0, ci_offset=0, focus=None):
    tasks = mission.tasks()
    requests = _requests(tasks)
    attention = {item["session"] for item in requests}

    def order(task):
        priority = 0 if task["id"] in attention else 2 if task["state"] == "closed" else 1
        return priority, -(task.get("created_at") or 0), task["id"]

    tasks = sorted(tasks, key=order)
    if focus is not None:
        index = next((i for i, t in enumerate(tasks) if t["id"] == focus), None)
        if index is None:
            raise LookupError("The session is no longer in this project")
        offset = index // limit * limit
    sessions = _page(tasks, offset, limit)
    sessions["items"] = [dict(_session(t), title=(t.get("title") or "")[:256],
                              mode=t.get("mode"), paused=bool(t.get("paused")), attention=t["id"] in attention)
                         for t in sessions["items"]]
    return dict(sessions=sessions, requests=_page(requests, request_offset, limit),
                ci=ci_runs(mission, offset=ci_offset, limit=limit),
                active=sum(t["state"] == "running" for t in tasks))


# Connect can change who has access to a project. Existing private/write clients
# must opt in separately, and exported profiles never include these operations.
_DEVICE = dict(name=PEER, stamp=DIGEST)
_PROFILE = dict(profile_id=ID)
_OPERATIONS = _array(_text(64, "[a-z][a-z0-9_]*"), 1, 64)


@_operation("List active browser invitations and paired devices for this gateway, without codes or tokens.",
            optional=PAGE, admin=True)
def connect_browser_grants(mission, **page):
    from .remote import Gateway
    return _page(Gateway(mission).grants(), **page)


_PROVIDER = _text(9, "(?:local|openai|anthropic)")


@_operation("Issue a sensitive single-use browser Studio code for this project and Tailscale login.",
            dict(login=_text(254)), dict(minutes=_int(1, 480), session=TASK, reply=FLAG,
                                        view=FLAG, control=FLAG, manage=FLAG, files=FLAG, edit=FLAG,
                                        review=FLAG, apply=FLAG, terminal=FLAG, agent=FLAG,
                                        git=FLAG, index=FLAG, commit=FLAG, objectives=FLAG, branch=FLAG, publish=FLAG,
                                        backlog=FLAG, budget=FLAG, recover=FLAG, resources=FLAG,
                                        remember_days=_int(1, 30),
                                        provider=_PROVIDER,
                                        model=_text(256), endpoint=_text(512)), write=True, admin=True)
def connect_browser_invite(mission, login, minutes=30, session=None, model=None, endpoint=None,
                           provider=None, remember_days=None, **permissions):
    from .remote import Gateway
    scopes = ["studio", *(key for key, enabled in permissions.items() if enabled)]
    return Gateway(mission).invite(login, scopes=scopes, minutes=minutes, task=session,
                                   model=model, endpoint=endpoint, provider=provider,
                                   remember_days=remember_days)


@_operation("Summarize the projects and sessions shared with one Studio device.", dict(device=TASK), admin=True)
def connect_browser_dashboard(mission, device):
    from .remote import Gateway
    from .remote_studio import dashboard
    gateway = Gateway(mission)
    for grant in gateway.grants():
        if grant["id"] == device and "studio" in grant["scopes"]:
            return dashboard(gateway, device, grant["task"])
    raise LookupError("Unknown Studio device")


@_operation("Revoke a browser invitation or paired device by its grant ID.", dict(device=TASK),
            write=True, admin=True)
def connect_browser_revoke(mission, device):
    from .remote import Gateway
    Gateway(mission).revoke(device)
    return dict(revoked=True)


@_operation("List registered devices, permissions and review stamps.", optional=PAGE, admin=True)
def connect_devices(mission, **page):
    from .connect_devices import list_devices
    return _page(list_devices(mission), **page)


@_operation("Create or read this project's public peer certificate and fingerprint.", write=True, admin=True)
def connect_identity(mission):
    from . import peers
    cert, fingerprint = peers.identity(mission)
    return dict(certificate=peers._certificate(cert)[0], fingerprint=fingerprint)


@_operation("Register an inbound controller or supply a Tailscale IPv4 address for an outbound worker. "
            "Verify the fingerprint independently first.",
            dict(name=PEER, certificate=_text(16384), fingerprint=DIGEST),
            dict(address=_text(15), port=_int(1, 65535)), write=True, admin=True)
def connect_register(mission, name, certificate, fingerprint, address=None, port=None):
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from . import peers
    if address is None and port is not None:
        raise ValueError("Only outbound workers have a connection port")
    with TemporaryDirectory() as directory:
        path = Path(directory) / "certificate.pem"
        path.write_text(certificate, encoding="ascii")
        peers.register(mission, name, path, fingerprint, address=address, port=port or peers.PORT)
    return dict(registered=name)


@_operation("Test a reviewed worker connection with a pinned status request.", _DEVICE, write=True, admin=True)
def connect_probe(mission, name, stamp):
    from .connect_devices import check_worker
    return check_worker(mission, name, stamp)


@_operation("Replace a reviewed controller's Studio grant. Optionally limit it to one session.",
            dict(_DEVICE, operations=_OPERATIONS), dict(session=TASK), write=True, admin=True)
def connect_grant(mission, **fields):
    from .connect_devices import set_grant
    return set_grant(mission, **fields)


@_operation("Remove a reviewed controller's Studio grant only.", _DEVICE, write=True, admin=True)
def connect_clear_grant(mission, name, stamp):
    from .connect_devices import clear_grant
    clear_grant(mission, name, stamp)
    return dict(cleared=name)


@_operation("Revoke the reviewed registration and all its grants.", _DEVICE, write=True, admin=True)
def connect_revoke(mission, name, stamp):
    from .connect_devices import revoke_device
    revoke_device(mission, name, stamp)
    return dict(revoked=name)


@_operation("List local T3 Code and Solenta profiles and their review stamps.", admin=True)
def connect_profiles(mission):
    from .connect_profiles import list_profiles
    return list_profiles(mission)


@_operation("List eligible Studio operations and registered targets for client profiles.", admin=True)
def connect_choices(mission):
    from .connect_profiles import choices
    return choices(mission)


@_operation("Create a client profile or update it with its ID and reviewed stamp.",
            dict(name=_text(80), client=_text(7, "(?:t3|solenta)"), target=PEER, operations=_OPERATIONS,
                 allow_private=FLAG, allow_write=FLAG),
            dict(_PROFILE, session=TASK, stamp=DIGEST, repin=FLAG), write=True, admin=True)
def connect_save_profile(mission, profile_id=None, stamp=None, repin=False, **profile):
    from .connect_profiles import save_profile
    return save_profile(mission, profile, profile_id, stamp, repin=repin)


@_operation("Delete a reviewed profile. Already exported client settings remain in effect.",
            dict(_PROFILE, stamp=DIGEST), write=True, admin=True)
def connect_delete_profile(mission, profile_id, stamp):
    from .connect_profiles import delete_profile
    return delete_profile(mission, profile_id, stamp)


@_operation("Render the saved profile's MCP configuration without editing client settings.", _PROFILE, admin=True)
def connect_export(mission, profile_id):
    from .connect_profiles import export_profile
    return export_profile(mission, profile_id)


@_operation("Start the saved MCP command and check tool discovery. May contact its worker.",
            _PROFILE, dict(stamp=DIGEST), write=True, admin=True)
def connect_test(mission, profile_id, stamp=None):
    from .connect_profiles import test_profile
    return test_profile(mission, profile_id, stamp=stamp)


@_operation("Search tracked project paths for the browser editor.", optional=dict(
            query=dict(_text(512), minLength=0), offset=_int(0, 2**31 - 1)), admin=True)
def connect_files(mission, query="", offset=0):
    from . import remote_files
    return remote_files.files(mission, query, offset)


@_operation("Open a tracked text file and its current stamp.", dict(path=_text(4096)), admin=True)
def connect_read_file(mission, path):
    from . import remote_files
    return remote_files.read(mission, path)


@_operation("Save a tracked text file at a reviewed stamp without staging it.",
            dict(path=_text(4096), stamp=DIGEST, text=dict(_text(131072), minLength=0)), write=True, admin=True)
def connect_save_file(mission, path, stamp, text):
    from . import remote_files
    return remote_files.save(mission, path, stamp, text)


@_operation("Open, poll, write to or close a separate PTY in a running manual coding guest.",
            dict(session=TASK, action=_text(5, "(?:open|poll|write|close)")),
            dict(handle=_text(48, "[0-9a-f]{48}"), data=_text(4096)), admin=True, write=True)
def connect_guest_terminal(mission, session, action, handle="", data=""):
    from .remote_terminal import TerminalService
    # Persistent HTTP and MCP servers own the handle across calls.
    service = vars(mission).setdefault("_guest_terminals", TerminalService())
    return service.call(mission, "owner", session, action, handle, data)


_GIT_FILE = dict(path=_text(4096), staged=FLAG)
_GIT_MESSAGE = dict(message=_text(16384))


@_operation("List tracked Git changes and recent history.", optional=dict(offset=PAGE["offset"]), admin=True)
def connect_git_status(mission, offset=0):
    from . import remote_git
    return remote_git.status(mission, offset)


@_operation("Review a staged or unstaged file change.", _GIT_FILE, admin=True)
def connect_git_diff(mission, **args):
    from . import remote_git
    return remote_git.diff(mission, **args)


@_operation("Stage an unstaged change or unstage a staged change after review.",
            dict(_GIT_FILE, reviewed=DIGEST), admin=True, write=True)
def connect_git_update_index(mission, **args):
    from . import remote_git
    return remote_git.update_index(mission, **args)


@_operation("Review the staged patch, author and message before a local commit.", _GIT_MESSAGE, admin=True)
def connect_git_review_commit(mission, message):
    from . import remote_git
    return remote_git.review_commit(mission, message)


@_operation("Commit the reviewed index locally.", dict(_GIT_MESSAGE, reviewed=DIGEST), admin=True, write=True)
def connect_git_commit(mission, **args):
    from . import remote_git
    return remote_git.commit(mission, **args)


_AGENT_SETTINGS = dict(provider=_PROVIDER, model=_text(256), prompt=_text(16384),
                       turns=_int(1, 40), minutes=_int(1, 60))
_AGENT_OPTIONS = dict(endpoint=_text(512), title=dict(_text(120), minLength=0))


@_operation("Review an agent launch without accessing the provider.", _AGENT_SETTINGS, _AGENT_OPTIONS, admin=True)
def connect_plan_agent(mission, endpoint=None, title="", **args):
    from . import remote_models
    return remote_models.plan(mission, endpoint=endpoint, title=title, **args)


@_operation("Launch a reviewed agent using the owner vault for hosted inference.",
            dict(_AGENT_SETTINGS, reviewed=DIGEST), _AGENT_OPTIONS, admin=True, write=True)
def connect_launch_agent(mission, endpoint=None, title="", **args):
    from . import remote_models
    return remote_models.launch(mission, endpoint=endpoint, title=title, **args)


_OBJECTIVE = dict(title=_text(120), goal=_text(4096), assignments=_array(_text(1536), 0, 4),
                  strategy=_text(8, "(parallel|sequence)"), turns=_int(3, 40), minutes=_int(1, 60),
                  provider=_PROVIDER, model=_text(256))
_OBJECTIVE_OPTIONS = dict(queue=FLAG, repair=FLAG, branch=FLAG, endpoint=_text(512), workflow=dict(_text(105), minLength=0),
                          workers=_array(_text(63, "[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}"), 0, 8))


@_operation("List recent objectives in this project.", optional=dict(offset=PAGE["offset"]), admin=True)
def connect_objectives(mission, offset=0):
    from . import objectives
    return objectives.listing(mission, offset)


@_operation("Read the assigned team and CI progress for one objective.", dict(session=TASK), admin=True)
def connect_objective(mission, session):
    from . import objectives
    return objectives.detail(mission, session)


@_operation("Review a team, commit and optional Linux or Windows CI workflow before launch.",
            _OBJECTIVE, _OBJECTIVE_OPTIONS, admin=True)
def connect_plan_objective(mission, **settings):
    from . import objectives
    return objectives.plan(mission, **settings)


@_operation("Launch a reviewed team and automatically check its export if a workflow was selected.",
            dict(_OBJECTIVE, reviewed=DIGEST), _OBJECTIVE_OPTIONS, admin=True, write=True)
def connect_start_objective(mission, **settings):
    from . import objectives
    return objectives.start(mission, **settings)


@_operation("Ask the objective coordinator to stop its team or CI run.", dict(session=TASK), admin=True, write=True)
def connect_cancel_objective(mission, session):
    from . import objectives
    return objectives.cancel(mission, session)


@_operation("Review the pinned export and copy a local pull request draft.", dict(session=TASK), admin=True)
def connect_objective_review(mission, session):
    from . import objectives
    return objectives.review(mission, session)


@_operation("Dispatch the oldest approved objective if capacity permits.", admin=True, write=True)
def connect_dispatch_objectives(mission):
    from . import objective_queue
    return dict(pending=objective_queue.tick(mission._owner.tasks / "objectives"))


_PUBLICATION = dict(session=TASK, title=_text(255), body=dict(_text(32768), minLength=0))


@_operation("Review a verified branch and pull request at the owner-configured destination.",
            _PUBLICATION, admin=True)
def connect_plan_publish(mission, **settings):
    from . import objective_delivery
    return objective_delivery.prepare(mission, **settings)


@_operation("Publish a separately approved branch and pull request.", dict(_PUBLICATION, reviewed=DIGEST),
            admin=True, write=True)
def connect_publish(mission, **settings):
    from . import objective_delivery
    return objective_delivery.publish(mission, **settings)


@_operation("Show queued approvals in dispatch order and the project pause state.", admin=True)
def connect_backlog(mission):
    from . import objective_backlog
    return objective_backlog.status(mission)


@_operation("Pause or resume queue dispatch, or move an approved objective first.",
            dict(revision=DIGEST, action=_text(6, "(pause|resume|first)")),
            dict(session=dict(_text(24), minLength=0)), admin=True, write=True)
def connect_update_backlog(mission, **settings):
    from . import objective_backlog
    return objective_backlog.update(mission, **settings)


@_operation("Review a checkpoint from an interrupted objective.", dict(session=TASK), admin=True)
def connect_plan_resume_objective(mission, session):
    from . import objective_resume
    return objective_resume.plan(mission, session)


@_operation("Recover the reviewed objective without launching another team.",
            dict(session=TASK, reviewed=DIGEST), admin=True, write=True)
def connect_resume_objective(mission, session, reviewed):
    from . import objective_resume
    return objective_resume.resume(mission, session, reviewed)


@_operation("Read the managed agent spending limits and project accounting in USD.", admin=True)
def connect_budget(mission):
    from . import studio_budget
    return studio_budget.status(mission)


_LIMITS = {key: dict(_text(15), minLength=0) for key in ("limit", "agent_limit")}


@_operation("Review project and per-agent USD limits. Empty strings disable the respective limits.",
            _LIMITS, admin=True)
def connect_plan_budget(mission, **settings):
    from . import studio_budget
    return studio_budget.plan(mission, **settings)


@_operation("Apply reviewed spending limits without resetting prior usage.",
            dict(_LIMITS, reviewed=DIGEST), admin=True, write=True)
def connect_set_budget(mission, **settings):
    from . import studio_budget
    return studio_budget.configure(mission, **settings)


_PRICE = dict(provider=_text(9, "(local|openai|anthropic|device|peer)"), model=_text(256),
              input=_text(15), output=_text(15))
_CACHE_PRICES = dict(cached=_text(15), write_5m=_text(15), write_1h=_text(15))


@_operation("Review a complete model price schedule in USD per million tokens.",
            _PRICE, _CACHE_PRICES, admin=True)
def connect_plan_prices(mission, **settings):
    from . import studio_budget
    return studio_budget.price_review(mission, **settings)


@_operation("Set the reviewed project token prices used by the spending limits.",
            dict(_PRICE, reviewed=DIGEST), _CACHE_PRICES, admin=True, write=True)
def connect_set_prices(mission, reviewed, **settings):
    from . import studio_budget, usage
    plan = studio_budget.price_review(mission, **settings)
    _check(plan["token"], reviewed)
    usage.save_prices(mission, plan["provider"], plan["model"], plan["rates"], expected=plan["current"])
    return dict(provider=plan["provider"], model=plan["model"], rates=plan["rates"])


@_operation("Read Kazeni's allocated disk space by category and project, and the cleanup policy.", admin=True)
def connect_storage(mission):
    from . import storage
    return storage.status(mission._owner.tasks.parent, mission.repo)


@_operation("Review files of finished work that can be removed from Kazeni's state. Changes nothing.",
            optional=dict(days=_int(0, 3650)), admin=True)
def connect_plan_reclaim(mission, days=30):
    from . import storage
    return storage.plan(mission._owner.tasks.parent, days)


@_operation("Remove the item IDs of a reviewed reclaim plan. Items that changed or are in use are skipped.",
            dict(items=_array(DIGEST, 0, 256), days=_int(0, 3650), expires_at=_int(0, 2**53), reviewed=DIGEST),
            admin=True, write=True)
def connect_reclaim(mission, **settings):
    from . import storage
    return storage.reclaim(mission._owner.tasks.parent, **settings)


@_operation("Set automatic cleanup of regenerable files at the policy stamp from connect_storage.",
            dict(enabled=FLAG, free_mib=_int(1024, 1048576), days=_int(1, 3650), stamp=DIGEST),
            admin=True, write=True)
def connect_storage_policy(mission, **settings):
    from . import storage
    return storage.set_policy(mission._owner.tasks.parent, **settings)
