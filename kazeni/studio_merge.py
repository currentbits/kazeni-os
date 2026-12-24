"""Three-way merge of an exported agent patch onto a clean primary checkout that has moved on.

The merge base is the commit recorded for the session, "current" is the checkout's HEAD and
"incoming" is the result of the agent's patch on the session commit. Studio verifies the export
in a private scratch repository, as for a plain apply, then reads HEAD through a second scratch
repository that shares only the project's objects. The owner resolves each conflict and reviews
the exact final diff. Applying writes working files only: HEAD, refs, the index and commits stay
unchanged, and no hooks, filters or repository-configured commands run.

Public entry points:
    prepare_merge(mission, task_id)           Build a MergePlan for review, or raise MergeError.
    choose(conflict, choice, text=None)       Make a Resolution: current, incoming, both or edited.
    final_changes(plan, resolutions)          The exact file contents the merge writes.
    final_diff(plan, resolutions)             A unified diff of HEAD against those contents.
    apply_merge(mission, plan, resolutions)   Revalidate everything and write working files.
"""
from dataclasses import dataclass, replace
import difflib
import fcntl
import os
from pathlib import Path
import tempfile

from .studio_patch import (
    _MAX_BLOBS, _ORDINARY_MODES, Change, Export, PatchError, _check_head, _check_index,
    _check_paths, _directory, _git, _git_path, _install, _read_export, _regular_bytes, _text,
    export_changes,
)
from .studio_store import MAX_FILE_BYTES

MAX_MERGE_LINES = 8000   # Lines per side in the region that differs, after shared lines are trimmed.
MAX_CONFLICTS = 400      # Conflicts across all files in one merge.
CHOICES = ("current", "incoming", "both", "edited")


class MergeError(PatchError):
    """The export cannot be merged onto the checkout safely."""


@dataclass(frozen=True)
class Conflict:
    """One region that HEAD and the agent changed differently.

    current or incoming is None only in a whole-file conflict where that side deleted the file.
    line is the first affected line in the HEAD file, counted from 1.
    """
    path: str
    number: int
    base: str | None
    current: str | None
    incoming: str | None
    line: int
    at_end: bool
    whole_file: bool = False

    @property
    def key(self):
        return self.path, self.number


@dataclass(frozen=True)
class Resolution:
    choice: str   # one of CHOICES
    text: str | None  # None deletes the file (whole-file conflicts only)


@dataclass(frozen=True)
class FileMerge:
    """How one patch path combines with HEAD.

    status is "incoming" (HEAD did not touch the file, the agent's result is used),
    "merged" (both changed it in separate places), "conflict" or "present" (HEAD already
    has the agent's result, so nothing changes).
    """
    path: str
    status: str
    base: bytes | None
    current: bytes | None
    incoming: bytes | None
    mode: int
    parts: tuple  # str for settled text, Conflict for a region the owner resolves

    @property
    def conflicts(self):
        return tuple(part for part in self.parts if isinstance(part, Conflict))

    def result(self, resolutions=None):
        """The file's final bytes, or None if it is deleted. Raises if a conflict is unresolved."""
        if self.status == "present":
            return self.current
        if self.status == "incoming":
            return self.incoming
        resolutions = resolutions or {}
        pieces = []
        for part in self.parts:
            if isinstance(part, str):
                pieces.append(part)
                continue
            resolution = resolutions.get(part.key)
            if resolution is None:
                raise MergeError(f"Resolve every conflict in {ascii(self.path)} first.")
            if part.whole_file:
                return None if resolution.text is None else resolution.text.encode("utf-8")
            if resolution.text is None:
                raise MergeError("Only a whole-file conflict can delete a file.")
            text = resolution.text
            if text and not text.endswith("\n") and not part.at_end:
                text += "\n"  # Keep the following line on its own line.
            pieces.append(text)
        return "".join(pieces).encode("utf-8")


@dataclass(frozen=True)
class MergePlan:
    export: Export
    head: str
    branch: str | None      # e.g. "main", None for a detached HEAD
    contains_base: bool     # HEAD descends from the session commit
    files: tuple[FileMerge, ...]
    changes: tuple[Change, ...]   # The export verified against the session commit.

    @property
    def conflicts(self):
        return tuple(conflict for item in self.files for conflict in item.conflicts)

    @property
    def unchanged(self):
        """True when the merge cannot change anything, whatever the owner chooses."""
        return all(item.status == "present" for item in self.files)


