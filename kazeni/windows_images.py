"""Registered Windows runner images, their descriptions and their evaluation expiry.

The registry is one private record in the state directory. A description is a small JSON file
beside the image, named IMAGE.json. Reading either never opens the image itself, so a refresh
stays cheap for a large file. KAZENI_WINDOWS_IMAGE takes precedence over the registry when it is set.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from . import ci, vm, windows
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json

REGISTRY = "windows-images.json"
DIGESTS = "windows-image-digests.json"
VARIABLE = "KAZENI_WINDOWS_IMAGE"
MAX_IMAGES = 32
MAX_RECORD = 64 * 1024
MAX_DESCRIPTION = 16 * 1024
MAX_TOOLS = 32
WARN_DAYS = 14
DAY = 86400
REFUSED = ("missing", "changed", "expired")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_TOOL = re.compile(r"[A-Za-z0-9.][A-Za-z0-9 .+#-]{0,31}")
_VERSION = re.compile(r"[0-9][0-9A-Za-z.+_-]{0,39}")
_BUILD = re.compile(r"[0-9]{1,8}(?:\.[0-9]{1,8}){0,3}")
_SHA256 = re.compile(r"[a-f0-9]{64}")


class Unavailable(ValueError):
    """No usable Windows image. The message is safe to show to any client."""


def _date(value):
    return time.strftime("%d %B %Y", time.gmtime(value)).lstrip("0")


# Descriptions ---------------------------------------------------------------

def description_path(image):
    return Path(str(image) + ".json")


def _stamp(path):
    """Size and modification time. Device numbers can change when the computer restarts."""
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise FileNotFoundError("Not a regular file")
    return [info.st_size, info.st_mtime_ns]


def _whole(value, limit=2 ** 63):
    return type(value) is int and 0 <= value < limit


def validate(value):
    """Return a description with exactly the expected fields, or refuse it."""
    times = 253402300800  # The year 10000, which is as far as dates can be shown.
    if (not isinstance(value, dict)
            or value.keys() != {"version", "edition", "build", "tools", "built_at", "evaluation", "expires_at",
                                "size", "mtime_ns", "sha256"}
            or value["version"] != 1 or type(value["evaluation"]) is not bool
            or not isinstance(value["edition"], str) or not 0 < len(value["edition"]) <= 128
            or not value["edition"].isprintable()
            or not isinstance(value["build"], str) or not _BUILD.fullmatch(value["build"])
            or not _whole(value["built_at"], times) or not _whole(value["size"]) or not _whole(value["mtime_ns"])
            or not (value["expires_at"] is None or _whole(value["expires_at"], times))
            or not isinstance(value["sha256"], str) or not _SHA256.fullmatch(value["sha256"])
            or not isinstance(value["tools"], list) or len(value["tools"]) > MAX_TOOLS):
        raise ValueError("Invalid Windows image description")
    for tool in value["tools"]:
        if (not isinstance(tool, dict) or tool.keys() != {"name", "version"}
                or not all(isinstance(text, str) for text in tool.values())
                or not _TOOL.fullmatch(tool["name"]) or not _VERSION.fullmatch(tool["version"])):
            raise ValueError("Invalid tool in the Windows image description")
    return value


def read_description(image):
    """Read the file beside an image, or return None when there is none."""
    try:
        fd = os.open(description_path(image), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("The Windows image description must be a readable regular file") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            raise ValueError("The Windows image description must be a regular file that only you can change")
        data = stream.read(MAX_DESCRIPTION + 1)
    if len(data) > MAX_DESCRIPTION:
        raise ValueError("The Windows image description is too large")
    try:
        return validate(json.loads(data))
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError("Invalid Windows image description") from None


def write_description(image, value):
    target = description_path(image)
    temporary = target.with_name(f".{secrets.token_hex(16)}.tmp")
    data = json.dumps(validate(value), indent=1, ensure_ascii=False).encode() + b"\n"
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


# Registry -------------------------------------------------------------------

@contextmanager
def _state(base, *, write=False):
    fd = os.open(base, DIR_FLAGS)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        if write:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _registry(state):
    try:
        value = read_json(state, REGISTRY, MAX_RECORD)
    except FileNotFoundError:
        return {"version": 1, "default": None, "images": {}}
    except ValueError as exc:
        raise ValueError("The Windows image registry is damaged") from exc
    images = value.get("images") if isinstance(value, dict) else None
    if (not isinstance(images, dict) or value.get("version") != 1 or len(images) > MAX_IMAGES
            or not (value.get("default") is None or value["default"] in images)):
        raise ValueError("The Windows image registry is damaged")
    for name, entry in images.items():
        if (not _NAME.fullmatch(name) or not isinstance(entry, dict) or not isinstance(entry.get("path"), str)
                or not os.path.isabs(entry["path"]) or not isinstance(entry.get("stamp"), list)
                or not (entry.get("sha256") is None or isinstance(entry["sha256"], str))):
            raise ValueError("The Windows image registry is damaged")
    return value


def _name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("Use an image name of 1–64 letters, digits, dots, dashes and underscores")
    return name


def _entry(registry, name):
    if _name(name) not in registry["images"]:
        raise ValueError(f"No Windows image is registered as {name}")
    return registry["images"][name]


def _view(path, entry=None, now=None):
    """Describe an image as it is now, without reading the image itself."""
    row = dict(path=str(path), state="undescribed", edition=None, build=None, tools=[], built_at=None,
               evaluation=None, expires_at=None, days_left=None, message=None)
    try:
        stamp = _stamp(path)
    except OSError:
        return dict(row, state="missing", message="The Windows image file is missing or unreadable.")
    if entry and stamp != entry["stamp"]:
        return dict(row, state="changed", message="The Windows image changed after it was registered. "
                                                  "Check the file, then add it again.")
    unknown = "Its edition, tools and expiry are unknown. Describe it with scripts/windows-image.py --describe."
    try:
        found = read_description(path)
    except ValueError as exc:
        return dict(row, message=f"{exc}. {unknown}")
    if found is None:
        return dict(row, message="The Windows image has no description. " + unknown)
    if [found["size"], found["mtime_ns"]] != stamp and not (
            entry and entry.get("sha256") == found["sha256"] and found["size"] == stamp[0]):
        return dict(row, message="The description beside the Windows image belongs to another file. " + unknown)
    row.update({key: found[key] for key in ("edition", "build", "tools", "built_at", "evaluation", "expires_at")},
               state="ready")
    if row["expires_at"] is not None:
        left = row["expires_at"] - (time.time() if now is None else now)
        row["days_left"] = max(0, int(left // DAY))
        if left <= 0:
            row.update(state="expired", message=f"The Windows evaluation expired on {_date(row['expires_at'])}. Windows "
                                                "would shut down during a job. Build a new image.")
        elif left <= WARN_DAYS * DAY:
            days = f"{row['days_left']} day{'' if row['days_left'] == 1 else 's'}" if row["days_left"] else "less than a day"
            row.update(state="expiring", message=f"The Windows evaluation expires in {days}, on "
                                                 f"{_date(row['expires_at'])}. Build a new image before then.")
    return row


def listing(base):
    """Every known image. ``active`` marks the one that a new Windows job would use."""
    with _state(base) as state:
        registry = _registry(state)
    rows = []
    if override := os.environ.get(VARIABLE):
        path = Path(override)
        row = _view(path.resolve()) if path.is_absolute() else dict(
            _view(Path("/")), path=override, message=f"{VARIABLE} must be an absolute path.")
        rows.append(dict(name=VARIABLE, source="environment", default=False, active=True, **row))
    for name, entry in sorted(registry["images"].items()):
        default = name == registry["default"]
        rows.append(dict(name=name, source="registry", default=default, active=default and not override,
                         **_view(Path(entry["path"]), entry)))
    return rows


def public(rows):
    """The same rows without host paths, for HTTP and MCP clients."""
    return [{key: value for key, value in row.items() if key != "path"} for row in rows]


def show(base, name):
    for row in listing(base):
        if row["name"] == name:
            return row
    raise ValueError(f"No Windows image is registered as {_name(name)}")


def add(base, name, path):
    """Register an image, or register the same path again after it changed."""
    _name(name)
    if name == VARIABLE:
        raise ValueError(f"{VARIABLE} is reserved for the environment variable")
    try:
        image = Path(path).absolute().resolve(strict=True)
        windows.check_image(image)
        stamp = _stamp(image)
    except OSError as exc:
        raise ValueError(f"Could not read the Windows image: {exc.strerror or exc}") from exc
    found = read_description(image)
    sha256 = None
    if found and [found["size"], found["mtime_ns"]] != stamp:
        # A copy has a new modification time. Its contents show whether the description still applies.
        if found["size"] != stamp[0] or digest(base, image) != found["sha256"]:
            raise ValueError("The description beside this image belongs to another file. Describe the image again.")
        sha256 = found["sha256"]
    with _state(base, write=True) as state:
        registry = _registry(state)
        previous = registry["images"].get(name)
        if previous and previous["path"] != str(image):
            raise ValueError(f"{name} is already registered for another file. Remove it first or choose another name.")
        if not previous and len(registry["images"]) >= MAX_IMAGES:
            raise ValueError(f"At most {MAX_IMAGES} Windows images can be registered")
        if not registry["images"]:
            registry["default"] = name
        registry["images"][name] = dict(path=str(image), stamp=stamp, sha256=sha256, added_at=int(time.time()))
        write_json(state, REGISTRY, registry)
    return show(base, name)


def set_default(base, name):
    with _state(base, write=True) as state:
        registry = _registry(state)
        _entry(registry, name)
        registry["default"] = name
        write_json(state, REGISTRY, registry)
    return show(base, name)


def remove(base, name):
    """Forget an image. The file and its description stay where they are."""
    with _state(base, write=True) as state:
        registry = _registry(state)
        entry = _entry(registry, name)
        del registry["images"][name]
        if registry["default"] == name:
            registry["default"] = None
        write_json(state, REGISTRY, registry)
    return dict(name=name, path=entry["path"], removed=True, default=registry["default"])


# Use by jobs ----------------------------------------------------------------

def current(base):
    return next((row for row in listing(base) if row["active"]), None)


def select(base, repo):
    """Return the image for a new Windows job, or explain why no job can start."""
    row = current(base)
    if row is None:
        raise Unavailable("windows-x64 requires a prepared Windows image. Register one with kazeni ci images add, "
                          f"choose one with kazeni ci images default, or set {VARIABLE}.")
    if row["state"] in REFUSED:
        raise Unavailable(row["message"] if row["source"] == "registry" else f"{VARIABLE}: {row['message']}")
    path = Path(row["path"])
    if path.is_relative_to(repo):
        raise Unavailable("The Windows image must be outside the repository.")
    return path


def require(base, repo, jobs):
    """Refuse a plan with Windows jobs now if they could not start."""
    if any(job["runs_on"] == "windows-x64" for job in jobs.values()):
        try:
            windows.check_image(select(base, repo))
        except Unavailable:
            raise
        except (OSError, ValueError) as exc:
            # The text of an OSError contains the image's path, which clients must not see.
            reason = exc.strerror or "it cannot be read" if isinstance(exc, OSError) else str(exc)[:200]
            raise Unavailable(f"The Windows image cannot be used: {reason}") from exc


def recheck(base, image):
    """Refuse a queued job whose image expired or was replaced while it waited."""
    with _state(base) as state:
        entries = [entry for entry in _registry(state)["images"].values() if entry["path"] == str(image)]
    named = os.environ.get(VARIABLE)
    if not entries or named and Path(named).resolve() == Path(image):
        entries.append(None)  # The environment variable needs no registration.
    rows = [_view(Path(image), entry) for entry in entries]
    if all(row["state"] in REFUSED for row in rows):
        raise Unavailable(rows[-1]["message"])


def digest(base, image):
    """The image's SHA-256, computed again only when the file's identity changes."""
    def identity():
        info = os.stat(image)
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

    def saved(state):
        try:
            value = read_json(state, DIGESTS, MAX_RECORD)
        except (FileNotFoundError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    before = identity()
    # A second change within one clock tick would leave the same times.
    settled = time.time_ns() - before[-1] > 50_000_000
    with _state(base) as state:
        known = saved(state).get(str(image))
    if isinstance(known, dict) and known.get("identity") == before and _SHA256.fullmatch(str(known.get("sha256"))):
        return known["sha256"]
    result = ci.digest(Path(image))
    if identity() != before:
        raise ValueError("The Windows image changed while it was read")
    with _state(base, write=True) as state:
        values = {path: value for path, value in saved(state).items() if os.path.exists(path)}
        values.pop(str(image), None)
        values = dict(list(values.items())[-MAX_IMAGES:])
        if settled:
            values[str(image)] = dict(identity=before, sha256=result)
        write_json(state, DIGESTS, values)
    return result


# Asking an image about itself -------------------------------------------------

GUEST_SCRIPT = "C:\\kazeni-describe.ps1"
GUEST_CHECKS = "C:\\kazeni-describe.json"
# The application ID is the one Microsoft gives every Windows edition.
PROBE = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }
try {
    $system = Get-CimInstance Win32_OperatingSystem
    $filter = "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f' AND PartialProductKey IS NOT NULL"
    $licence = @(Get-CimInstance SoftwareLicensingProduct -Filter $filter)[0]
    $checks = Get-Content -Raw 'C:\kazeni-describe.json' | ConvertFrom-Json
    $tools = @(foreach ($item in $checks) {
        $found = "$(cmd.exe /c "$($item.check) 2>&1")"
        if ($LASTEXITCODE -eq 0) { @{ name = $item.name; output = $found.Substring(0, [Math]::Min(300, $found.Length)) } }
    })
    $report = @{
        edition = [string]$system.Caption
        build = [string]$system.Version
        evaluation = [bool]($licence.Description -match 'EVAL')
        minutes = [long]$licence.GracePeriodRemaining
        tools = $tools
    }
    [Console]::Out.WriteLine('KAZENI-IMAGE ' + (ConvertTo-Json $report -Compress -Depth 4))
} catch {
    [Console]::Out.WriteLine('KAZENI-ERROR ' + $_.Exception.Message)
    exit 3
}
exit 0
"""


