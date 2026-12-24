"""Owner-local Kazeni Connect profiles: reviewed Studio MCP exports for coding clients.

A profile records which Studio operations one T3 Code or Solenta connection may use, at
which access level, against the local project or one pinned registered worker. Profiles
never hold credentials, never edit a client's settings and never start an agent. Exports
are text for the owner to review and paste. A remote profile pins the worker's
registration generation and stops exporting once the worker is re-registered.
"""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import unicodedata

from . import clients, peers, studio_api, studio_ops, studio_peer
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .agent_workflows import SECRET, digest

DIRECTORY = "connect-profiles"
VERSION = 1
SERVER = "kazeni-studio"
ID = re.compile(r"[0-9a-f]{32}")
GENERATION = re.compile(r"[0-9a-f]{32}")
SESSION = re.compile(r"[0-9a-f]{24}")
PEER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}")
OPERATION = re.compile(r"[a-z][a-z0-9_]{0,63}")
FIELDS = {"name", "client", "target", "operations", "session", "allow_private", "allow_write"}
NAME_LIMIT = 80
MAX_FILE = 16 * 1024
MAX_PROFILES = 50
MAX_OPERATIONS = 64
CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]")


class Conflict(ValueError):
    """The profile changed since it was loaded, or its pinned worker was re-registered."""


# -- operation catalogue --------------------------------------------------------

def _specs(target):
    """Operations a profile may name for a target, with the shared registry's flags."""
    # Admin-gated operations are never offered through a client profile.
    specs = {name: spec for name, spec in studio_ops.SPECS.items() if not spec.get("admin")}
    names = specs if target == "local" else [name for name in studio_peer.ALLOWLIST if name in specs]
    session_ops = studio_api.SESSION_OPS if target == "local" else studio_peer.SESSION_OPERATIONS
    return {name: dict(write=specs[name]["write"], private=specs[name]["private"],
                       session=name in session_ops and "session" in specs[name]["required"],
                       description=specs[name]["description"])
            for name in names}


def choices(mission):
    """JSON-safe operation lists for local and worker targets plus registered worker names."""
    def listing(target):
        return [dict(name=name, **spec) for name, spec in _specs(target).items()]
    return {"operations": {"local": listing("local"), "remote": listing("remote")},
            "workers": workers(mission)}


def workers(mission):
    """Names of registered workers with an address. Missing state yields an empty list."""
    try:
        registry = peers._registry(peers._directory(mission))
    except (OSError, ValueError):
        return []
    return sorted(name for name, entry in registry.items()
                  if isinstance(entry, dict) and entry.get("address") is not None)


def _generation(mission, worker):
    """The worker registration's generation (a 32-hex string), or LookupError."""
    entry = peers._worker(mission, worker)
    value = entry.get("generation")
    if not isinstance(value, str) or not GENERATION.fullmatch(value):
        raise LookupError("This worker registration has no generation. Revoke and register it again to pin it.")
    return value


# -- validation -----------------------------------------------------------------

def _name(value):
    if not isinstance(value, str):
        raise ValueError("Enter a profile name.")
    value = unicodedata.normalize("NFC", value).strip()
    if not value:
        raise ValueError("Enter a profile name.")
    if CONTROLS.search(value):
        raise ValueError("Profile name contains an unsupported control character or line break.")
    try:
        size = len(value.encode("utf-16-le")) // 2
    except UnicodeEncodeError as exc:
        raise ValueError("Profile name must be valid Unicode.") from exc
    if size > NAME_LIMIT:
        raise ValueError(f"Profile name can hold up to {NAME_LIMIT} characters.")
    if SECRET.search(value):
        raise ValueError("Profile name looks like it contains a credential.")
    return value


