"""Review and recover profile changes that span the shell's independent stores."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path

if __package__:
    from . import desktop_profile as profile, user_settings
else:
    import desktop_profile as profile
    import user_settings


_LIMIT = 32 * 1024
_SOURCES = ("dock", "shortcuts")


class Stale(ValueError):
    """The reviewed choice changed or became unavailable before it could be saved."""


def shell_history(data):
    history = data.get("profileUndo")
    if history is None:
        return None
    if not isinstance(history, dict) or history.keys() != {"before", "applied"}:
        raise ValueError("Invalid shell import history.")
    return {key: profile.snapshot(prefs) for key, prefs in history.items()}


def _difference(before, after):
    return {key: [before.get(key), value] for key, value in after.items() if before.get(key) != value}


def _available_changes(changes, current):
    return {key: before for key, (before, applied) in changes.items() if current.get(key) == applied}


def _apply_shortcuts(data, changes):
    overrides = dict(data.get("shortcuts", {}))
    for name, keys in changes.items():
        if keys is None:
            overrides.pop(name, None)
        else:
            overrides[name] = keys
    updated = dict(data)
    if overrides:
        updated["shortcuts"] = overrides
    else:
        updated.pop("shortcuts", None)
    return updated


def shortcut_overrides(data):
    part = data.get("shortcuts", {})
    if not isinstance(part, dict):
        raise ValueError("Invalid local shortcut preferences.")
    return user_settings.check_section("shortcuts", part, [], profile.SHORTCUT_ACTIONS)


def shortcut_changes(data, requested, fixed_keys):
    """Plan a partial merge. Conflicting actions and the bindings they depend on stay in place."""
    before = shortcut_overrides(data)
    defaults = user_settings.shortcut_defaults()
    current = user_settings.resolved(user_settings.effective(user_settings.check(data)[0]))
    commands = user_settings.check_section("commands", data.get("commands", []), [], defaults) or []
    reserved = set(fixed_keys) | {entry["keys"] for entry in commands}
    damaged = data.get("shortcuts", {}).keys() - before.keys()
    missing = {name for name in requested if name not in defaults or name in damaged}
    candidates = {name: pair for name, pair in _difference(before, requested).items() if name not in missing}
    conflicts = {}
    while candidates:
        desired = dict(current)
        desired.update({name: defaults[name] if keys is None else keys for name, (_, keys) in candidates.items()})
        collisions = {}
        for name in candidates:
            keys = desired[name]
            if keys and (keys in reserved or any(other != name and held == keys for other, held in desired.items())):
                collisions[name] = keys
        if not collisions:
            break
        conflicts.update(collisions)
        for name in collisions:
            del candidates[name]
    return candidates, conflicts, missing, current


def _check_changes(changes):
    if not isinstance(changes, dict) or changes.keys() - set(_SOURCES):
        raise ValueError("Invalid profile recovery changes.")
    for source, values in changes.items():
        if not isinstance(values, dict):
            raise ValueError("Invalid profile recovery changes.")
        for name, pair in values.items():
            if not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]:
                raise ValueError("Invalid profile recovery change.")
            for value in pair:
                if source == "dock":
                    profile.dock_value(name, value)
                elif name not in profile.SHORTCUT_ACTIONS or (
                        value is not None and profile.shortcut_keys(name, value) != value):
                    raise ValueError("Invalid profile recovery shortcut.")


def _check_record(record):
    if record is None:
        return
    if (not isinstance(record, dict) or record.keys() != {"anchor", "shell", "changes"}
            or type(record["shell"]) is not bool or (record["shell"] and record["anchor"] is None)):
        raise ValueError("Invalid profile recovery record.")
    if shell_history({"profileUndo": record["anchor"]}) != record["anchor"]:
        raise ValueError("Invalid shell import history in recovery record.")
    _check_changes(record["changes"])


def record(anchor, shell, changes):
    return {"anchor": anchor, "shell": shell, "changes": changes}


class ProfileStores:
    def __init__(self, settings):
        self.settings = settings
        root = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
        self.directory = Path(root) / "kazeni"
        self.dock_path = self.directory / "dock.json"
        self.journal = self.directory / "profile-history.json"

    @contextmanager
    def locked(self):
        """Keep two Settings windows from recovering or applying the same transaction concurrently."""
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with profile._profile_directory(self.journal) as directory:
            fd = os.open(".profile-history.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                         | os.O_NONBLOCK, 0o600, dir_fd=directory)
            try:
                profile._regular_file(os.fstat(fd).st_mode)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield
            finally:
                os.close(fd)

    @staticmethod
    def _read(path):
        try:
            raw = profile.read_regular(path, _LIMIT)
        except FileNotFoundError:
            return b"", {}
        data = user_settings.load(raw)
        return raw, data

    def read(self):
        _, data = self._read(self.journal)
        if not data:
            return {"record": None, "pending": None}
        if data.keys() != {"record", "pending"}:
            raise ValueError("Invalid profile recovery journal.")
        _check_record(data["record"])
        pending = data["pending"]
        if pending is not None:
            if (not isinstance(pending, dict) or pending.keys() != {"next", "changes", "waitShell", "sameAnchor"}
                    or pending["next"] is None or type(pending["waitShell"]) is not bool
                    or type(pending["sameAnchor"]) is not bool):
                raise ValueError("Invalid interrupted import.")
            _check_record(pending["next"])
            _check_changes(pending["changes"])
        return data

    def _save(self, data):
        raw = (json.dumps(data, indent=2) + "\n").encode()
        if len(raw) > _LIMIT:
            raise ValueError("Profile recovery journal is too large.")
        profile.write_regular(self.journal, raw)

    def dock(self):
        _, data = self._read(self.dock_path)
        return profile.dock_snapshot(data, exact=False)

    def shortcut_data(self):
        self.settings.read()
        if self.settings.error or self.settings.newer:
            raise ValueError("The local shortcut settings are unavailable.")
        return self.settings.data

    def _write_dock(self, changes, restoring):
        for _ in range(3):
            raw, data = self._read(self.dock_path)
            current = profile.dock_snapshot(data, exact=False)
            patch = _available_changes(changes, current) if restoring else {
                name: after for name, (before, after) in changes.items() if current[name] == before
            }
            if not restoring and len(patch) != len(changes):
                raise Stale()
            if not patch:
                return

            def unchanged():
                return self._read(self.dock_path)[0] == raw

            try:
                content = (json.dumps(data | patch, indent=2, ensure_ascii=False) + "\n").encode()
                if len(content) > _LIMIT:
                    raise ValueError("The dock preferences are too large.")
                profile.write_regular(self.dock_path, content, unchanged=unchanged)
                return
            except user_settings.Changed:
                continue
        raise Stale()

    def _write_shortcuts(self, changes, restoring, fixed_keys):
        for _ in range(3):
            data = self.shortcut_data()
            current = shortcut_overrides(data)
            desired = _available_changes(changes, current) if restoring else {
                name: after for name, (before, after) in changes.items() if current.get(name) == before
            }
            patch, _, _, _ = shortcut_changes(data, desired, fixed_keys)
            if not restoring and patch != changes:
                raise Stale()
            if not patch:
                return
            desired = {name: after for name, (_, after) in patch.items()}
            try:
                # The profile owns only the reviewed shortcut entries. Avoid pruning other settings.
                self.settings.write(_apply_shortcuts(data, desired), user_settings.check(data)[1],
                                    expected=self.settings.raw)
                self._sync_settings_directory()
                return
            except user_settings.Changed:
                continue
        raise Stale()

    def _sync_settings_directory(self):
        fd = os.open(self.settings.target().parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _restore_changes(self, changes, fixed_keys):
        if changes.get("shortcuts"):
            self._write_shortcuts(changes["shortcuts"], True, fixed_keys)
        if changes.get("dock"):
            self._write_dock(changes["dock"], True)

    def stage(self, state, next_record, changes, wait_shell, fixed_keys, *, same_anchor=False):
        pending = {"next": next_record, "changes": {}, "waitShell": wait_shell, "sameAnchor": same_anchor}
        staged = {"record": state["record"], "pending": pending}
        writers = {"dock": self._write_dock,
                   "shortcuts": lambda patch, restoring: self._write_shortcuts(patch, restoring, fixed_keys)}
        try:
            for source, patch in changes.items():
                pending["changes"][source] = patch
                self._save(staged)
                try:
                    writers[source](patch, False)
                except Stale:
                    del pending["changes"][source]
                    raise
            if wait_shell:
                self._save(staged)
            else:
                self._save({"record": next_record, "pending": None})
        except (OSError, ValueError, user_settings.SettingsError):
            self._restore_changes(pending["changes"], fixed_keys)
            self._save(state)
            raise

    def settle(self, history, current):
        """Commit a shell-confirmed operation, otherwise roll back its surviving local writes."""
        state = self.read()
        pending = state["pending"]
        if pending is None:
            return state["record"], None
        committed = pending["waitShell"] and history == pending["next"]["anchor"]
        if committed and pending["sameAnchor"]:
            committed = bool(profile.undo_profile(history["before"], history["applied"], current))
        active = pending["next"] if committed else state["record"]
        if not committed:
            self._restore_changes(pending["changes"], set())
        self._save({"record": active, "pending": None})
        return active, committed
