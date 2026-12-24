"""Owner-reviewed text stored privately for one checkout."""
from contextlib import contextmanager, ExitStack
from dataclasses import asdict, dataclass
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat

from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .agent_profiles import _text
from .vault import base_dir

FILENAME = "agent-memory.json"
MAX_ENTRIES = 100
TEXT_LIMIT = 8192
CONTEXT_LIMIT = 16 * 1024
FILE_LIMIT = 4 * 1024 * 1024
ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class Memory:
    id: str
    title: str
    text: str
    source: str = ""
    pinned: bool = False

    def matches(self, query):
        return any(query in field.casefold() for field in (self.title, self.text, self.source))


def _entry(memory_id, title, text, source="", pinned=False):
    if not isinstance(memory_id, str) or not ID.fullmatch(memory_id):
        raise ValueError("Invalid memory ID.")
    if type(pinned) is not bool:
        raise ValueError("Invalid memory pin.")
    return Memory(memory_id, _text(title, "Title", 120),
                  _text(text, "Memory text", TEXT_LIMIT, multiline=True),
                  _text(source, "Source", 200) if source != "" else "", pinned)


class MemoryLibrary:
    def __init__(self, repo, state_dir=None):
        self.repo = Path(repo).resolve()
        self.base = base_dir(state_dir)
        self.project = hashlib.sha256(os.fsencode(self.repo)).hexdigest()

    @contextmanager
    def _open(self, *, write=False, create=False):
        resolved = self.base.resolve()
        if resolved.is_relative_to(self.repo) or any(
                (parent / ".git").exists() for parent in (resolved, *resolved.parents)):
            raise ValueError("Keep agent memory outside Git working trees.")
        with ExitStack() as stack:
            try:
                if create:
                    self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
                parent = os.open(self.base, DIR_FLAGS)
                stack.callback(os.close, parent)
                check_private(parent, "directory", stat.S_ISDIR)
                if create:
                    try:
                        os.mkdir(self.project, 0o700, dir_fd=parent)
                    except FileExistsError:
                        pass
                    else:
                        os.fsync(parent)
                directory = os.open(self.project, DIR_FLAGS, dir_fd=parent)
            except FileNotFoundError:
                if create:
                    raise
                yield None, {}
                return
            stack.callback(os.close, directory)
            check_private(directory, "directory", stat.S_ISDIR)
            fcntl.flock(directory, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield directory, self._read(directory)

    @staticmethod
    def _read(directory):
        try:
            record = read_json(directory, FILENAME, FILE_LIMIT)
        except FileNotFoundError:
            return {}
        if (not isinstance(record, dict) or set(record) != {"version", "entries"}
                or type(record["version"]) is not int or record["version"] not in (1, 2)
                or not isinstance(record["entries"], list) or len(record["entries"]) > MAX_ENTRIES):
            raise ValueError("Invalid agent memory library.")
        entries = {}
        fields = {"id", "title", "text", "source"}
        if record["version"] == 2:
            fields.add("pinned")
        for raw in record["entries"]:
            if not isinstance(raw, dict) or set(raw) != fields:
                raise ValueError("Invalid agent memory record.")
            entry = _entry(raw["id"], raw["title"], raw["text"], raw["source"],
                           raw.get("pinned", False))
            if entry.id in entries:
                raise ValueError("Duplicate agent memory ID.")
            entries[entry.id] = entry
        return entries

    @staticmethod
    def _write(directory, entries):
        write_json(directory, FILENAME, {"version": 2,
                   "entries": [asdict(entry) for entry in entries.values()]}, ensure_ascii=False)

    @staticmethod
    def _get(entries, memory_id, expected=None):
        try:
            entry = entries[memory_id]
        except KeyError as exc:
            raise ValueError("This memory no longer exists.") from exc
        if expected is not None and entry != expected:
            raise ValueError("This memory changed in another window. Reopen it to see the current version.")
        return entry

    def list(self, query=""):
        query = query.strip().casefold()
        with self._open() as (_, entries):
            return sorted((entry for entry in entries.values()
                           if entry.matches(query)),
                          key=lambda entry: (entry.title.casefold(), entry.id))

    def defaults(self):
        """Return the owner's pinned memories for a new interactive launch."""
        return tuple(entry for entry in self.list() if entry.pinned)

    def get(self, memory_id):
        with self._open() as (_, entries):
            return self._get(entries, memory_id)

    def create(self, title, text, source="", *, pinned=False):
        entry = _entry(secrets.token_hex(16), title, text, source, pinned)
        with self._open(write=True, create=True) as (directory, entries):
            if len(entries) >= MAX_ENTRIES:
                raise ValueError(f"A project keeps at most {MAX_ENTRIES} memories.")
            if entry.id in entries:
                raise ValueError("Memory ID already exists. Try saving again.")
            entries[entry.id] = entry
            self._write(directory, entries)
        return entry

    def update(self, memory_id, title, text, *, expected=None, pinned=None):
        with self._open(write=True) as (directory, entries):
            original = self._get(entries, memory_id, expected)
            entry = _entry(memory_id, title, text, original.source,
                           original.pinned if pinned is None else pinned)
            if entry != original:
                entries[memory_id] = entry
                self._write(directory, entries)
        return entry

    def delete(self, memory_id, *, expected=None):
        with self._open(write=True) as (directory, entries):
            self._get(entries, memory_id, expected)
            del entries[memory_id]
            self._write(directory, entries)

    def render(self, ids, *, expected=None):
        """Return the exact selected text. Source labels stay on the desktop."""
        _, context = self.review(ids, expected=expected)
        return context

    def review(self, ids, *, expected=None):
        """Read the selected entries and their preview from one snapshot."""
        reviewed = tuple(dict.fromkeys(ids))
        if not reviewed:
            selected = ()
        else:
            with self._open() as (_, entries):
                selected = tuple(self._get(entries, memory_id) for memory_id in reviewed)
        if expected is not None and selected != tuple(expected):
            raise ValueError("The selected memories changed. Choose memories again to review the current text.")
        if not selected:
            return (), ""
        context = "Owner-selected project memory:\n\n" + "\n\n".join(
            f"{entry.title}\n{entry.text}" for entry in selected)
        if len(context.encode("utf-8")) > CONTEXT_LIMIT:
            raise ValueError(f"Select up to {CONTEXT_LIMIT:,} UTF-8 bytes of memory context.")
        return selected, context
