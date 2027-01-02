"""Verification and per-account state for the Kazeni declarative queue widget."""

import base64
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import tempfile

ASSETS = Path(__file__).resolve().with_name("extensions")
QUEUE_ID = "kazeni.queue"
QUEUE_ACCESS = "local-job-counts"
PUBLISHER = "Kazeni preview"
SIGNER = "kazeni-preview"
KEY_FINGERPRINT = "dfc5a7624a2d494f1efa59b89c7a1b7b7cf9ed4e7844d8873692c2957854285e"
BUNDLE_LIMIT = 8192
STATE_LIMIT = 32768
VERSION = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
PERMISSION = re.compile(r"[a-z][a-z0-9.-]{0,47}")
GUEST_DEVICES = ("/dev/kazeni-task", "/dev/virtio-ports/org.kazeni.agent")


class ExtensionError(ValueError):
    pass


def state_home():
    base = Path(os.environ.get("XDG_STATE_HOME", ""))
    return base if base.is_absolute() else Path.home() / ".local/state"


def recovery_mode():
    return os.environ.get("KAZENI_NO_EXTENSIONS") == "1"


def owner_desktop():
    for path in GUEST_DEVICES:
        try:
            os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False
    return True


def version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ExtensionError("Invalid version in the widget manifest.")
    return tuple(map(int, value.split(".")))


def kazeni_version():
    if (ASSETS.parent.parent / "packaging/PKGBUILD").is_file():
        return (0, 61, 0)
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    if release.get("ID") == "kazeni":
        return version(release.get("VERSION_ID"))
    raise ExtensionError("Could not identify the installed Kazeni version.")


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def _unique_pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ExtensionError("Duplicate JSON field.")
        data[key] = value
    return data


def _invalid_constant(_):
    raise ExtensionError("Invalid number in JSON data.")


def parse(data):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs,
                          parse_constant=_invalid_constant, parse_float=_invalid_constant)
    except (ValueError, RecursionError):
        raise ExtensionError("Invalid widget JSON data.") from None


