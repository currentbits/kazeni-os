"""Authenticated Studio access to a registered worker over the pinned peers TLS protocol.

The worker owner grants an inbound controller registration an explicit list of
Studio operations with ``kazeni peers grant-studio``. The grant is separate from
the desktop SCOPES, CI and agent grants, and nothing is inferred from them.

Only operations on the worker's own local state are eligible (``ALLOWLIST``).
Operations that contact other workers, accept remote dispatch IDs, attach
context, launch agents or write to the repository are never available here.
A grant with ``session`` confines access to one 24-hex local session and to the
operations that require that session.

``RemoteOps`` is the controller side. It has the ``SPECS`` / ``call`` shape of
``kazeni.studio_ops`` so ``studio_api.Service(mission, ops=RemoteOps(...))``
works unchanged.
"""
import re

from . import peers, studio_api, studio_ops

DISCOVER = "studio_ops"
CALL = "studio_call"
OPS = (DISCOVER, CALL)

# Local worker operations a controller may be granted. Everything else is refused.
ALLOWLIST = ("sessions", "capacity", "events", "conversation", "reply", "preview", "patch", "team", "broadcast",
             "cancel", "git_status", "git_diff", "workflows", "validate_workflow")
# Operations a session-scoped grant may hold. Each requires the session argument and
# touches only that session. Cancel (a fleet cancel stops its members), team reads and
# broadcasts reach other sessions, so they and every listing stay unscoped.
SESSION_OPERATIONS = ("conversation", "reply", "preview", "patch")
TASK_ID = re.compile(r"[0-9a-f]{24}")

DENIED = "Permission denied"
INVALID = "Invalid request"
MISSING = "Not found"
FAILED = "Worker request failed"


def _local_events(mission, spec, arguments):
    """The canonical studio_ops.events page without remote dispatch items. Same schema and cursor."""
    result = studio_ops.call(mission, "events", arguments, allow_write=spec["write"], allow_private=spec["private"])
    return dict(result, items=[item for item in result["items"] if item.get("kind") != "dispatch"])


def _local_sessions(mission, offset=0, limit=50):
    """Like studio_ops.sessions, without saved remote dispatch IDs."""
    items = sorted((studio_ops._session(task) for task in mission.tasks()),
                   key=lambda x: x["created_at"] or 0, reverse=True)
    return studio_ops._page(items, offset=offset, limit=limit)


def local_specs():
    return dict(studio_ops.SPECS)


def _validate(spec, arguments):
    fields = spec["required"] | spec["optional"]
    if (not isinstance(arguments, dict) or not set(spec["required"]) <= arguments.keys() <= fields.keys()
            or any(not studio_ops._valid(value, fields[name]) for name, value in arguments.items())):
        raise ValueError("Invalid arguments")


def _narrow(name, spec, session):
    """Copy a spec; the session argument accepts only local IDs, or exactly the granted one."""
    spec = dict(spec, required=dict(spec["required"]), optional=dict(spec["optional"]))
    if "session" in spec["required"]:
        pattern = re.escape(session) if session else "[0-9a-f]{24}"
        spec["required"]["session"] = dict(type="string", minLength=24, maxLength=24, pattern=f"^{pattern}$")
    return spec


def check_grant(grant):
    """Validate a stored or requested grant. Raises ValueError."""
    if not isinstance(grant, dict) or set(grant) != {"operations", "session"}:
        raise ValueError("Invalid Studio grant")
    operations, session = grant["operations"], grant["session"]
    if (not isinstance(operations, list) or not operations or len(set(operations)) != len(operations)
            or not all(isinstance(op, str) and op in ALLOWLIST for op in operations)):
        raise ValueError("Grant only these Studio operations: " + ", ".join(ALLOWLIST))
    if session is not None:
        if not isinstance(session, str) or not TASK_ID.fullmatch(session):
            raise ValueError("Expected a 24-character local session ID")
        if not set(operations) <= set(SESSION_OPERATIONS):
            raise ValueError("A session grant allows only: " + ", ".join(SESSION_OPERATIONS))
    return grant


def make_grant(operations, session=None):
    if isinstance(operations, str):
        raise ValueError("Expected a list of operations")
    return check_grant(dict(operations=sorted(set(operations)), session=session))


# -- worker side -----------------------------------------------------------------

class _GrantOps:
    """The ops object the worker's studio_api.Service sees: granted operations only."""

    def __init__(self, grant, allowed):
        self.grant = grant
        self.allowed = allowed
        specs = local_specs()
        self.SPECS = {name: _narrow(name, specs[name], grant["session"])
                      for name in ALLOWLIST if name in grant["operations"] and name in specs}

    def call(self, mission, operation_name, arguments, *, allow_write=False, allow_private=False):
        # Recheck the registration and grant immediately before running anything.
        if not self.allowed() or operation_name not in self.SPECS:
            raise PermissionError(DENIED)
        spec = self.SPECS[operation_name]
        if (spec["write"] and allow_write is not True) or (spec["private"] and allow_private is not True):
            raise PermissionError(DENIED)
        _validate(spec, arguments)
        session = self.grant["session"]
        if session is not None and arguments.get("session") != session:
            raise PermissionError(DENIED)
        if "session" in arguments and not TASK_ID.fullmatch(arguments["session"]):
            raise PermissionError(DENIED)
        if operation_name == "events":
            return _local_events(mission, spec, arguments)
        if operation_name == "sessions":
            if mission._owner.task_id or mission._owner.coding:
                raise PermissionError(DENIED)
            return _local_sessions(mission, **arguments)
        return studio_ops.call(mission, operation_name, arguments,
                               allow_write=spec["write"], allow_private=spec["private"])


