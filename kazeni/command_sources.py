"""Read the Command Centre's local project or an explicitly opened worker."""
import re

from . import connect_devices, peers, studio_api

PAGE_SIZE = 100


def local_page(service, offset, focus=None):
    args = dict(offset=offset, limit=PAGE_SIZE)
    if focus:
        args["focus"] = focus
    board = service.call("command_overview", args)[0]
    requests = board["requests"]
    # Don't hide outstanding decisions behind the session history's pagination.
    for start in range(PAGE_SIZE, requests["total"], PAGE_SIZE):
        requests["items"].extend(service.call("pending_requests", dict(offset=start, limit=PAGE_SIZE))[0]["items"])
    devices = connect_devices.list_devices(service.mission)
    board["workers"] = [row for row in devices if row["role"] == "worker"]
    return board


def open_worker(mission, device):
    """Check the selected registration again before the first network call."""
    name = device["name"]
    entry = peers._worker(mission, name)
    if connect_devices._stamp(name, entry) != device["stamp"] or not entry.get("generation"):
        raise PermissionError("Registration changed or missing its ID. Review it in Kazeni Connect.")
    service = studio_api.Service(mission, worker=name, worker_generation=entry["generation"],
                                 allow_private=True, allow_write=True)
    return service, worker_page(service, 0, verify=False)


def worker_page(service, offset, *, verify=True):
    if verify:
        service.ops.verify_grant()
    # A grant for just one session deliberately has no listing permission.
    session = service.ops.session
    if session:
        if not {"conversation", "preview"}.intersection(service.specs):
            raise PermissionError("This grant does not include conversation or preview access.")
        return dict(total=1, offset=0, items=[dict(id=session, state="scoped", title="Granted session")])
    if "sessions" not in service.specs:
        raise PermissionError("The worker must grant sessions or allow access to a single session.")
    page = service.call("sessions", dict(offset=offset, limit=PAGE_SIZE))[0]
    if (not isinstance(page, dict) or type(page.get("offset")) is not int or page["offset"] != offset
            or type(page.get("total")) is not int or not 0 <= page["total"] < 2**31
            or not isinstance(page.get("items"), list) or len(page["items"]) > PAGE_SIZE):
        raise ValueError("Invalid worker session page")
    seen = set()
    rows = []
    for row in page["items"]:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not re.fullmatch("[0-9a-f]{24}", row["id"]) or row["id"] in seen
                or not isinstance(row.get("state"), str) or row.get("kind") != "local"):
            raise ValueError("Invalid worker session")
        seen.add(row["id"])
        rows.append(dict(id=row["id"], state=row["state"][:32], chat=row.get("chat") is True,
                         attention=row.get("agent_state") == "question"))
    return dict(total=page["total"], offset=offset, items=rows)
