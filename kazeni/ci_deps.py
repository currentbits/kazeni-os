"""Owner-approved, content-addressed CI inputs. No URLs come from workflows."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import urllib.parse
import urllib.request

MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
SHA = re.compile(r"[a-f0-9]{64}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.fragment or not url.isprintable()):
        raise ValueError("Dependencies require an owner-approved HTTPS URL without credentials")
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        until = time.monotonic() + 30
        with client.open(url, timeout=10) as response:
            if response.status != 200:
                raise ValueError("Unexpected dependency response")
            data = bytearray()
            while chunk := response.read1(65536):
                if len(data) + len(chunk) > MAX_FILE or time.monotonic() > until:
                    raise ValueError("Dependency download exceeded limit")
                data.extend(chunk)
            return bytes(data)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Dependency download failed ({type(exc).__name__})") from None


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate dependency policy key")
        result[key] = value
    return result


def policy(repo):
    path = Path(os.environ.get("KAZENI_CI_POLICY", ""))
    if not path.is_absolute() or path.is_symlink() or path.resolve().is_relative_to(repo):
        raise ValueError("Set KAZENI_CI_POLICY to an absolute private file outside the repository")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("CI dependency policy must be owner-only (0600)")
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Dependency policy too large")
    config = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(config, dict) or set(config) - {"dependencies", "allow_downloads"}
            or type(config.get("allow_downloads", False)) is not bool
            or not isinstance(config.get("dependencies"), dict)):
        raise ValueError("Invalid dependency policy")
    return config


def verified(data, digest):
    if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Dependency size or SHA-256 verification failed")
    return data


def cached(path):
    if not SHA.fullmatch(path.name) or path.is_symlink() or not path.is_file():
        raise ValueError("Missing or invalid cache entry")
    with path.open("rb") as stream:
        return verified(stream.read(MAX_FILE+1), path.name)


def prepare(owner, jobs):
    names = sorted({key for spec in jobs.values() for key in spec.get("dependencies", [])})
    if not names:
        return {}
    config = policy(owner.repo)
    cache = owner.tasks.parent / "ci-cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    if cache.is_symlink() or cache.stat().st_mode & 0o077 or cache.stat().st_uid != os.getuid():
        raise PermissionError("Unsafe dependency cache")
    resolved = {}
    for key in names:
        entry = config["dependencies"].get(key)
        if (not KEY.fullmatch(key) or not isinstance(entry, dict)
                or set(entry) not in ({"sha256"}, {"sha256", "url"}, {"sha256", "path"})
                or not all(isinstance(value, str) for value in entry.values())
                or not SHA.fullmatch(entry["sha256"])):
            raise ValueError(f"Dependency is missing or not approved: {key}")
        resolved[key] = entry["sha256"]
    total = 0
    for key, digest in resolved.items():
        path = cache / digest
        entry = config["dependencies"][key]
        if path.exists():
            data = cached(path)
            # Cleanup keeps recently used entries, which protects this one until the run records it.
            os.utime(path)
        else:
            if "path" in entry:
                source = Path(entry["path"])
                if (not source.is_absolute() or source.resolve().is_relative_to(owner.repo)
                        or not source.is_file() or source.is_symlink()):
                    raise ValueError("Dependency source must be a regular file outside the repository")
                with source.open("rb") as stream:
                    data = stream.read(MAX_FILE+1)
            elif "url" in entry and config.get("allow_downloads"):
                data = fetch(entry["url"])
            else:
                raise ValueError(f"Offline dependency cache miss: {key}")
            verified(data, digest)
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
                try:
                    tmp.write(data)
                    tmp.flush()
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
        total += len(data)
        if total > MAX_TOTAL:
            raise ValueError("Combined dependency inputs exceed 32 MiB")
    return resolved


def stage(task, dependencies):
    if not dependencies:
        return
    directory = task / "vm" / "dependencies"
    directory.mkdir(mode=0o700)
    for name, digest in dependencies.items():
        if not KEY.fullmatch(name) or not SHA.fullmatch(digest):
            raise ValueError("Invalid dependency reference")
        data = cached(task.parent.parent / "ci-cache" / digest)
        with (directory / name).open("xb") as target:
            target.write(data)