def _error(exc):
    if isinstance(exc, studio_api.RequestError):
        return DENIED if exc.status == 404 else FAILED
    if isinstance(exc, PermissionError):
        return DENIED
    if isinstance(exc, LookupError) and not isinstance(exc, (IndexError, KeyError)):
        return MISSING
    if isinstance(exc, ValueError):
        return INVALID
    return FAILED


def handle(mission, request, entry, allowed):
    """Serve one authenticated Studio request. Errors are generic by design."""
    try:
        grant = check_grant(entry.get("studio"))
    except ValueError:
        return dict(ok=False, error=DENIED)
    if not allowed():
        return dict(ok=False, error=DENIED)
    ops = _GrantOps(grant, allowed)
    op = request.get("op")
    if op == DISCOVER:
        if set(request) != {"op"}:
            return dict(ok=False, error=INVALID)
        return dict(ok=True, session=grant["session"],
                    operations=[dict(name=name, write=spec["write"], private=spec["private"])
                                for name, spec in ops.SPECS.items()])
    if op != CALL or set(request) != {"op", "operation", "arguments"}:
        return dict(ok=False, error=INVALID)
    name = request["operation"]
    if not isinstance(name, str) or name not in ops.SPECS:
        return dict(ok=False, error=DENIED)
    flags = list(ops.SPECS.values())
    try:
        service = studio_api.Service(mission, ops=ops, allow_write=any(s["write"] for s in flags),
                                     allow_private=any(s["private"] for s in flags))
        result, _ = service.call(name, request["arguments"])
    except Exception as exc:  # noqa: BLE001 - every failure becomes a generic category
        return dict(ok=False, error=_error(exc))
    return dict(ok=True, result=result)


# -- controller side ---------------------------------------------------------------

class RemoteOps:
    """Studio operations on one registered worker, pinned to its registration at creation.

    ``SPECS`` lists only operations that the worker reports as granted, that are on the
    local allowlist and whose flags match the local registry. Any change to the worker's
    registration (address, port, certificate or re-registration) makes every call fail.
    """

    def __init__(self, mission, worker, *, expected_generation=None):
        self.mission = mission
        self.worker = worker
        self._entry = peers._worker(mission, worker)
        if expected_generation is not None and (
                not isinstance(expected_generation, str) or not re.fullmatch("[0-9a-f]{32}", expected_generation)
                or self._entry.get("generation") != expected_generation):
            raise PermissionError("The worker registration changed. Review the device and update the profile.")
        reply = self._request({"op": DISCOVER})
        if reply == dict(ok=False, error=DENIED):
            raise PermissionError("The worker has not granted Studio access")
        operations, session = reply.get("operations"), reply.get("session")
        if (reply.get("ok") is not True or set(reply) != {"ok", "operations", "session"}
                or not isinstance(operations, list) or len(operations) > len(ALLOWLIST)
                or not (session is None or isinstance(session, str) and TASK_ID.fullmatch(session))):
            raise OSError("The worker returned an invalid Studio grant")
        specs = local_specs()
        self.session = session
        self._discovery = reply
        self.SPECS = {}
        for item in operations:
            if not isinstance(item, dict) or set(item) != {"name", "write", "private"}:
                raise OSError("The worker returned an invalid Studio grant")
            name = item["name"]
            if (name in ALLOWLIST and name in specs and name not in self.SPECS
                    and item["write"] is specs[name]["write"] and item["private"] is specs[name]["private"]
                    and (session is None or name in SESSION_OPERATIONS)):
                self.SPECS[name] = _narrow(name, specs[name], session)

    def verify_grant(self):
        """A viewer must discard its cached state when the worker changes the grant."""
        if self._request({"op": DISCOVER}) != self._discovery:
            raise PermissionError("The Studio grant changed. Reopen the worker to review access.")

    def _request(self, request):
        return peers.call(self.mission, self.worker, request, expected_entry=self._entry)

    def call(self, mission, operation_name, arguments, *, allow_write=False, allow_private=False):
        if not isinstance(operation_name, str) or operation_name not in self.SPECS:
            raise LookupError("Unknown Studio operation")
        spec = self.SPECS[operation_name]
        if spec["write"] and allow_write is not True:
            raise PermissionError("Studio writes are disabled")
        if spec["private"] and allow_private is not True:
            raise PermissionError("Private Studio data is disabled")
        try:
            _validate(spec, arguments)
        except ValueError:
            raise ValueError(f"Invalid arguments for {operation_name}. Check the Studio tool schema.") from None
        reply = self._request({"op": CALL, "operation": operation_name, "arguments": arguments})
        if reply.get("ok") is True and set(reply) == {"ok", "result"}:
            return reply["result"]
        error = reply.get("error") if set(reply) == {"ok", "error"} and reply.get("ok") is False else None
        if error == DENIED:
            raise PermissionError("The worker refused this Studio operation")
        if error == INVALID:
            raise ValueError("The worker rejected the Studio arguments")
        if error == MISSING:
            raise LookupError("The worker could not find that Studio item")
        raise OSError("The worker could not complete the Studio operation")