def parse_report(output, checks):
    """Turn the guest's untrusted answer into bounded facts. Tool names come from the host."""
    lines = [line for line in output.decode("utf-8", "replace").splitlines() if line.startswith("KAZENI-IMAGE ")]
    try:
        report = json.loads(lines[0][13:]) if len(lines) == 1 and len(lines[0]) <= MAX_DESCRIPTION else None
    except (ValueError, RecursionError):
        report = None
    if not isinstance(report, dict) or not isinstance(report.get("tools"), list) or len(report["tools"]) > len(checks):
        raise ValueError("Invalid description from the Windows guest")
    edition = windows._label(report.get("edition")).strip()
    build = report.get("build")
    minutes = report.get("minutes")
    if (not edition or not isinstance(build, str) or not _BUILD.fullmatch(build)
            or type(report.get("evaluation")) is not bool or not _whole(minutes, 3650 * 1440)):
        raise ValueError("Invalid description from the Windows guest")
    tools = {}
    for tool in report["tools"]:
        name = tool.get("name") if isinstance(tool, dict) else None
        if not isinstance(name, str) or name not in checks or name in tools:
            raise ValueError("Invalid tool from the Windows guest")
        version = re.search(r"[0-9]{1,8}(?:\.[0-9]{1,8}){1,3}", windows._label(tool.get("output"), 300))
        if version:
            tools[name] = version[0]
    return dict(edition=edition, build=build, evaluation=report["evaluation"], minutes=minutes,
                tools=[dict(name=checks[name].get("label", name), version=tools[name]) for name in checks if name in tools])


