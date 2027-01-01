"""Verify a bounded pool result against Git objects without opening the checkout."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .controller import git_env


PATCH_LIMIT = 512 * 1024
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SYMLINK_MODE = re.compile(rb"^ (?:create mode 120000 |mode change [0-7]+ => 120000 )", re.MULTILINE)
_APPLY = ("apply", "--cached", "--no-unsafe-paths", "--whitespace=nowarn")


def _git(repo, *args, data=None, allowed=(0,)):
    command = ["git", "-C", repo, "--no-optional-locks", "-c", "core.hooksPath=/dev/null",
               "-c", "core.attributesFile=/dev/null", *args]
    env = git_env() | {"GIT_ATTR_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": ""}
    try:
        result = subprocess.run(command, input=data, stdin=subprocess.DEVNULL if data is None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=15)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Git could not check the pool patch.") from None
    if result.returncode not in allowed:
        raise ValueError("Git could not check the pool patch against its base commit.")
    return result.stdout


def _paths(stats):
    return {row.split(b"\t", 2)[2] for row in stats.split(b"\0") if row}


def _check(directory, data):
    # Git supplies the paths, including any quoting, and the index keeps symlinks
    # as entries. Inspect both directions so copy and rename sources count too.
    stats, _, summary = _git(directory, *_APPLY, "--check", "--numstat", "-z", "--summary", "-",
                             data=data).rpartition(b"\0")
    if _SYMLINK_MODE.search(summary):
        raise ValueError("Pool patches cannot change symbolic links.")
    index = _git(directory, "ls-files", "--stage", "-z")
    links = {entry.split(b"\t", 1)[1] for entry in index.split(b"\0") if entry.startswith(b"120000 ")}
    if links:
        sources = _git(directory, *_APPLY, "--reverse", "--numstat", "-z", "-", data=data)
        if links & (_paths(stats) | _paths(sources)):
            raise ValueError("Pool patches cannot change symbolic links.")


def verify(repo, commit, data: bytes, *, size: int, sha256: str) -> dict:
    """Return verified UTF-8 patch text, marked stale when HEAD differs from its base."""
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise ValueError("A full pool patch base commit is required.")
    if not isinstance(data, bytes) or type(size) is not int or size != len(data) or size > PATCH_LIMIT:
        raise ValueError("Pool patch size does not match or exceeds 512 KiB.")
    if (not isinstance(sha256, str) or not _SHA256.fullmatch(sha256)
            or hashlib.sha256(data).hexdigest() != sha256):
        raise ValueError("Pool patch digest does not match.")
    try:
        patch = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Pool patch is not valid UTF-8.") from None

    objects = _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects").removesuffix(b"\n")
    if not os.path.isabs(objects) or b"\n" in objects:
        raise ValueError("Git could not safely open the pool patch base.")
    with tempfile.TemporaryDirectory(prefix="kazeni-pool-patch-") as temporary:
        directory = Path(temporary)
        object_format = "sha256" if len(commit) == 64 else "sha1"
        _git(directory, "init", "--bare", "--template=", f"--object-format={object_format}")
        (directory / "objects/info/alternates").write_bytes(objects + b"\n")
        actual = _git(directory, "rev-parse", "--verify", "--end-of-options", commit + "^{commit}").strip()
        if actual != commit.encode("ascii"):
            raise ValueError("The pool patch base is not a commit.")
        _git(directory, "read-tree", commit)
        if data:
            _check(directory, data)

    head = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", allowed=(0, 1)).strip()
    return dict(commit=commit, size=size, sha256=sha256, patch=patch, stale=head != commit.encode("ascii"))