def normalize(profile):
    """Validate owner settings. Access flags must match exactly what the operations need."""
    if not isinstance(profile, dict) or set(profile) - FIELDS or not FIELDS - {"session"} <= set(profile):
        raise ValueError("A profile stores only its name, client, target, operations, session and access flags.")
    name = _name(profile["name"])
    client = profile["client"]
    if not isinstance(client, str) or client not in clients.CLIENTS:
        raise ValueError("Choose T3 Code or Solenta.")
    target = profile["target"]
    if not isinstance(target, str) or not (target == "local" or PEER.fullmatch(target) and target.lower() != "local"):
        raise ValueError("Choose this computer or a registered worker.")
    flags = {}
    for flag in ("allow_private", "allow_write"):
        if type(profile[flag]) is not bool:
            raise ValueError("Access flags must be true or false.")
        flags[flag] = profile[flag]
    operations = profile["operations"]
    if (not isinstance(operations, list) or not operations or len(operations) > MAX_OPERATIONS
            or not all(isinstance(op, str) and OPERATION.fullmatch(op) for op in operations)):
        raise ValueError("Choose at least one Studio operation.")
    if len(set(operations)) != len(operations):
        raise ValueError("Each operation can be listed once.")
    specs = _specs(target)
    unknown = [op for op in operations if op not in specs]
    if unknown:
        where = "on this computer" if target == "local" else "through a worker grant"
        raise ValueError(f"Operation {unknown[0]} is not available {where}.")
    session = profile.get("session")
    if session is not None:
        if not isinstance(session, str) or not SESSION.fullmatch(session):
            raise ValueError("Enter a 24-character local session ID or leave it empty.")
        unscoped = [op for op in operations if not specs[op]["session"]]
        if unscoped:
            raise ValueError(f"Operation {unscoped[0]} cannot be limited to one session.")
    needs_write = any(specs[op]["write"] for op in operations)
    needs_private = any(specs[op]["private"] for op in operations)
    for flag, needed, label in (("allow_write", needs_write, "write"), ("allow_private", needs_private, "private")):
        if needed and not flags[flag]:
            first = next(op for op in operations if specs[op]["write" if label == "write" else "private"])
            raise ValueError(f"Operation {first} needs {label} access. Enable it explicitly or remove the operation.")
        if flags[flag] and not needed:
            raise ValueError(f"No selected operation needs {label} access. Turn it off.")
    order = list(specs)
    clean = dict(name=name, client=client, target=target, operations=sorted(operations, key=order.index),
                 allow_private=flags["allow_private"], allow_write=flags["allow_write"])
    if session is not None:
        clean["session"] = session
    return clean


def _filename(profile_id):
    if not isinstance(profile_id, str) or not ID.fullmatch(profile_id):
        raise ValueError("Invalid connection profile ID.")
    return profile_id + ".json"


