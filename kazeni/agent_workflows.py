"""Private, editable agent workflow templates for Mission Control.

A template describes a team before launch: two to six child assignments, the
dependencies between them, a lead verification prompt and the same turn and
time limits as **New fleet**. Templates hold no model, provider, endpoint or
credential. Opening one only prefills the launch dialog, where the owner still
chooses models and reviews capacity.

Templates live in ``<project state>/agent-workflows``, beside the project's task
directories and separate from CI workflows in the repository. Every write
holds a directory lock, compares the stamp the editor loaded and replaces the
file atomically. Symbolic links are refused at every step.
"""
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat

from .controller import MAX_ASSIGNMENTS

DIRECTORY = "agent-workflows"
LOCK = ".lock"
FILENAME = re.compile(r"[0-9a-f]{16}\.json")
TEMPLATE_ID = re.compile(r"[0-9a-f]{16}")
KEYS = ("title", "prompt", "children", "needs", "limit", "minutes")
VERSION = 1
MAX_FILE = 64 * 1024
MAX_TEMPLATES = 100
TITLE_LIMIT = 80          # New fleet name field
CHILD_LIMIT = 1024        # New fleet assignment fields (single line)
PROMPT_LIMIT = 16384      # agent.validate
MIN_TURNS, MAX_TURNS, DEFAULT_TURNS = 4, 40, 24   # New fleet "Total model turns"
MIN_MINUTES, MAX_MINUTES, DEFAULT_MINUTES = 1, 60, 30   # New fleet "Shared deadline"
SHAPES = {
    "parallel": [[], []],
    "sequence": [[], [0], [1]],
    "hybrid": [[], [], [0, 1]],
}
# Obvious credential formats. Templates are plain text kept on disk and copied
# into launch forms, so refuse a pasted key instead of storing it.
SECRET = re.compile(r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}"
                    r"|github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}"
                    r"|tskey-[A-Za-z0-9-]{16,})|-----BEGIN [A-Z ]*PRIVATE KEY-----")


class Conflict(ValueError):
    """The template changed on disk after it was loaded."""


# ---------------------------------------------------------------- model

def validate_needs(needs, count):
    from . import fleet
    return fleet.validate_needs(needs, count)


def shape(needs):
    """Describe a dependency list as parallel, sequence or hybrid."""
    if all(not entry for entry in needs):
        return "parallel"
    if all(entry == [index - 1] for index, entry in enumerate(needs) if index) and not needs[0]:
        return "sequence"
    return "hybrid"


SHAPE_NAMES = {"parallel": "Parallel", "sequence": "In sequence", "hybrid": "Hybrid"}


def blank(kind="parallel", title=""):
    needs = [list(entry) for entry in SHAPES[kind]]
    return {"title": title, "prompt": "", "children": [""] * len(needs), "needs": needs,
            "limit": DEFAULT_TURNS, "minutes": DEFAULT_MINUTES}


def _text(value, name, limit, single_line=False, required=True):
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"Enter {name.lower()}.")
    # QLineEdit limits are in UTF-16 code units.
    size = len(value.encode("utf-16-le")) // 2 if single_line else len(value.encode())
    if size > limit:
        raise ValueError(f"{name} is too long (limit {limit} {'characters' if single_line else 'bytes'}).")
    if single_line and ("\n" in value or "\r" in value):
        raise ValueError(f"{name} must be a single line.")
    if "\x00" in value:
        raise ValueError(f"{name} contains a NUL character.")
    if SECRET.search(value):
        raise ValueError(f"{name} looks like it contains a credential. Keep keys out of templates. "
                         "Kazeni asks for them at launch or reads the vault.")
    return value


def normalize(template):
    """Return a clean template with exactly ``KEYS`` or raise ``ValueError``."""
    if not isinstance(template, dict):
        raise ValueError("A workflow template must be a mapping.")
    extra = set(template) - set(KEYS) - {"version"}
    if extra:
        raise ValueError("Templates store assignments and limits only, not "
                         + ", ".join(sorted(map(str, extra))) + ".")
    missing = [key for key in KEYS if key not in template]
    if missing:
        raise ValueError("Template is missing " + ", ".join(missing) + ".")
    children = template["children"]
    if not isinstance(children, list) or not 2 <= len(children) <= MAX_ASSIGNMENTS:
        raise ValueError("Provide two to six child assignments.")
    clean = {
        "title": _text(template["title"], "Title", TITLE_LIMIT, single_line=True),
        "prompt": _text(template["prompt"], "Lead prompt", PROMPT_LIMIT),
        "children": [_text(child, f"Assignment {i}", CHILD_LIMIT, single_line=True)
                     for i, child in enumerate(children, 1)],
    }
    clean["needs"] = validate_needs(template["needs"], len(children))
    limit, minutes = template["limit"], template["minutes"]
    minimum = max(MIN_TURNS, len(children) + 1)
    if type(limit) is not int or not minimum <= limit <= MAX_TURNS:
        raise ValueError(f"Choose between {minimum} and {MAX_TURNS} total model turns.")
    if type(minutes) is not int or not MIN_MINUTES <= minutes <= MAX_MINUTES:
        raise ValueError(f"Choose a shared deadline between {MIN_MINUTES} and {MAX_MINUTES} minutes.")
    clean["limit"], clean["minutes"] = limit, minutes
    return clean