def read_regular(path, limit, *, dir_fd=None, private=False):
    """Bound reads and reject special files before trying to read them."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ExtensionError("The widget data must be a regular file.")
        if private and (info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1):
            raise PermissionError("The extension state must be private.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ExtensionError("The widget data exceeds the size limit.")
    return data


def _exact(value, fields):
    return isinstance(value, dict) and value.keys() == set(fields)


def _verify(manifest, signature):
    key = read_regular(ASSETS / "preview-ed25519.pem", 1024)
    if hashlib.sha256(key).hexdigest() != KEY_FINGERPRINT:
        raise ExtensionError("The trusted widget key is damaged.")
    # Ed25519 verification in OpenSSL needs a seekable input. Anonymous files avoid writing
    # attacker-controlled data into the state directory or passing it as shell arguments.
    with ExitStack() as stack:
        paths, descriptors = [], []
        for data in (key, signature, canonical(manifest)):
            stream = stack.enter_context(os.fdopen(os.memfd_create("kazeni-widget", os.MFD_CLOEXEC), "w+b"))
            stream.write(data)
            stream.flush()
            stream.seek(0)
            descriptors.append(stream.fileno())
            paths.append(f"/proc/self/fd/{stream.fileno()}")
        pubkey, signed, payload = paths
        try:
            result = subprocess.run(
                ["/usr/bin/openssl", "pkeyutl", "-verify", "-pubin", "-rawin",
                 "-inkey", pubkey, "-sigfile", signed, "-in", payload],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={"LC_ALL": "C"}, pass_fds=tuple(descriptors),
                timeout=2, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise ExtensionError("Could not verify the widget signature.") from None
    if result.returncode:
        raise ExtensionError("The widget signature is invalid.")


@dataclass(frozen=True)
class Inspection:
    name: str
    publisher: str
    signer: str
    release: str
    minimum: str
    before: str
    permissions: tuple[str, ...]
    problem: str = ""


def inspect(bundle, installed_version=None):
    """Return displayable metadata only after signature verification."""
    fields = ("format", "id", "name", "publisher", "signer", "version", "kazeni", "permissions", "widget")
    if not _exact(bundle, ("manifest", "signature")) or not _exact(bundle["manifest"], fields):
        raise ExtensionError("Unknown widget bundle fields or format.")
    manifest = bundle["manifest"]
    if manifest["signer"] != SIGNER:
        raise ExtensionError("The widget signer is not trusted.")
    signature = bundle["signature"]
    if not isinstance(signature, str) or len(signature) != 88:
        raise ExtensionError("Invalid widget signature encoding.")
    try:
        signature = base64.b64decode(signature, validate=True)
    except ValueError:
        raise ExtensionError("Invalid widget signature encoding.") from None
    if len(signature) != 64 or base64.b64encode(signature).decode("ascii") != bundle["signature"]:
        raise ExtensionError("Invalid widget signature encoding.")

    _verify(manifest, signature)
    name = manifest["name"]
    permissions = manifest["permissions"]
    compatibility = manifest["kazeni"]
    if (type(manifest["format"]) is not int or manifest["format"] != 1
            or manifest["id"] != QUEUE_ID or manifest["publisher"] != PUBLISHER
            or not isinstance(name, str) or not 1 <= len(name) <= 64 or not name.isprintable()
            or not _exact(compatibility, ("min", "before"))
            or not isinstance(permissions, list) or len(permissions) > 8
            or any(not isinstance(item, str) or not PERMISSION.fullmatch(item) for item in permissions)
            or len(set(permissions)) != len(permissions)):
        raise ExtensionError("Unsupported widget manifest.")
    release = manifest["version"]
    minimum, before = compatibility["min"], compatibility["before"]
    version(release)
    low, high = version(minimum), version(before)
    if low >= high:
        raise ExtensionError("Invalid Kazeni compatibility range.")
    current = kazeni_version() if installed_version is None else installed_version
    problem = ""
    if permissions != [QUEUE_ACCESS]:
        problem = "This widget requests unsupported permissions."
    elif manifest["widget"] != {"kind": "queue-counts"}:
        problem = "This widget uses unsupported controls."
    elif not low <= current < high:
        problem = "This widget is incompatible with this version of Kazeni."
    return Inspection(name, PUBLISHER, SIGNER, release, minimum, before, tuple(permissions), problem)


def read_bundle(path):
    return parse(read_regular(path, BUNDLE_LIMIT))


def empty_state():
    return dict(format=1, paused=False, current=None, previous=None, granted=False, enabled=False)


def _checked_state(data):
    if (not _exact(data, empty_state()) or type(data["format"]) is not int or data["format"] != 1
            or any(type(data[field]) is not bool for field in ("granted", "enabled", "paused"))
            or any(data[field] is not None and not isinstance(data[field], dict)
                   for field in ("current", "previous"))
            or (data["enabled"] and (not data["granted"] or data["paused"]))
            or (data["current"] is None and (data["previous"] is not None or data["granted"]))):
        raise ExtensionError("The saved extension state is damaged.")
    return data


class ExtensionStore:
    """One atomic document holds installation, rollback and consent together."""

    def __init__(self, directory=None, installed_version=None):
        self.directory = Path(directory) if directory is not None else state_home() / "kazeni/extensions"
        self.installed_version = installed_version

    @contextmanager
    def _directory(self, create=False):
        if create:
            self.directory.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            self.directory.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.directory, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("The extension state must be private.")
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _read(directory):
        try:
            raw = read_regular("state.json", STATE_LIMIT, dir_fd=directory, private=True)
        except FileNotFoundError:
            return empty_state()
        return _checked_state(parse(raw))

    def state(self):
        try:
            with self._directory() as directory:
                return self._read(directory)
        except FileNotFoundError:
            return empty_state()

    @staticmethod
    def _write(directory, state):
        content = canonical(_checked_state(state))
        if len(content) > STATE_LIMIT:
            raise ExtensionError("The saved extension state exceeds the size limit.")
        # Use the open directory so a path replacement cannot redirect a write.
        with tempfile.NamedTemporaryFile(dir=f"/proc/self/fd/{directory}", prefix=".state-", delete=False) as stream:
            temporary = Path(stream.name).name
            try:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temporary, "state.json", src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass

    @contextmanager
    def _edit(self):
        if not owner_desktop():
            raise ExtensionError("Extensions are unavailable on disposable agent desktops.")
        with self._directory(create=True) as directory:
            flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open("lock", flags, 0o600, dir_fd=directory), "rb") as lock:
                info = os.fstat(lock.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o077 or info.st_nlink != 1):
                    raise PermissionError("The extension lock must be private.")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ExtensionError("Another extension change is in progress. Try again.") from None
                yield directory

    def inspect(self, bundle):
        return inspect(bundle, self.installed_version)

    def _usable(self, bundle):
        details = self.inspect(bundle)
        if details.problem:
            raise ExtensionError(details.problem)
        return details

    def install(self, bundle, *, expected):
        details = self._usable(bundle)
        with self._edit() as directory:
            state = self._read(directory)
            if state != expected:
                raise ExtensionError("Extensions changed during the review. Open the bundle again.")
            if state["current"] is not None:
                previous = self.inspect(state["current"])
                if version(details.release) <= version(previous.release):
                    raise ExtensionError("Choose a newer version or use Roll back.")
                if previous.permissions != details.permissions:
                    state.update(enabled=False, granted=False)
            state.update(previous=state["current"], current=bundle)
            self._write(directory, state)

    def enable(self, *, expected, allow_counts=False):
        with self._edit() as directory:
            state = self._read(directory)
            if state != expected:
                raise ExtensionError("Extensions changed during the review. Review access again.")
            if state["paused"] or recovery_mode():
                raise ExtensionError("Extensions are disabled for this session.")
            self._usable(state["current"])
            if not (state["granted"] or allow_counts is True):
                raise ExtensionError("Allow access to local job counts before enabling.")
            state.update(enabled=True, granted=True)
            self._write(directory, state)

    def disable(self, *, revoke=False):
        with self._edit() as directory:
            state = self._read(directory)
            state["enabled"] = False
            if revoke:
                state["granted"] = False
            self._write(directory, state)

    def pause(self, paused):
        with self._edit() as directory:
            state = self._read(directory)
            state["paused"] = paused
            if paused:
                state["enabled"] = False
            self._write(directory, state)

    def rollback(self, *, expected):
        with self._edit() as directory:
            state = self._read(directory)
            if state != expected:
                raise ExtensionError("Extensions changed during the review. Review the rollback again.")
            previous = self._usable(state["previous"])
            try:
                current = self.inspect(state["current"])
            except (ExtensionError, OSError):
                state.update(enabled=False, granted=False)
            else:
                if current.permissions != previous.permissions:
                    state.update(enabled=False, granted=False)
            state.update(current=state["previous"], previous=None)
            self._write(directory, state)

    def remove(self, *, expected):
        with self._edit() as directory:
            state = self._read(directory)
            if state != expected:
                raise ExtensionError("Extensions changed. Review the removal again.")
            self._write(directory, dict(empty_state(), paused=state["paused"]))

    def reset_damaged_state(self):
        with self._edit() as directory:
            try:
                self._read(directory)
            except ExtensionError:
                self._write(directory, dict(empty_state(), paused=True))
                return
            raise ExtensionError("The saved extension state can be read.")
