"""Project-bound MCP connection for compute pool previews and opt-in tasks."""
import json
import math
import re

from . import agent_dispatch, gpu, host_pressure, mcp
from .controller import TASK_ID


_TOOL_NAME = "kazeni_pool_preview"
_TOOL = {
    "name": _TOOL_NAME,
    "description": "Preview compute placement for the project bound to this connection.",
    "inputSchema": mcp._schema(),
    "annotations": {"readOnlyHint": True},
}

_WORKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}")
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_REQUEST_ID = agent_dispatch.DISPATCH_ID
_STATES = {
    "queued": "Waiting for pool capacity",
    "checking": "Checking original worker",
    "running": "Pool task running",
    "cancelling": "Cancellation requested",
    "finished": "Pool task finished",
    "cancelled": "Pool task cancelled",
    "expired": "Pool task expired",
    "failed": "Pool task failed",
    "blocked": "Pool task blocked",
}
_DECISION_REASONS = {
    "blocked": "Placement is blocked",
    "local": "Local capacity available",
    "remote": "Worker capacity available",
    "wait": "No eligible destination has capacity",
}
# Only publish exact, fixed messages. Capacity reports can contain peer text,
# and local admission failures can include paths or other private details.
_PUBLIC_REASONS = frozenset({
    *_DECISION_REASONS.values(),
    *_STATES.values(),
    *host_pressure.REASONS.values(),
    "Scheduler busy. Preview again.",
    "Worker owner paused agent dispatch",
    "Worker HEAD differs from controller HEAD",
    "Worker HEAD is not granted",
    "Unsupported pool capability",
    "Unsupported pool operations",
    "Worker policy changed. Review again.",
    "Grant concurrency limit reached",
    "Worker scheduler state unavailable",
    "Project commit changed. Review the pool again or use --local-only.",
    "Uncommitted changes would be omitted. Review HEAD and use --committed-only.",
    "Local scheduler state unavailable",
    "Malformed worker capacity",
    "Malformed worker GPU capacity",
    "No GPU meets the task requirements",
    "No matching GPU is free to reserve",
    "Worker capacity is stale",
    "Worker has no available slots",
    "Worker is incompatible",
    "Worker is not approved",
})
_JOB_REASONS = frozenset({
    *_PUBLIC_REASONS,
    "Waiting for placement",
    "Local session unavailable. Check the original session.",
    "Worker confirmed no launch",
    "Original worker confirmed no launch. Checking other capacity.",
    "Cancellation pending",
    "Placement deadline reached",
    "Placement approval changed",
    "Project changed before placement",
    "Starting local session",
    "Waiting for a local supervisor slot",
    "Check the local model, credentials and VM image",
    "Cancelled before placement",
    "Could not recheck placement approval or capacity",
    *(f"{location} session {state}" for location in ("Local", "Worker") for state in ("queued", "running")),
    *(f"{location} task {state}" for location in ("Local", "Worker")
      for state in ("finished", "failed", "cancelled")),
})
_JOB_ERRORS = frozenset({
    "Review and enable task placement for this commit and local model",
    "Review uncommitted changes before submitting a task",
    "Too many pending placement requests",
    "Request ID already belongs to a different assignment",
    "This request has no completed patch",
})

_ID_SCHEMA = {"type": "string", "pattern": "^[0-9a-f]{32}$",
              "description": "Stable client-generated request ID. Reuse it to retry the same submission."}
_SUBMIT = mcp._schema(
    request_id=_ID_SCHEMA,
    commit={"type": "string", "pattern": f"^{_COMMIT.pattern}$", "description": "Reviewed full Git commit."},
    prompt={"type": "string", "minLength": 1, "maxLength": agent_dispatch.PROMPT_BYTES,
            "description": "Coding assignment, up to 16 KiB in UTF-8."},
    title={"type": "string", "maxLength": agent_dispatch.TITLE_CHARS, "default": ""},
    local_only={"type": "boolean", "default": False, "description": "Skip all remote workers."},
    committed_only={"type": "boolean", "default": False,
                    "description": "Explicitly acknowledge that uncommitted changes will be omitted."},
    gpu_policy={"type": "string", "enum": list(gpu.POLICIES), "default": "any"},
    min_vram_mib={"type": "integer", "minimum": 0, "maximum": gpu.MAX_MIB, "default": 0},
    timeout={"type": "integer", "minimum": 1, "maximum": 3600, "default": 600,
             "description": "Placement deadline in seconds."},
)
_SUBMIT["required"] = ["commit", "prompt", "request_id"]
_TASK_TOOLS = {
    "kazeni_pool_submit": ("submit", "Submit a coding task for the reviewed commit.", _SUBMIT),
    "kazeni_pool_status": ("status", "Read a pool task's state.", mcp._schema(request_id=_ID_SCHEMA)),
    "kazeni_pool_list": ("records", "List pool tasks for this project.", mcp._schema()),
    "kazeni_pool_cancel": ("cancel", "Request cancellation of a pool task.", mcp._schema(request_id=_ID_SCHEMA)),
    "kazeni_pool_patch": ("patch", "Fetch a finished task's verified patch for review.",
                          mcp._schema(request_id=_ID_SCHEMA)),
}