# Text merging -----------------------------------------------------------------------------

def lines(text):
    """Split on LF only, keeping line ends, so CR and other separators stay inside lines."""
    parts = text.split("\n")
    out = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def _matches(old, new):
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    found = {}
    for i, j, size in matcher.get_matching_blocks():
        for offset in range(size):
            found[i + offset] = j + offset
    return found


def merge_text(base, current, incoming):
    """Merge three texts. Returns parts: str for settled text, (base, current, incoming, line) for conflicts.

    line is the zero-based HEAD line where the conflict starts.
    """
    O, A, B = lines(base), lines(current), lines(incoming)
    head = 0
    while head < min(len(O), len(A), len(B)) and O[head] == A[head] == B[head]:
        head += 1
    tail = 0
    while (tail < min(len(O), len(A), len(B)) - head and
           O[-1 - tail] == A[-1 - tail] == B[-1 - tail]):
        tail += 1
    o, a, b = O[head:len(O) - tail], A[head:len(A) - tail], B[head:len(B) - tail]
    if max(len(o), len(a), len(b)) > MAX_MERGE_LINES:
        raise MergeError(f"The changed region is longer than {MAX_MERGE_LINES} lines. "
                         "Merge this file in your own editor or use a separate worktree.")
    in_a, in_b = _matches(o, a), _matches(o, b)
    parts, settled = [], list(O[:head])

    def conflict(oc, ac, bc, line):
        pre = 0
        while pre < min(len(ac), len(bc)) and ac[pre] == bc[pre]:
            pre += 1
        post = 0
        while post < min(len(ac), len(bc)) - pre and ac[-1 - post] == bc[-1 - post]:
            post += 1
        settled.extend(ac[:pre])
        parts.append("".join(settled))
        settled.clear()
        parts.append(("".join(oc), "".join(ac[pre:len(ac) - post]), "".join(bc[pre:len(bc) - post]),
                      head + line + pre))
        settled.extend(ac[len(ac) - post:])

    i = j = k = 0
    while True:
        n = i
        while n < len(o) and not (n in in_a and n in in_b):
            n += 1
        a_end, b_end = (in_a[n], in_b[n]) if n < len(o) else (len(a), len(b))
        oc, ac, bc = o[i:n], a[j:a_end], b[k:b_end]
        if ac == oc:
            settled.extend(bc)
        elif bc == oc or ac == bc:
            settled.extend(ac)
        else:
            conflict(oc, ac, bc, j)
        if n == len(o):
            break
        settled.append(o[n])
        i, j, k = n + 1, in_a[n] + 1, in_b[n] + 1
    settled.extend(O[len(O) - tail:])
    parts.append("".join(settled))
    return [part for part in parts if part != ""]


def _merge_file(change, current, mode):
    base, incoming = change.before, change.after
    path = change.path
    if current == incoming:
        return FileMerge(path, "present", base, current, incoming, mode, ())
    if current == base:
        return FileMerge(path, "incoming", base, current, incoming, mode, ())
    if current is None or incoming is None:
        conflict = Conflict(path, 1, None if base is None else base.decode("utf-8"),
                            None if current is None else current.decode("utf-8"),
                            None if incoming is None else incoming.decode("utf-8"),
                            1, True, True)
        return FileMerge(path, "conflict", base, current, incoming, mode, (conflict,))
    raw = merge_text((base or b"").decode("utf-8"), current.decode("utf-8"), incoming.decode("utf-8"))
    parts, number = [], 0
    for index, part in enumerate(raw):
        if isinstance(part, str):
            parts.append(part)
            continue
        number += 1
        parts.append(Conflict(path, number, part[0], part[1], part[2], part[3] + 1, index == len(raw) - 1))
    return FileMerge(path, "conflict" if number else "merged", base, current, incoming, mode, tuple(parts))


# Owner choices ----------------------------------------------------------------------------

