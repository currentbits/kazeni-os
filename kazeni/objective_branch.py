"""Create and verify a local commit for a reviewed objective result."""

import hashlib
import re

from . import remote_files, repair_verify
from .studio_git_store import GitError, GitStore, Head, MESSAGE_LIMIT, OID


_IDENTITY = {
    "GIT_AUTHOR_NAME": "Kazeni",
    "GIT_AUTHOR_EMAIL": "kazeni@localhost",
    "GIT_COMMITTER_NAME": "Kazeni",
    "GIT_COMMITTER_EMAIL": "kazeni@localhost",
}
_COLLISION = "The objective branch no longer matches the reviewed result."


def _oid(value):
    if not isinstance(value, str) or not OID.fullmatch(value.encode("utf-8")):
        raise ValueError("An exact Git commit is required.")
    return value.encode("ascii")


def _tip(store, ref):
    if store._run(store.directory, "symbolic-ref", "--quiet", "--no-recurse", ref,
                  allowed=(0, 1)).strip():
        raise GitError(_COLLISION)
    return store._run(store.directory, "rev-parse", "--verify", "--quiet", ref,
                      allowed=(0, 1)).strip()


def _match(store, directory, tip, tree, base, message):
    if not OID.fullmatch(tip):
        raise GitError(_COLLISION)
    raw = store._run(directory, "cat-file", "commit", tip)
    headers, _, body = raw.partition(b"\n\n")
    lines = headers.splitlines()
    parents = [line for line in lines if line.startswith(b"parent ")]
    if not lines or lines[0] != b"tree " + tree or parents != [b"parent " + base] or body != message:
        raise GitError(_COLLISION)


def _branch(mission, session, commit, patch, sha256, title, *, expected=None):
    if not isinstance(session, str) or not re.fullmatch(r"[a-f0-9]{24}", session):
        raise ValueError("An exact objective session is required.")
    base = _oid(commit)
    if (not isinstance(patch, bytes) or not patch or len(patch) > repair_verify.PATCH_LIMIT
            or hashlib.sha256(patch).hexdigest() != sha256):
        raise ValueError("The objective patch does not match the reviewed digest.")
    repair_verify.validate_patch(patch)
    if not isinstance(title, str):
        raise ValueError("An objective title is required.")
    message = title.strip().encode("utf-8") + b"\n"
    if not message.strip() or len(message) > MESSAGE_LIMIT or b"\0" in message:
        raise ValueError("An objective title of up to 16 KiB is required.")

    store = GitStore(mission.repo)
    store._settings()
    branch = f"kazeni/objective-{session}"
    ref = f"refs/heads/{branch}"
    tip = _tip(store, ref)
    if not tip and store._head().ref == ref.encode("ascii"):
        raise GitError("The objective branch is already checked out.")
    if expected is not None and tip != expected:
        raise GitError(_COLLISION)

    with store._sandbox(Head(b"", base), None, {}) as (directory, _):
        # Use an empty working tree and no repository-local attributes.
        worktree = directory / "worktree"
        worktree.mkdir()
        (directory / "info" / "attributes").unlink(missing_ok=True)
        sandbox = GitStore(worktree)
        if sandbox._run(directory, "rev-parse", "--verify", base + b"^{commit}").strip() != base:
            raise GitError("The objective base must be an exact commit.")
        stats = sandbox._run(directory, "apply", "--numstat", "-z", "--no-unsafe-paths", "-", data=patch)
        paths = {row.split(b"\t", 2)[2] for row in stats.removesuffix(b"\0").split(b"\0")}
        for path in paths:
            remote_files._path_parts(path.decode("utf-8"))
        sandbox._run(directory, "read-tree", base)
        before = sandbox._listing(directory)
        sandbox._run(directory, "apply", "--cached", "--whitespace=nowarn", "--no-unsafe-paths", "-",
                     data=patch)
        after = sandbox._listing(directory)
        changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
        if not changed:
            raise GitError("The objective patch must change the base tree.")
        if changed != paths:
            raise GitError("The objective patch does not change exactly its reviewed paths.")
        for path in changed:
            for entries in (before, after):
                if path in entries and entries[path][0] not in {b"100644", b"100755"}:
                    raise GitError("Objective branches support only regular files.")

        tree = sandbox._run(directory, "write-tree").strip()
        if tip:
            _match(sandbox, directory, tip, tree, base, message)
        else:
            # Write the same reviewed index to the repository object store
            # after validating it in isolation. Keep the index private.
            env = {"GIT_OBJECT_DIRECTORY": str(store.directory / "objects")}
            # Replay on a fresh isolated index so the new blobs are written
            # alongside the commit and tree in the repository object store.
            index = directory / "write-index"
            env["GIT_INDEX_FILE"] = str(index)
            sandbox._run(directory, "read-tree", base, extra_env=env)
            sandbox._run(directory, "apply", "--cached", "--whitespace=nowarn", "--no-unsafe-paths", "-",
                         data=patch, extra_env=env)
            if sandbox._run(directory, "write-tree", extra_env=env).strip() != tree:
                raise GitError("Git produced a different objective tree.")
            tip = sandbox._run(directory, "commit-tree", tree, "-p", base, "-F", "-",
                               data=message, extra_env=env | _IDENTITY).strip()
            if not OID.fullmatch(tip):
                raise GitError("Git did not create an objective commit.")
            try:
                store._run(store.directory, "update-ref", "--stdin",
                           data=f"option no-deref\ncreate {ref} {tip.decode('ascii')}\n".encode("ascii"),
                           extra_env=_IDENTITY)
            except GitError:
                tip = _tip(store, ref)
                if not tip:
                    raise
                _match(sandbox, directory, tip, tree, base, message)

    if _tip(store, ref) != tip:
        raise GitError(_COLLISION)
    return dict(branch=branch, head=tip.decode("ascii"), base=commit, sha256=sha256)


def create(mission, session, commit, patch, sha256, title):
    """Create the objective branch, or return its existing matching commit."""
    return _branch(mission, session, commit, patch, sha256, title)


def verify(mission, session, commit, patch, sha256, title, head):
    """Revalidate the requested objective branch tip without writing a ref."""
    return _branch(mission, session, commit, patch, sha256, title, expected=_oid(head))
