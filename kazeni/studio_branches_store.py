"""Local branch inspection and reviewed checkout for Studio."""
from dataclasses import dataclass
import os

from .review import safe_text
from .studio_git_store import DIFF, GitError, GitStore, INDEX_LIMIT, OID, STALE, Revision, Snapshot, _read_file

LOCAL = b"refs/heads/"
DIRTY = "Commit or set aside local edits and untracked files before switching branches."


@dataclass(frozen=True)
class LocalBranch:
    ref: bytes
    oid: bytes
    worktree: bytes = b""

    @property
    def name(self):
        return self.ref.removeprefix(LOCAL)


@dataclass(frozen=True)
class BranchState:
    snapshot: Snapshot
    branches: tuple[LocalBranch, ...]


@dataclass(frozen=True)
class BranchHistory:
    commits: tuple[Revision, ...]
    selected_only: tuple[Revision, ...]
    current_only: tuple[Revision, ...]
    current_count: int
    selected_count: int


class BranchStore(GitStore):
    def _worktrees(self):
        raw = self._run(self.directory, "worktree", "list", "--porcelain", "-z")
        # The primary checkout appears first. Only the remaining entries
        # reserve a branch in another worktree.
        worktrees = {}
        for record in raw.split(b"\0\0")[1:]:
            path, *fields = record.split(b"\0")
            for entry in fields:
                if entry.startswith(b"branch "):
                    worktrees[entry.removeprefix(b"branch ")] = path.removeprefix(b"worktree ")
        return worktrees

    def branch_state(self):
        snapshot = self.snapshot()
        worktrees = self._worktrees()
        raw = self._run(self.directory, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
                        "refs/heads/")
        branches = [
            LocalBranch(ref, oid, worktrees.get(ref, b""))
            for line in raw.split(b"\n") if line
            for ref, oid, kind, symbolic in [line.split(b"\0")]
            if kind == b"commit" and not symbolic and OID.fullmatch(oid)
        ]
        head = snapshot.head
        if not any(branch.ref == head.ref for branch in branches):
            branches.insert(0, LocalBranch(head.ref, head.oid))
        if self._head() != head:
            raise GitError(STALE)
        return BranchState(snapshot, tuple(branches))

    def _branch_history(self, directory, current, selected):
        if not selected:
            return BranchHistory((), (), (), 0, 0)
        commits = self._revisions(directory, selected)
        if not current:
            return BranchHistory(commits, (), (), 0, 0)
        raw = self._run(directory, "rev-list", "--left-right", "--count", current + b"..." + selected, "--")
        current_count, selected_count = map(int, raw.split())
        selected_only = self._revisions(directory, current + b".." + selected) if selected_count else ()
        current_only = self._revisions(directory, selected + b".." + current) if current_count else ()
        return BranchHistory(commits, selected_only, current_only, current_count, selected_count)

    def branch_history(self, state, selected):
        head = state.snapshot.head
        with self._sandbox(head, None, {}) as (directory, _):
            return self._branch_history(directory, head.oid, selected.oid)

    def branch_patch(self, state, selected):
        head = state.snapshot.head
        if not selected.oid or not head.oid or selected.oid == head.oid:
            return b""
        with self._sandbox(head, None, {}) as (directory, _):
            return self._run(directory, "diff", *DIFF, head.oid, selected.oid, "--")

    def _check_state(self, state, index):
        self._check(state.snapshot, index)
        if state.snapshot.blocked:
            raise GitError(state.snapshot.blocked)

    def _check_branch(self, branch):
        if not branch.ref or not branch.oid:
            raise GitError("Choose a local branch with a commit.")
        if (self._run(self.directory, "rev-parse", "--verify", "--quiet", branch.ref, allowed=(0, 1)).strip()
                != branch.oid
                or self._run(self.directory, "symbolic-ref", "--quiet", branch.ref, allowed=(0, 1))):
            raise GitError(STALE)

    def require_branch(self, name, commit):
        self._settings()
        ref, oid = LOCAL + os.fsencode(name), os.fsencode(commit)
        if not OID.fullmatch(oid) or b"\0" in ref:
            raise GitError("Choose a local branch with a commit.")
        self._run(self.directory, "check-ref-format", ref)
        self._check_branch(LocalBranch(ref, oid))

    def create_branch(self, state, source, revision, name):
        self._settings()
        ref = LOCAL + os.fsencode(name)
        if not name or name == "HEAD" or name.startswith("-") or "\0" in name:
            raise GitError("Enter a valid local branch name.")
        try:
            self._run(self.directory, "check-ref-format", ref)
        except GitError as exc:
            raise GitError("Enter a valid local branch name.") from exc
        if source not in state.branches or not source.oid or not OID.fullmatch(revision):
            raise GitError("Choose a commit to start the new branch.")
        with self._index_lock():
            index = self._index()
            self._check_state(state, index)
            if source.ref:
                self._check_branch(source)
            head = state.snapshot.head
            with self._sandbox(head, None, {}) as (directory, _):
                self._run(directory, "merge-base", "--is-ancestor", revision, source.oid)
            existing = self._run(self.directory, "rev-parse", "--verify", "--quiet", ref, allowed=(0, 1))
            if existing or any(branch.ref == ref for branch in state.branches):
                raise GitError("A local branch already has this name.")
            old = head.oid or b"0" * len(revision)
            updates = b"verify HEAD " + old + b"\ncreate " + ref + b" " + revision + b"\n"
            with self._ref_transaction("branch created (Kazeni Studio)", updates):
                self._check_state(state, self._index())
                if source.ref:
                    self._check_branch(source)
        return LocalBranch(ref, revision)

    def switch_branch(self, state, branch):
        settings = self._settings()
        head = state.snapshot.head
        if branch not in state.branches or branch.ref == head.ref or not branch.ref.startswith(LOCAL):
            raise GitError("Choose another local branch.")
        with self._index_lock() as (lock, stream):
            index = self._index()
            self._check_state(state, index)
            self._check_branch(branch)
            if branch.ref in self._worktrees():
                raise GitError("This branch is checked out in a linked worktree.")
            old = b"ref " + head.ref if head.ref else b"oid " + head.oid
            # Prepare HEAD before verifying the target so Git locks the
            # symbolic ref and pins the destination branch independently.
            updates = (b"option no-deref\nsymref-update HEAD " + branch.ref + b" " + old
                       + b"\noption no-deref\nverify " + branch.ref + b" " + branch.oid + b"\n")
            with self._ref_transaction("switch branch (Kazeni Studio)", updates):
                self._check_state(state, self._index())
                with self._sandbox(head, index, settings) as (directory, _):
                    base = head.oid or self._run(directory, "mktree", data=b"").strip()
                    self._prepare_switch(directory, base, branch.oid)
                    candidate = directory / "index"
                    clean = _read_file(candidate, INDEX_LIMIT)
                    self._run(directory, "read-tree", "-m", base, branch.oid)
                    updated = _read_file(candidate, INDEX_LIMIT)
                    if clean is None or updated is None:
                        raise GitError("Git did not write the switched index.")
                    stream.write(updated)
                    stream.flush()
                    if index is not None:
                        os.fchmod(stream.fileno(), (self.directory / "index").stat().st_mode & 0o777)
                    os.fsync(stream.fileno())
                    candidate.write_bytes(clean)
                    self._check_state(state, self._index())
                    if branch.ref in self._worktrees():
                        raise GitError("This branch is checked out in a linked worktree.")
                    self._run(directory, "read-tree", "-m", "-u", base, branch.oid)
            os.replace(lock, self.directory / "index")

    def _prepare_switch(self, directory, current, target):
        listing = self._run(directory, "ls-files", "-v", "--stage", "-z")
        tracked = set()
        for entry in listing.split(b"\0"):
            if not entry:
                continue
            fields, path = entry.split(b"\t", 1)
            flag, mode, _, stage = fields.split()
            if flag != b"H" or stage != b"0":
                raise GitError("The Git index contains conflicts or paths excluded from verification.")
            if mode == b"160000":
                raise GitError("Studio branch switching requires a checkout without submodules.")
            tracked.add(path)
        if self._run(directory, "diff-index", "--cached", "--name-only", "-z", current, "--"):
            raise GitError(DIRTY)
        paths = []
        for entry in self._run(directory, "ls-tree", "-rz", target).split(b"\0"):
            if entry:
                fields, path = entry.split(b"\t", 1)
                if fields.startswith(b"160000 "):
                    raise GitError("Studio branch switching requires a checkout without submodules.")
                paths.append(path)
        # Verify the on-disk contents with an index that has no cached file stats.
        (directory / "index").unlink(missing_ok=True)
        self._run(directory, "read-tree", current)
        if self._run(directory, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"):
            raise GitError(DIRTY)
        self._run(directory, "update-index", "--refresh")
        added = set(paths) - tracked
        if added:
            ignored = self._run(directory, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")
            parents_of_additions = {parent for path in added for parent in _parents(path)}
            for path in ignored.rstrip(b"\0").split(b"\0"):
                if path in added or path in parents_of_additions or any(parent in added for parent in _parents(path)):
                    raise GitError(f"Switching would overwrite ignored path {safe_text(os.fsdecode(path))}.")
        if paths:
            attributes = self._run(directory, "check-attr", "--source", target, "-z", "--stdin", "filter",
                                   data=b"\0".join(paths) + b"\0").split(b"\0")
            if any(value not in {b"unspecified", b"unset"} for value in attributes[2::3]):
                raise GitError("The selected branch uses Git filters. Switch in your trusted Git client.")
        self._run(directory, "read-tree", "-n", "-m", "-u", current, target)


def _parents(path):
    while b"/" in path:
        path, _, _ = path.rpartition(b"/")
        yield path