def choose(conflict, choice, text=None):
    """Make a resolution. "edited" takes the owner's text; the others copy the exact side."""
    if choice == "current":
        return Resolution(choice, conflict.current)
    if choice == "incoming":
        return Resolution(choice, conflict.incoming)
    if choice == "both":
        if conflict.current is None or conflict.incoming is None:
            raise MergeError("Both sides cannot be kept when one side deletes the file.")
        joint = conflict.current
        if joint and not joint.endswith("\n") and conflict.incoming:
            joint += "\n"
        return Resolution(choice, joint + conflict.incoming)
    if choice == "edited":
        if not isinstance(text, str):
            raise MergeError("An edited resolution needs text.")
        return Resolution(choice, text)
    raise MergeError(f"Unknown resolution {ascii(choice)}.")


def final_changes(plan, resolutions=None):
    """The changes the merge writes, in patch order, without files it leaves as they are."""
    changes = []
    for item in plan.files:
        after = item.result(resolutions)
        if after == item.current:
            continue
        if after is not None:
            if len(after) > MAX_FILE_BYTES:
                raise MergeError(f"The merged file exceeds the Studio size limit {ascii(item.path)}.")
            _text(after)
        changes.append(Change(item.path, item.current, after, item.mode))
    return changes


def _diff_lines(path, before, after, mode):
    old = lines(before.decode("utf-8")) if before is not None else []
    new = lines(after.decode("utf-8")) if after is not None else []
    out = [f"diff --git a/{path} b/{path}\n"]
    if before is None:
        out.append(f"new file mode {0o100000 | mode:o}\n")
    elif after is None:
        out.append(f"deleted file mode {0o100000 | mode:o}\n")
    body = list(difflib.unified_diff(old, new, "a/" + path if before is not None else "/dev/null",
                                     "b/" + path if after is not None else "/dev/null", n=3))
    for line in body:
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return out


def final_diff(plan, resolutions=None):
    """A unified diff from HEAD to the exact merged contents. Files the merge leaves alone are omitted."""
    return "".join(line for change in final_changes(plan, resolutions)
                   for line in _diff_lines(change.path, change.before, change.after, change.mode))


def file_diff(item, resolutions=None):
    """The diff from HEAD for one file, or an empty string if it stays the same."""
    after = item.result(resolutions)
    return "" if after == item.current else "".join(_diff_lines(item.path, item.current, after, item.mode))


# Checkout checks --------------------------------------------------------------------------

def _scratch(repo, commit, work):
    """A private bare repository that shares only the project's objects, with HEAD's tree as its index."""
    objects = os.fsencode(_git_path(repo, "objects"))
    if b"\n" in objects:
        raise MergeError("Studio cannot safely open the Git object directory.")
    _git(work, "-c", "init.defaultBranch=main", "init", "--bare", "--template=",
         "--object-format=" + ("sha256" if len(commit) == 64 else "sha1"))
    (work / "objects/info/alternates").write_bytes(objects + b"\n")
    exclude = _git_path(repo, "info/exclude")
    if os.path.lexists(exclude):
        (work / "info").mkdir(exist_ok=True)
        (work / "info/exclude").write_bytes(_regular_bytes(exclude)[0])
    env = {"GIT_DIR": str(work), "GIT_WORK_TREE": str(work)}
    _git(work, "update-ref", "--no-deref", "HEAD", commit, extra_env=env)
    _git(work, "read-tree", commit, extra_env=env)
    return env


def _head(repo):
    head = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").strip().decode()
    ref = _git(repo, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)).strip().decode("utf-8", "replace")
    return head, (ref.removeprefix("refs/heads/") or None)


def _check_checkout(export, head, branch):
    """HEAD, its branch and the index are as reviewed and no Git operation is in progress."""
    try:
        _check_head(replace(export, commit=head))
    except PatchError as exc:
        if "HEAD does not match" in str(exc):
            raise MergeError("Checkout HEAD changed since the review. Review the merge again.") from exc
        raise
    if _head(export.repo) != (head, branch):
        raise MergeError("The checked out branch changed since the review. Review the merge again.")
    return _check_index(replace(export, commit=head))