def _stamp(record):
    return digest(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def _check_record(record):
    if (not isinstance(record, dict) or set(record) != {"version", "profile", "generation"}
            or type(record["version"]) is not int or record["version"] != VERSION):
        raise ValueError("Unsupported connection profile record.")
    profile = normalize(record["profile"])
    generation = record["generation"]
    if profile["target"] == "local":
        if generation is not None:
            raise ValueError("Unsupported connection profile record.")
    elif not isinstance(generation, str) or not GENERATION.fullmatch(generation):
        raise ValueError("Unsupported connection profile record.")
    return profile, generation


# -- private storage ------------------------------------------------------------

class Store:
    """Private profile records under one project's Mission Control state."""

    def __init__(self, mission):
        owner = getattr(mission, "_owner", mission)
        self.root = Path(getattr(owner, "tasks", mission))
        self.repo = getattr(mission, "repo", getattr(owner, "repo", None))
        self.problems = []

    @contextmanager
    def _directory(self, *, write=False, create=False):
        if self.repo is not None and self.root.resolve().is_relative_to(Path(self.repo).resolve()):
            raise PermissionError("Keep connection profiles outside the project checkout.")
        with ExitStack() as stack:
            try:
                parent = os.open(self.root.parent, DIR_FLAGS)
                stack.callback(os.close, parent)
                project = os.open(self.root.name, DIR_FLAGS, dir_fd=parent)
                stack.callback(os.close, project)
                check_private(project, "directory", stat.S_ISDIR)
                if create:
                    try:
                        os.mkdir(DIRECTORY, 0o700, dir_fd=project)
                    except FileExistsError:
                        pass
                directory = os.open(DIRECTORY, DIR_FLAGS, dir_fd=project)
            except FileNotFoundError:
                if create:
                    raise
                yield None
                return
            stack.callback(os.close, directory)
            check_private(directory, "directory", stat.S_ISDIR)
            fcntl.flock(directory, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            if create:
                os.fsync(project)
            yield directory

    @staticmethod
    def _read(directory, name):
        if directory is None:
            raise FileNotFoundError("This connection profile no longer exists.")
        try:
            record = read_json(directory, name, MAX_FILE)
        except FileNotFoundError as exc:
            raise FileNotFoundError("This connection profile no longer exists.") from exc
        profile, generation = _check_record(record)
        return profile, generation, _stamp(record)

    def _entries(self, directory):
        self.problems = []
        entries = []
        if directory is not None:
            for name in sorted(os.listdir(directory)):
                profile_id, extension = os.path.splitext(name)
                if extension != ".json" or not ID.fullmatch(profile_id):
                    continue
                try:
                    profile, generation, stamp = self._read(directory, name)
                except (OSError, ValueError):
                    self.problems.append(name)
                else:
                    entries.append(dict(id=profile_id, profile=profile, generation=generation, stamp=stamp))
        return entries

    def list(self):
        with self._directory() as directory:
            return sorted(self._entries(directory),
                          key=lambda entry: (entry["profile"]["name"].casefold(), entry["id"]))

    def read(self, profile_id):
        name = _filename(profile_id)
        with self._directory() as directory:
            return self._read(directory, name)

    @staticmethod
    def _check_name(entries, profile, exclude=None):
        folded = profile["name"].casefold()
        if any(entry["id"] != exclude and entry["profile"]["name"].casefold() == folded for entry in entries):
            raise ValueError("A connection profile with that name already exists.")

    def _check_stamp(self, directory, name, expected):
        try:
            _, generation, stamp = self._read(directory, name)
        except FileNotFoundError as exc:
            raise Conflict("This connection profile was deleted in another window.") from exc
        if not isinstance(expected, str) or stamp != expected:
            raise Conflict("This connection profile changed in another window. Reload it to see the current version.")
        return generation

    def create(self, profile, generation):
        record = dict(version=VERSION, profile=profile, generation=generation)
        _check_record(record)
        with self._directory(write=True, create=True) as directory:
            entries = self._entries(directory)
            if len(entries) + len(self.problems) >= MAX_PROFILES:
                raise ValueError(f"A project keeps at most {MAX_PROFILES} connection profiles.")
            self._check_name(entries, profile)
            profile_id = secrets.token_hex(16)
            write_json(directory, _filename(profile_id), record, ensure_ascii=False)
        return profile_id, _stamp(record)

    def save(self, profile_id, profile, expected, pin):
        """Replace a profile. ``pin(previous_profile_generation)`` returns the generation to store."""
        name = _filename(profile_id)
        with self._directory(write=True) as directory:
            if directory is None:
                raise Conflict("This connection profile was deleted in another window.")
            self._check_stamp(directory, name, expected)
            previous, old_generation, _ = self._read(directory, name)
            generation = pin(previous, old_generation)
            record = dict(version=VERSION, profile=profile, generation=generation)
            _check_record(record)
            self._check_name(self._entries(directory), profile, exclude=profile_id)
            stamp = _stamp(record)
            if stamp != expected:
                write_json(directory, name, record, ensure_ascii=False)
        return stamp

    def delete(self, profile_id, expected):
        name = _filename(profile_id)
        with self._directory(write=True) as directory:
            if directory is None:
                raise Conflict("This connection profile was deleted in another window.")
            self._check_stamp(directory, name, expected)
            os.unlink(name, dir_fd=directory)
            os.fsync(directory)


# -- public JSON-safe API ---------------------------------------------------------

def _staleness(mission, profile, generation):
    """Return None when exportable, else a reason the remote pin no longer holds."""
    if profile["target"] == "local":
        return None
    try:
        current = _generation(mission, profile["target"])
    except (LookupError, OSError, ValueError, KeyError, TypeError):
        return f"Worker {profile['target']} is no longer registered. Register it, then re-pin this profile."
    if not secrets.compare_digest(current, generation):
        return f"Worker {profile['target']} was re-registered. Review it, then re-pin this profile."
    return None


def _summary(mission, entry):
    profile = entry["profile"]
    reason = _staleness(mission, profile, entry["generation"])
    return dict(id=entry["id"], stamp=entry["stamp"], name=profile["name"], client=profile["client"],
                target=profile["target"], operations=list(profile["operations"]),
                session=profile.get("session"), allow_private=profile["allow_private"],
                allow_write=profile["allow_write"], pinned=entry["generation"] is not None,
                stale=reason is not None, stale_reason=reason)


def list_profiles(mission):
    """``{"profiles": [...], "problems": [file names]}`` in name order."""
    store = Store(mission)
    entries = store.list()
    return {"profiles": [_summary(mission, entry) for entry in entries], "problems": list(store.problems)}


def save_profile(mission, profile, profile_id=None, stamp=None, *, repin=False):
    """Create (no ``profile_id``) or replace a profile using its loaded ``stamp``.

    A worker target pins the registration generation when created or retargeted. Editing
    keeps the existing pin unless ``repin`` is true, so a re-registered worker is never
    trusted again without an explicit owner choice.
    """
    clean = normalize(profile)
    store = Store(mission)
    if profile_id is None:
        if stamp is not None:
            raise ValueError("A new profile has no saved version.")
        generation = None if clean["target"] == "local" else _generation(mission, clean["target"])
        new_id, new_stamp = store.create(clean, generation)
        return {"id": new_id, "stamp": new_stamp}

    def pin(previous, old_generation):
        if clean["target"] == "local":
            return None
        if repin or previous["target"] != clean["target"] or old_generation is None:
            return _generation(mission, clean["target"])
        return old_generation

    new_stamp = store.save(profile_id, clean, stamp, pin)
    return {"id": profile_id, "stamp": new_stamp}


def delete_profile(mission, profile_id, stamp):
    Store(mission).delete(profile_id, stamp)
    return {"deleted": profile_id}


def command(mission, profile, generation):
    """The stdio server entry for a profile, following the clients.py launcher convention."""
    args = ["--repo", str(mission.repo), "studio"]
    if getattr(mission, "state_dir", None) is not None:
        args.extend(["--state-dir", str(mission.state_dir)])
    if profile["allow_private"]:
        args.append("--allow-private")
    if profile["allow_write"]:
        args.append("--allow-write")
    if profile["target"] != "local":
        args.extend(["--worker", profile["target"], "--worker-generation", generation])
    if profile.get("session") is not None:
        args.extend(["--session", profile["session"]])
    for operation in profile["operations"]:
        args.extend(["--only", operation])
    args.append("mcp")
    return {"command": "/bin/bash",
            "args": ["-c", 'cd -- "$1" && shift && exec "$@"', SERVER,
                     str(clients.ROOT), sys.executable, "-m", "kazeni", *args]}


def render(client, server):
    if client == "solenta":
        return json.dumps([{"name": SERVER, "transport": "stdio", **server}], indent=2)
    return json.dumps({"mcpServers": {SERVER: server}}, indent=2)


def _load_exportable(mission, profile_id):
    profile, generation, stamp = Store(mission).read(profile_id)
    reason = _staleness(mission, profile, generation)
    if reason is not None:
        raise Conflict(reason)
    return profile, generation, stamp


def export_profile(mission, profile_id):
    """Render reviewed client settings. Remote profiles fail closed on re-registration."""
    profile, generation, stamp = _load_exportable(mission, profile_id)
    server = command(mission, profile, generation)
    warnings = []
    if profile["allow_write"]:
        warnings.append("This connection can change project state. Review each write before approving it.")
    if profile["allow_private"]:
        warnings.append("This connection can read private session content. Share it only with a trusted client.")
    if profile["target"] != "local":
        warnings.append(f"Requests run on worker {profile['target']} under the grant it holds for this controller.")
    return dict(id=profile_id, stamp=stamp, name=profile["name"], client=profile["client"],
                client_name=clients.NAMES[profile["client"]], server=SERVER,
                config=render(profile["client"], server), settings=clients.SETTINGS[profile["client"]],
                setup=clients.SETUP[profile["client"]], warnings=warnings)


def test_profile(mission, profile_id, timeout=10, *, stamp=None):
    """Start the exported stdio command and run only ``initialize`` and ``tools/list``."""
    profile, generation, current_stamp = _load_exportable(mission, profile_id)
    if stamp is not None and current_stamp != stamp:
        raise Conflict("Profile changed. Refresh and review the new settings.")
    server = command(mission, profile, generation)
    expected = {"studio_" + op for op in profile["operations"]}
    tools, _ = clients._inspect_server(SERVER, server, None, timeout)
    extra = sorted(tools - expected)
    if extra:
        raise clients.PreflightError("The connection offered tools outside this profile: " + ", ".join(extra))
    if not tools:
        raise clients.PreflightError("The connection offered no tools. Check the worker grant and access flags.")
    return {"tools": sorted(tools), "expected": sorted(expected), "missing": sorted(expected - tools)}


test_profile.__test__ = False