def ask(work, guest, checks, deadline):
    """Run the fixed script in a started guest and return its validated answer."""
    def check():
        if guest.poll() is not None:
            raise RuntimeError(f"Windows VM exited early (status {guest.returncode})")
        if time.monotonic() >= deadline:
            raise TimeoutError("Windows did not describe itself in time")

    while not (work / "qga").exists():
        check()
        time.sleep(0.05)
    with vm.channel(work, "qga") as connection:
        agent = windows.Agent(connection, check)
        windows.handshake(agent)
        windows.inspect(agent)
        commands = [dict(name=name, check=tool["check"]) for name, tool in checks.items()]
        windows.write_file(agent, GUEST_CHECKS, [json.dumps(commands).encode()])
        windows.write_file(agent, GUEST_SCRIPT, [PROBE.replace("\n", "\r\n").encode()])
        pid = windows.start(agent, ["-File", GUEST_SCRIPT], True)
        code, output, _ = windows.wait(agent, pid, check)
    if code:
        raise RuntimeError(f"Windows could not describe itself (exit {code}): {windows._message(output)}")
    return parse_report(output, checks)


def describe(image, checks, work, *, expires_at=None, minutes=20):
    """Start an image once, offline and on a temporary overlay, and write IMAGE.json beside it."""
    image, work = Path(image).resolve(strict=True), Path(work)
    before = ci.image_identity(image)
    guest = windows.launch(work, image)
    try:
        facts = ask(work, guest, checks, time.monotonic() + minutes * 60)
    finally:
        vm.stop(guest)
    left = facts.pop("minutes")
    if not facts["evaluation"]:
        expires_at = None  # An activated licence does not end, and other licences do not shut Windows down.
    elif expires_at is None:
        expires_at = int(time.time()) + left * 60
    size, mtime = _stamp(image)
    value = dict(facts, version=1, built_at=mtime // 10 ** 9, expires_at=expires_at, size=size, mtime_ns=mtime,
                 sha256=ci.digest(image))
    if ci.image_identity(image) != before:
        raise ValueError("The Windows image changed while it was described")
    write_description(image, value)
    return value