def _matching(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _reason(value, fallback, allowed=_PUBLIC_REASONS):
    return value if isinstance(value, str) and value in allowed else fallback


def _available(value):
    return value if type(value) is int and value >= 0 else None


def _age(value):
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and math.isfinite(value) and value >= 0:
        return value
    return None


def _summary(preview):
    decision = preview["decision"]
    workers = []
    for row in preview["workers"]:
        eligible = row.get("eligible") is True
        workers.append({
            "worker": _matching(row.get("worker"), _WORKER_NAME),
            "available": _available(row.get("available")),
            "eligible": eligible,
            "reason": _reason(row.get("reason"),
                              "Worker capacity available" if eligible else "Worker is ineligible"),
            "age_s": _age(row.get("age_s")),
        })
    return {
        "decision": decision,
        "worker": _matching(preview.get("worker"), _WORKER_NAME),
        "reason": _reason(preview.get("reason"), _DECISION_REASONS[decision]),
        "commit": _matching(preview.get("commit"), _COMMIT),
        "dirty": preview.get("dirty") if type(preview.get("dirty")) is bool else None,
        "local": {"available": _available(preview["local"].get("available"))},
        "workers": workers,
    }


def _arguments(params, schema):
    args = params.get("arguments", {})
    if (params.keys() - {"name", "arguments"} or not isinstance(args, dict)
            or args.keys() - schema["properties"].keys() or set(schema["required"]) - args.keys()):
        raise mcp._Invalid("Supply only the arguments listed for this tool")
    if "request_id" in args and not _matching(args["request_id"], _REQUEST_ID):
        raise mcp._Invalid("request_id must be 32 lowercase hexadecimal characters")
    return args


def _submit_options(args):
    if not _matching(args["commit"], _COMMIT):
        raise mcp._Invalid("Supply the reviewed full Git commit")
    prompt, title = args["prompt"], args.get("title", "")
    if not isinstance(prompt, str) or not prompt.strip():
        raise mcp._Invalid("Enter a coding assignment of up to 16 KiB in UTF-8")
    try:
        length = len(prompt.encode())
    except UnicodeEncodeError:
        raise mcp._Invalid("Enter a coding assignment in UTF-8") from None
    if length > agent_dispatch.PROMPT_BYTES:
        raise mcp._Invalid("Enter a coding assignment of up to 16 KiB in UTF-8")
    if not isinstance(title, str) or len(title) > agent_dispatch.TITLE_CHARS or (title and not title.isprintable()):
        raise mcp._Invalid("Use a single-line title of up to 120 characters")
    if any(type(args.get(flag, False)) is not bool for flag in ("local_only", "committed_only")):
        raise mcp._Invalid("local_only and committed_only must be booleans")
    timeout = args.get("timeout", 600)
    if type(timeout) is not int or not 1 <= timeout <= _SUBMIT["properties"]["timeout"]["maximum"]:
        raise mcp._Invalid("timeout must be between 1 and 3600 seconds")
    try:
        gpu.validate(args.get("gpu_policy", "any"), args.get("min_vram_mib", 0))
    except ValueError as exc:
        raise mcp._Invalid(str(exc)) from None  # GPU validation uses fixed messages.
    return {key: value for key, value in args.items() if key not in ("request_id", "prompt")}


def _record(result, expected=None):
    request_id = _matching(result.get("id"), _REQUEST_ID)
    state = result.get("state")
    commit = _matching(result.get("commit"), _COMMIT)
    if not request_id or (expected is not None and request_id != expected) or not commit or state not in _STATES:
        raise ValueError("Invalid pool task record")
    title = result.get("title")
    record = {
        "id": request_id, "commit": commit, "state": state,
        "worker": _matching(result.get("worker"), _WORKER_NAME),
        "reason": _reason(result.get("reason"), _STATES[state], _JOB_REASONS),
        "local_reason": _reason(result.get("local_reason"), None),
        "title": title if isinstance(title, str) and title.isprintable() and len(title) <= agent_dispatch.TITLE_CHARS else "",
        "created_at": _age(result.get("created_at")), "deadline": _age(result.get("deadline")),
        "position": _available(result.get("position")), "task": _matching(result.get("task"), TASK_ID),
    }
    stamp = _age(result.get("last_worker_reply_at"))
    if stamp is not None:
        record["last_worker_reply_at"] = stamp
    return record


def _patch(result, request_id):
    commit = _matching(result.get("commit"), _COMMIT)
    size, patch, stale = result.get("size"), result.get("patch"), result.get("stale")
    digest = _matching(result.get("sha256"), agent_dispatch.FINGERPRINT)
    if (result.get("id") != request_id or not commit or not digest or type(size) is not int
            or not 0 <= size <= agent_dispatch.PATCH_LIMIT or not isinstance(patch, str)
            or len(patch) > size or len(patch.encode("utf-8")) != size or type(stale) is not bool):
        raise ValueError("Invalid pool patch result")
    return dict(id=request_id, commit=commit, worker=_matching(result.get("worker"), _WORKER_NAME),
                sha256=digest, size=size, patch=patch, stale=stale)


class _Server(mcp.Server):
    def __init__(self, mission, *, tasks):
        super().__init__(mission)
        self.tools = {_TOOL_NAME: _TOOL}
        self.instructions = "Preview compute placement for the project selected when this server started."
        if tasks:
            self.instructions += " Submit, follow, cancel or fetch the reviewed patch for explicit pool tasks."
            for name, (action, description, schema) in _TASK_TOOLS.items():
                # Looking up an existing assignment can also resume its placement or reconciliation.
                annotations = dict(readOnlyHint=False, openWorldHint=True,
                                   destructiveHint=action == "cancel", idempotentHint=True)
                self.tools[name] = dict(name=name, description=description, inputSchema=schema,
                                        annotations=annotations)

    def _tools_call(self, params):
        name = params.get("name")
        if not isinstance(name, str) or name not in self.tools:
            raise mcp._ProtocolError(mcp.INVALID_PARAMS, "Unknown tool")
        if name != _TOOL_NAME:
            return self._task_call(name, params)
        if params.keys() - {"name", "arguments"} or params.get("arguments", {}) != {}:
            return mcp._tool_error("Preview takes no arguments")
        try:
            from .compute_pool import preview

            return self._object_result(_summary(preview(self.controller)))
        except Exception:  # noqa: BLE001 - preview failures can include private details
            return mcp._tool_error("Pool preview unavailable")

    def _task_call(self, name, params):
        action, _, schema = _TASK_TOOLS[name]
        try:
            args = _arguments(params, schema)
            options = _submit_options(args) if action == "submit" else None
        except mcp._Invalid as exc:
            return mcp._tool_error(str(exc))

        try:
            from . import pool_jobs

            if action == "records":
                return self._object_result([_record(row) for row in pool_jobs.records(self.controller)], key="tasks")
            request_id = args["request_id"]
            if action == "submit":
                result = pool_jobs.submit(self.controller, request_id, args["prompt"], **options)
            else:
                result = getattr(pool_jobs, action)(self.controller, request_id)
            if action == "patch":
                # The verified byte bound allows more JSON bytes when text needs escaping.
                patch = _patch(result, request_id)
                response = {"content": [{"type": "text", "text": json.dumps(patch, ensure_ascii=False)}],
                            "isError": False}
                if self._structured():
                    response["structuredContent"] = patch
                return response
            record = _record(result, request_id)
            if action == "submit" and record["commit"] != args["commit"]:
                raise ValueError("Invalid pool task base commit")
            return self._object_result(record)
        except LookupError:
            return mcp._tool_error("Unknown pool task")
        except ValueError as exc:
            return mcp._tool_error(_reason(str(exc), "Pool task operation unavailable", _JOB_ERRORS))
        except Exception:  # noqa: BLE001 - job failures can include private details
            return mcp._tool_error("Pool task operation unavailable")


def serve_stdio(mission, stdin=None, stdout=None, *, tasks=False):
    """Serve the mission's preview by default and task tools when explicitly enabled."""
    mcp.serve_stdio(_Server(mission, tasks=tasks), stdin, stdout)