def copy(template):
    return {key: ([list(entry) for entry in value] if key == "needs" else
                  list(value) if isinstance(value, list) else value)
            for key, value in template.items()}


def add_step(template):
    if len(template["children"]) >= MAX_ASSIGNMENTS:
        raise ValueError("A team has at most six assignments.")
    template["children"].append("")
    template["needs"].append([])


def remove_step(template, index):
    if len(template["children"]) <= 2:
        raise ValueError("A team needs at least two assignments.")
    del template["children"][index]
    del template["needs"][index]
    template["needs"] = [[n - (n > index) for n in entry if n != index] for entry in template["needs"]]


def move_step(template, index, delta):
    """Move one assignment; dependencies follow their assignments where still earlier."""
    target = index + delta
    count = len(template["children"])
    if not (0 <= index < count and 0 <= target < count) or not delta:
        return index
    order = list(range(count))
    order.insert(target, order.pop(index))
    position = {old: new for new, old in enumerate(order)}
    needs = template["needs"]
    template["children"] = [template["children"][old] for old in order]
    template["needs"] = [sorted(position[n] for n in needs[old] if position[n] < new)
                         for new, old in enumerate(order)]
    return target


def can_need(needs, child, need):
    """True if ``child`` may add ``need`` without breaking the rules."""
    if not 0 <= need < child or need in needs[child]:
        return need in needs[child]
    return all(need not in entry for entry in needs)


def toggle_need(template, child, need):
    needs = template["needs"]
    if need in needs[child]:
        needs[child].remove(need)
        return False
    if not can_need(needs, child, need):
        raise ValueError(f"Assignment {need + 1} cannot feed assignment {child + 1}.")
    needs[child] = sorted(needs[child] + [need])
    return True


def depths(needs):
    level = []
    for entry in needs:
        level.append(max((level[n] + 1 for n in entry), default=0))
    return level


# ---------------------------------------------------------------- storage

def digest(data):
    return hashlib.sha256(data).hexdigest()


def _nofollow(error, what):
    if error.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
        raise ValueError(f"{what} must be a real directory or file, not a link.") from error
    raise error


