"""Owner-authored profiles for a project's reviewed standalone agent launches."""
from contextlib import contextmanager, ExitStack
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import unicodedata

from . import device
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .agent_workflows import SECRET, digest

DIRECTORY = "agent-profiles"
VERSION = 1
ID = re.compile(r"[0-9a-f]{32}")
PROVIDERS = {"device": "On device", "local": "Local API", "openai": "OpenAI", "anthropic": "Anthropic"}
REQUIRED = {"name", "instructions", "provider", "model", "limit"}
NAME_LIMIT = 80
MODEL_LIMIT = 256
PROMPT_LIMIT = 16 * 1024
MAX_FILE = 64 * 1024
MAX_PROFILES = 100
MIN_TURNS, MAX_TURNS, DEFAULT_TURNS = 1, 40, 16
MIN_MINUTES, MAX_MINUTES, DEFAULT_MINUTES = 1, 60, 15
CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]")
AUTHORIZATION = re.compile(r"\bauthorization\s*:\s*(?:basic|bearer)\s+\S+|"
                           r"\b(?:[a-z0-9_]*api[-_]key|access[-_]token|client[-_]secret)\s*=\s*\S+",
                           re.IGNORECASE)


class Conflict(ValueError):
    """The profile record changed since the owner opened it."""


def _text(value, label, limit, *, multiline=False):
    if not isinstance(value, str):
        raise ValueError(f"Enter {label.lower()}.")
    value = value.replace("\r\n", "\n")
    if CONTROLS.search(value) or (not multiline and ("\n" in value or "\t" in value)):
        raise ValueError(f"{label} contains an unsupported control character or line break.")
    value = value.strip()
    if not value:
        raise ValueError(f"Enter {label.lower()}.")
    try:
        size = len(value.encode("utf-8")) if multiline else len(value.encode("utf-16-le")) // 2
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} must be valid Unicode.") from exc
    if size > limit:
        raise ValueError(f"{label} can hold up to {limit:,} {'UTF-8 bytes' if multiline else 'characters'}.")
    if SECRET.search(value) or AUTHORIZATION.search(value):
        raise ValueError(f"{label} looks like it contains a credential. Use the launch form or the vault for keys.")
    return value


def normalize(profile):
    """Validate settings without loading credentials or contacting a model provider."""
    if not isinstance(profile, dict) or not REQUIRED <= profile.keys() or profile.keys() - REQUIRED - {"minutes"}:
        raise ValueError("A profile stores only its name, instructions, provider, model, turns and optional time limit.")
    name = _text(unicodedata.normalize("NFC", profile["name"])
                 if isinstance(profile["name"], str) else profile["name"], "Profile name", NAME_LIMIT)
    instructions = _text(profile["instructions"], "Instructions", PROMPT_LIMIT, multiline=True)
    provider = profile["provider"]
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ValueError("Choose a known model provider.")
    model = _text(profile["model"], "Model ID", MODEL_LIMIT)
    if "://" in model or (provider == "device" and model != device.MODEL):
        raise ValueError("Enter a model ID for the selected provider.")
    limit = profile["limit"]
    if type(limit) is not int or not MIN_TURNS <= limit <= MAX_TURNS:
        raise ValueError(f"Choose between {MIN_TURNS} and {MAX_TURNS} model turns.")
    clean = dict(name=name, instructions=instructions, provider=provider, model=model, limit=limit)
    if "minutes" in profile:
        minutes = profile["minutes"]
        if type(minutes) is not int or not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise ValueError(f"Choose a time limit between {MIN_MINUTES} and {MAX_MINUTES} minutes.")
        clean["minutes"] = minutes
    return clean


def _filename(profile_id):
    if not isinstance(profile_id, str) or not ID.fullmatch(profile_id):
        raise ValueError("Invalid agent profile ID.")
    return profile_id + ".json"


def _stamp(record):
    return digest(json.dumps(record, sort_keys=True).encode("utf-8"))