def _gather(export, head, branch):
    """Verify the export and the clean checkout, then read HEAD's version of each patch path."""
    changes = tuple(export_changes(export, host=False))
    repo = export.repo
    tree = _check_checkout(export, head, branch)
    folders = {b"/".join(key.split(b"/")[:n]) for key in tree for n in range(1, key.count(b"/") + 1)}
    with tempfile.TemporaryDirectory(prefix="kazeni-studio-merge-") as directory:
        work = Path(directory)
        scratch = _scratch(repo, head, work)
        # A private index and configuration: filters, fsmonitor and local status settings stay unused.
        if _git(repo, "-c", "core.fileMode=true", "status", "--porcelain=v1", "--no-renames",
                "--untracked-files=all", "--ignore-submodules=all",
                extra_env=scratch | {"GIT_WORK_TREE": str(repo)}):
            raise MergeError("The checkout has local edits or untracked files. Commit, stash or move them first.")
        base = _git(work, "merge-base", export.commit, head, allowed=(0, 1), extra_env=scratch)
        contains = base.strip().decode() == export.commit
        current, total = [], 0
        for change in changes:
            key = change.path.encode("utf-8")
            parts = key.split(b"/")
            if key in folders or any(b"/".join(parts[:n]) in tree for n in range(1, len(parts))):
                raise MergeError(f"HEAD has a folder where the patch has a file, or a file where it needs "
                                 f"a folder {ascii(change.path)}.")
            if key not in tree:
                current.append((change.path, None, change.mode))
                continue
            mode, oid = tree[key]
            if mode not in _ORDINARY_MODES:
                raise MergeError(f"HEAD has a link or special entry at {ascii(change.path)}.")
            size = int(_git(work, "cat-file", "-s", oid, extra_env=scratch))
            total += size
            if size > MAX_FILE_BYTES:
                raise MergeError(f"The HEAD file exceeds the Studio size limit {ascii(change.path)}.")
            if total > _MAX_BLOBS:
                raise MergeError("The HEAD files exceed the combined Studio size limit.")
            data = _git(work, "cat-file", "blob", oid, extra_env=scratch)
            _text(data)
            current.append((change.path, data, int(mode, 8) & 0o777))
    return changes, tuple(current), contains


def prepare_merge(mission, task_id):
    """Read the export and the clean checkout and merge them for owner review."""
    export = _read_export(mission, task_id)
    head, branch = _head(export.repo)
    changes, current, contains = _gather(export, head, branch)
    files = tuple(_merge_file(change, data, mode)
                  for change, (_, data, mode) in zip(changes, current, strict=True))
    if sum(len(item.conflicts) for item in files) > MAX_CONFLICTS:
        raise MergeError(f"The merge has more than {MAX_CONFLICTS} conflicts. "
                         "Use a separate worktree and your own merge tools.")
    with _directory(export.repo) as root:
        _check_paths(root, [Change(c.path, data, None, mode) for c, (_, data, mode) in zip(changes, current)])
    return MergePlan(export, head, branch, contains, files, changes)


def apply_merge(mission, plan, resolutions=None):
    """Revalidate the export, HEAD, index and clean working tree, then write only the reviewed files."""
    changes = final_changes(plan, resolutions)
    if not changes:
        raise MergeError("The merge leaves the checkout unchanged. There is nothing to apply.")
    export = plan.export
    with _directory(export.repo) as root:
        try:
            fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MergeError("Studio is already applying a patch to this checkout.") from exc

        def recheck():
            if not os.path.samestat(os.fstat(root), export.repo.stat(follow_symlinks=False)):
                raise MergeError("The checkout directory changed. Open the project again.")
            if _read_export(mission, export.task_id) != export:
                raise MergeError("The session commit or exported patch changed. Review the merge again.")
            _check_checkout(export, plan.head, plan.branch)

        recheck()
        fresh = _gather(export, plan.head, plan.branch)
        if fresh[:2] != (plan.changes, tuple((i.path, i.current, i.mode) for i in plan.files)):
            raise MergeError("The export or HEAD files changed since the review. Review the merge again.")
        recheck()
        _install(root, changes, recheck)


__all__ = ["CHOICES", "Conflict", "FileMerge", "MergeError", "MergePlan", "Resolution", "apply_merge",
           "choose", "file_diff", "final_changes", "final_diff", "lines", "merge_text", "prepare_merge"]
