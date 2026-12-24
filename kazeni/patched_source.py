"""Build the source archive of a patched Windows job from the owner's Git objects.

A Windows guest may have no Git, so the host applies the approved patch to a private index.
The result is the archive that an ordinary job would get if the patch were committed. The
owner's checkout, index, hooks and filters are never used, and nothing is written to the
repository. New objects stay in a private directory that is removed once the archive exists.
"""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

from . import repair_verify
from .controller import git_env
from .studio_git_store import _read_file
from .studio_store import MAX_DIFF_BYTES
from .windows import artifact_path

_REGULAR = {b"100644", b"100755"}
_MISFIT = "The repair patch does not apply to the original CI snapshot."
_IDENTITY = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
             for field, value in (("NAME", "Kazeni"), ("EMAIL", "kazeni@localhost"))}


def _git(directory, *args, data=None, allowed=(0,), env=None):
    from .worker import git_limits
    result = subprocess.run(["git", "-C", directory, "-c", "core.hooksPath=/dev/null", *args],
                            input=data, stdin=subprocess.DEVNULL if data is None else None,
                            capture_output=True, timeout=30, env=git_env() | (env or {}), preexec_fn=git_limits)
    if result.returncode not in allowed:
        raise ValueError("Git could not prepare the patched source.")
    return result.stdout


def _private(repo, directory):
    """Create an empty repository that reads the owner's objects but none of the owner's commands."""
    objects, attributes = (os.fsdecode(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", name)
                                       .removesuffix(b"\n")) for name in ("objects", "info/attributes"))
    if "\n" in objects:
        raise ValueError("The repository path cannot contain a line break.")
    for name in ("objects/info", "refs", "info"):
        (directory / name).mkdir(parents=True)
    (directory / "HEAD").write_text("ref: refs/heads/kazeni\n")
    (directory / "objects/info/alternates").write_bytes(os.fsencode(objects) + b"\n")
    sha256 = _git(repo, "rev-parse", "--show-object-format").strip() == b"sha256"
    (directory / "config").write_text("[core]\n\tbare = true\n\trepositoryformatversion = "
                                      + ("1\n[extensions]\n\tobjectformat = sha256\n" if sha256 else "0\n"))
    # An ordinary job's archive follows these two line-ending settings and the local attributes.
    settings = _git(repo, "config", "--null", "--get-regexp", r"^core\.(autocrlf|eol)$", allowed=(0, 1))
    for setting in filter(None, settings.split(b"\0")):
        name, _, value = setting.partition(b"\n")
        _git(directory, "config", "--local", name, value or b"true")
    if (content := _read_file(Path(attributes), MAX_DIFF_BYTES)) is not None:
        (directory / "info/attributes").write_bytes(content)


def _listing(directory):
    entries = {}
    for entry in filter(None, _git(directory, "ls-files", "--stage", "-z").split(b"\0")):
        fields, path = entry.split(b"\t", 1)
        entries[os.fsdecode(path)] = fields.split()[:2]
    return entries


def _prefixes(path):
    parts = path.split("/")
    return ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]


def _fold(path):
    return path.upper().casefold()


def _check_paths(changed, before, after):
    """Refuse names that Windows would store elsewhere, for example through a link that differs in case."""
    spellings = {}
    for path in after:
        for prefix in _prefixes(path):
            spellings.setdefault(_fold(prefix), set()).add(prefix)
    for path in sorted(changed & after.keys()):
        try:
            artifact_path(path)
        except ValueError:
            raise ValueError(f"The patch uses a path that Windows cannot store: {path[:120]!r}") from None
        # NAME~1 can be the short name of another file or directory.
        if path not in before and re.search(r"~[0-9]", path):
            raise ValueError(f"The patch adds a path that Windows can confuse with a short name: {path[:120]!r}")
        if any(len(spellings[_fold(prefix)]) > 1 for prefix in _prefixes(path)):
            raise ValueError(f"The patch uses a path that differs only by case from another: {path[:120]!r}")


def _commit(directory, base, patch):
    """Apply the patch exactly to the base commit and return a private commit of the result."""
    _git(directory, "read-tree", base)
    before = _listing(directory)
    try:
        stats = _git(directory, "apply", "--numstat", "-z", "--no-unsafe-paths", "-", data=patch)
        _git(directory, "apply", "--cached", "--whitespace=nowarn", "--no-unsafe-paths", "-", data=patch)
    except ValueError:
        raise ValueError(_MISFIT) from None
    after = _listing(directory)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    expected = {os.fsdecode(row.split(b"\t", 2)[2]) for row in stats.removesuffix(b"\0").split(b"\0")}
    if changed != expected or any(entries[path][0] not in _REGULAR for path in changed
                                  for entries in (before, after) if path in entries):
        raise ValueError(_MISFIT)
    # Attributes can leave files out of the archive, so the check would not see what a reviewer sees.
    if any(path.rpartition("/")[2] == ".gitattributes" for path in changed):
        raise ValueError("A Windows check cannot use a patch that changes .gitattributes.")
    _check_paths(changed, before, after)
    # The base commit's date keeps file times equal to those of an ordinary job.
    date = _git(directory, "show", "-s", "--no-show-signature", "--format=%ct", base).decode().strip() + " +0000"
    tree = _git(directory, "write-tree").decode().strip()
    return _git(directory, "commit-tree", tree, "-p", base, data=b"Kazeni patch check\n",
                env=_IDENTITY | {"GIT_AUTHOR_DATE": "@" + date, "GIT_COMMITTER_DATE": "@" + date}).decode().strip()


def snapshot(repo, commit, work, deadline, sha256):
    """Write work/source.tar for the base commit plus the approved patch in the task directory."""
    from .worker import check, snapshot as archive
    patch = repair_verify.read_patch(work.parent / "restore.patch")
    if hashlib.sha256(patch).hexdigest() != sha256:
        raise ValueError("The repair patch changed before verification.")
    repair_verify.validate_patch(patch)
    with tempfile.TemporaryDirectory(dir=work, prefix="patched-") as name:
        directory = Path(name)
        _private(repo, directory)
        check(work.parent, deadline)
        archive(directory, _commit(directory, commit, patch), work, deadline)
