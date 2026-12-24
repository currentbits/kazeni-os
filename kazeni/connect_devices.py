"""Local snapshots and reviewed mutations for the Connect device manager."""
import hashlib
import json

from . import peers, studio_peer
from .controller import atomic


def _stamp(name, entry):
    # Include the registration generation and the exact saved grants, including
    # permissions managed in other panels or by the CLI.
    payload = json.dumps([name, entry], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def list_devices(mission):
    directory = peers._directory(mission)
    with peers._lock(directory):
        entries = peers._registry(directory)
    return [
        dict(name=name, role="controller" if entry["address"] is None else "worker",
             fingerprint=entry["fingerprint"], address=entry["address"], port=entry["port"],
             scopes=entry["scopes"], studio=entry.get("studio"), has_ci=bool(entry.get("ci")),
             has_agents=bool(entry.get("agents")), has_shared_model=bool(entry.get("model")),
             stamp=_stamp(name, entry))
        for name, entry in sorted(entries.items())
    ]


def check_worker(mission, name, stamp):
    """Send only a status request to the exact outbound registration reviewed."""
    from .workers import parse_status
    entry = peers._worker(mission, name)
    if _stamp(name, entry) != stamp:
        raise PermissionError("The registration changed. Review the current worker again.")
    reply = peers.call(mission, name, {"op": "status"}, expected_entry=entry)
    return dict(name=name, project=parse_status(reply)["repo"], fingerprint=entry["fingerprint"])


def _change(mission, name, stamp, *, remove=False, grant=None):
    directory = peers._directory(mission)
    with peers._lock(directory):
        entries = peers._registry(directory)
        entry = entries.get(name)
        if entry is None or _stamp(name, entry) != stamp:
            raise PermissionError("The registration or its permissions changed. Review the current device again.")
        if remove:
            del entries[name]
        else:
            if entry["address"] is not None:
                raise ValueError("Studio grants can only be managed for an inbound controller.")
            if grant is None:
                if entry.pop("studio", None) is None:
                    raise LookupError("This controller has no Studio grant.")
            else:
                entry["studio"] = grant
        atomic(directory / "registry.json", json.dumps(entries).encode())


def set_grant(mission, name, stamp, operations, session=None):
    grant = studio_peer.make_grant(operations, session)
    _change(mission, name, stamp, grant=grant)
    return grant


def clear_grant(mission, name, stamp):
    _change(mission, name, stamp)


def revoke_device(mission, name, stamp):
    _change(mission, name, stamp, remove=True)