class Profiles:
    """Private profile records under one project's Mission Control state."""

    def __init__(self, project):
        owner = getattr(project, "_owner", project)
        self.root = Path(getattr(owner, "tasks", project))
        self.repo = getattr(project, "repo", getattr(owner, "repo", None))
        self.problems = []

    @contextmanager
    def _directory(self, *, write=False, create=False):
        if self.repo is not None and self.root.resolve().is_relative_to(Path(self.repo).resolve()):
            raise ValueError("Keep agent profiles outside the project checkout.")
        with ExitStack() as stack:
            try:
                parent = os.open(self.root.parent, DIR_FLAGS)
                stack.callback(os.close, parent)
                if self.repo is not None:
                    check_private(parent, "directory", stat.S_ISDIR)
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
            raise FileNotFoundError("This agent profile no longer exists.")
        try:
            record = read_json(directory, name, MAX_FILE)
        except FileNotFoundError as exc:
            raise FileNotFoundError("This agent profile no longer exists.") from exc
        if (not isinstance(record, dict) or set(record) != {"version", "profile"}
                or type(record["version"]) is not int or record["version"] != VERSION):
            raise ValueError("Unsupported agent profile record.")
        return normalize(record["profile"]), _stamp(record)

    def _entries(self, directory):
        self.problems = []
        entries = []
        if directory is not None:
            for name in sorted(os.listdir(directory)):
                profile_id, extension = os.path.splitext(name)
                if extension != ".json" or not ID.fullmatch(profile_id):
                    continue
                try:
                    profile, stamp = self._read(directory, name)
                except (OSError, ValueError):
                    self.problems.append(name)
                else:
                    entries.append(dict(id=profile_id, profile=profile, stamp=stamp))
        return entries

    @staticmethod
    def _check_name(entries, profile, exclude=None):
        folded = profile["name"].casefold()
        if any(entry["id"] != exclude and entry["profile"]["name"].casefold() == folded for entry in entries):
            raise ValueError("An agent profile with that name already exists.")

    def list(self):
        """List ``{id, profile, stamp}`` records in name order and record unreadable files in ``problems``."""
        with self._directory() as directory:
            return sorted(self._entries(directory), key=lambda entry: (entry["profile"]["name"].casefold(), entry["id"]))

    def read(self, profile_id):
        name = _filename(profile_id)
        with self._directory() as directory:
            return self._read(directory, name)

    def create(self, profile):
        clean = normalize(profile)
        record = dict(version=VERSION, profile=clean)
        with self._directory(write=True, create=True) as directory:
            entries = self._entries(directory)
            if len(entries) + len(self.problems) >= MAX_PROFILES:
                raise ValueError(f"A project keeps at most {MAX_PROFILES} agent profiles.")
            self._check_name(entries, clean)
            profile_id = secrets.token_hex(16)
            name = _filename(profile_id)
            try:
                os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                write_json(directory, name, record, ensure_ascii=False)
            else:
                raise FileExistsError("Agent profile ID already exists. Try saving again.")
        return profile_id, _stamp(record)

    def _check_stamp(self, directory, name, expected):
        try:
            _, stamp = self._read(directory, name)
        except FileNotFoundError as exc:
            raise Conflict("This agent profile was deleted in another window.") from exc
        if stamp != expected:
            raise Conflict("This agent profile changed in another window. Reload it to see the current version.")

    def save(self, profile_id, profile, expected):
        """Save edits or rename the profile using the stamp from its loaded version."""
        name = _filename(profile_id)
        clean = normalize(profile)
        record = dict(version=VERSION, profile=clean)
        stamp = _stamp(record)
        with self._directory(write=True) as directory:
            self._check_stamp(directory, name, expected)
            self._check_name(self._entries(directory), clean, exclude=profile_id)
            if stamp != expected:
                write_json(directory, name, record, ensure_ascii=False)
        return stamp

    def delete(self, profile_id, expected):
        name = _filename(profile_id)
        with self._directory(write=True) as directory:
            self._check_stamp(directory, name, expected)
            os.unlink(name, dir_fd=directory)
            os.fsync(directory)