class Templates:
    """Template files under one project's private Mission Control state."""

    def __init__(self, root):
        # Accept a Mission, its Controller or the project's task directory.
        owner = getattr(root, "_owner", root)
        self.root = Path(getattr(owner, "tasks", root))
        repo = getattr(root, "repo", getattr(owner, "repo", None))
        if repo is not None and self.root.resolve().is_relative_to(Path(repo).resolve()):
            raise ValueError("Keep agent workflows outside the project checkout.")
        self.problems = []

    # ------------------------------------------------------------ low level
    def _directory(self, create=False):
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
        parent = os.open(self.root, flags | os.O_NOFOLLOW)
        try:
            try:
                directory = os.open(DIRECTORY, flags | os.O_NOFOLLOW, dir_fd=parent)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(DIRECTORY, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
                directory = os.open(DIRECTORY, flags | os.O_NOFOLLOW, dir_fd=parent)
            except OSError as exc:
                _nofollow(exc, DIRECTORY)
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                os.close(directory)
                raise PermissionError("Workflow templates require a private directory owned by this user.")
            return directory
        finally:
            os.close(parent)

    def _lock(self, directory):
        try:
            fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory)
        except OSError as exc:
            _nofollow(exc, LOCK)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise ValueError("Template lock is not a regular file.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    @staticmethod
    def _read_at(directory, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as exc:
            _nofollow(exc, name)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"{name} is not a regular file.")
            if info.st_size > MAX_FILE:
                raise ValueError(f"{name} exceeds {MAX_FILE // 1024} KiB.")
            data = b""
            while chunk := os.read(fd, MAX_FILE + 1 - len(data)):
                data += chunk
                if len(data) > MAX_FILE:
                    raise ValueError(f"{name} exceeds {MAX_FILE // 1024} KiB.")
            return data
        finally:
            os.close(fd)

    @staticmethod
    def _decode(data):
        try:
            value = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError("Template file is not valid JSON.") from exc
        if not isinstance(value, dict) or value.get("version") != VERSION:
            raise ValueError("Unsupported template file.")
        return normalize(value)

    @staticmethod
    def _encode(template):
        return (json.dumps({"version": VERSION, **template}, indent=2, ensure_ascii=False) + "\n").encode()

    @staticmethod
    def _write_at(directory, name, data):
        temporary = f".{name}.{secrets.token_hex(6)}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=directory)
        try:
            try:
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    stream.write(data)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass

    @staticmethod
    def check_id(template_id):
        if not isinstance(template_id, str) or not TEMPLATE_ID.fullmatch(template_id):
            raise ValueError("Unknown workflow template.")
        return template_id + ".json"

    def _entries(self, directory):
        self.problems = []
        entries = []
        names = sorted(entry.name for entry in os.scandir(directory)
                       if FILENAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False))
        for name in names:
            try:
                data = self._read_at(directory, name)
                if data is None:
                    continue
                entries.append({"id": name[:-5], "template": self._decode(data), "stamp": digest(data)})
            except (ValueError, OSError) as exc:
                self.problems.append(f"{name}: {exc}")
        return entries

    def _locked(self, work, create=True):
        directory = self._directory(create=create)
        try:
            lock = self._lock(directory)
            try:
                return work(directory)
            finally:
                os.close(lock)
        finally:
            os.close(directory)

    @staticmethod
    def _unique(entries, title, skip=None):
        folded = title.casefold()
        if any(entry["id"] != skip and entry["template"]["title"].casefold() == folded for entry in entries):
            raise ValueError(f"A workflow named “{title}” already exists.")

    # ------------------------------------------------------------ public API
    def list(self):
        """Return ``[{id, template, stamp}]`` sorted by title. Unreadable files go to ``problems``."""
        try:
            directory = self._directory()
        except FileNotFoundError:
            self.problems = []
            return []
        try:
            entries = self._entries(directory)
        finally:
            os.close(directory)
        return sorted(entries, key=lambda entry: (entry["template"]["title"].casefold(), entry["id"]))

    def read(self, template_id):
        name = self.check_id(template_id)
        directory = self._directory()
        try:
            data = self._read_at(directory, name)
        finally:
            os.close(directory)
        if data is None:
            raise FileNotFoundError("This workflow template was deleted.")
        return self._decode(data), digest(data)

    def create(self, template):
        clean = normalize(template)
        data = self._encode(clean)

        def work(directory):
            entries = self._entries(directory)
            if len(entries) + len(self.problems) >= MAX_TEMPLATES:
                raise ValueError(f"A project keeps at most {MAX_TEMPLATES} workflow templates.")
            self._unique(entries, clean["title"])
            while True:
                template_id = secrets.token_hex(8)
                if self._read_at(directory, template_id + ".json") is None:
                    break
            self._write_at(directory, template_id + ".json", data)
            return template_id, digest(data)

        return self._locked(work)

    def save(self, template_id, template, expected):
        """Replace a template loaded with stamp ``expected``. A title change renames it."""
        name = self.check_id(template_id)
        clean = normalize(template)
        data = self._encode(clean)

        def work(directory):
            current = self._read_at(directory, name)
            if current is None:
                raise Conflict("This workflow was deleted elsewhere. Save it as a new workflow.")
            if digest(current) != expected:
                raise Conflict("This workflow changed elsewhere after you opened it. Reload it first.")
            self._unique(self._entries(directory), clean["title"], skip=template_id)
            if current != data:
                self._write_at(directory, name, data)
            return digest(data)

        return self._locked(work)

    def rename(self, template_id, title, expected):
        name = self.check_id(template_id)

        def work(directory):
            current = self._read_at(directory, name)
            if current is None:
                raise Conflict("This workflow was deleted elsewhere.")
            if digest(current) != expected:
                raise Conflict("This workflow changed elsewhere after you opened it. Reload it first.")
            template = self._decode(current)
            template["title"] = title
            clean = normalize(template)
            self._unique(self._entries(directory), clean["title"], skip=template_id)
            data = self._encode(clean)
            self._write_at(directory, name, data)
            return clean["title"], digest(data)

        return self._locked(work)

    def delete(self, template_id, expected):
        name = self.check_id(template_id)

        def work(directory):
            current = self._read_at(directory, name)
            if current is None:
                return False
            if digest(current) != expected:
                raise Conflict("This workflow changed elsewhere after you opened it. Reload it first.")
            os.unlink(name, dir_fd=directory)
            os.fsync(directory)
            return True

        try:
            return self._locked(work, create=False)
        except FileNotFoundError:
            return False
