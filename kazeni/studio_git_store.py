"""Owner-reviewed Git operations for a Studio working tree."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import tempfile

from .controller import git_env
from .studio_store import MAX_DIFF_BYTES, digest

HISTORY_LIMIT = 40
INDEX_LIMIT = 64 * 1024 * 1024
MESSAGE_LIMIT = 16 * 1024
DIFF = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--no-indent-heuristic",
        "--ignore-submodules=none", "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/", "--binary")
# Pass only passive attribute/exclude settings and built-in conversions.
WORKTREE_SETTINGS = {
    b"core.attributesfile", b"core.autocrlf", b"core.checkroundtripencoding", b"core.eol",
    b"core.excludesfile", b"core.filemode", b"core.ignorecase", b"core.safecrlf", b"core.symlinks",
}
INTERRUPTED = (
    "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD", "rebase-merge",
    "rebase-apply", "sequencer", "BISECT_START",
)
UNMERGED = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")
STALE = "Git changed after review. Refresh and review the current changes."


class GitError(ValueError):
    """Studio could not perform the requested Git action."""


@dataclass(frozen=True)
class Head:
    ref: bytes
    oid: bytes

    @property
    def label(self):
        if self.ref.startswith(b"refs/heads/"):
            return os.fsdecode(self.ref[len(b"refs/heads/"):]) + ("" if self.oid else " (unborn)")
        return "Detached HEAD" if self.oid else "Unborn HEAD"


@dataclass(frozen=True)
class Entry:
    code: str
    path: bytes

    @property
    def staged(self):
        return self.code not in UNMERGED | {"??"} and self.code[0] != " "

    @property
    def unstaged(self):
        return self.code not in UNMERGED and self.code[1] != " "


@dataclass(frozen=True)
class Revision:
    oid: bytes
    date: str
    subject: str


@dataclass(frozen=True)
class Snapshot:
    head: Head
    index: str | None
    entries: tuple[Entry, ...]
    branches: tuple[bytes, ...]
    history: tuple[Revision, ...]
    blocked: str


@dataclass(frozen=True)
class FileReview:
    head: Head
    index: str | None
    path: bytes
    staged: bool
    entry: tuple[bytes, bytes] | None
    patch: bytes


@dataclass(frozen=True)
class CommitReview:
    head: Head
    index: str | None
    tree: bytes
    identity: tuple[str, str]
    patch: bytes


def _read_file(path, limit):
    """Read ordinary Git metadata without opening a link or blocking on a FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GitError(f"Cannot safely read Git metadata {path.name}.") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise GitError(f"Unsupported Git metadata {path.name}.")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise GitError(f"Unsupported Git metadata {path.name}.")
        return data


def _fingerprint(index):
    return digest(index) if index is not None else None


class GitStore:
    def __init__(self, repo):
        self.repo = Path(repo)
        self.directory = self.repo / ".git"

    def _command(self, directory, *args):
        return [
            "git", "--no-pager", "--no-optional-locks", "--literal-pathspecs", "-C", self.repo,
            f"--git-dir={directory}", f"--work-tree={self.repo}",
            "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "core.untrackedCache=false", "-c", "core.splitIndex=false",
            "-c", "maintenance.auto=false", "-c", "gc.auto=0",
            "-c", "commit.gpgSign=false", *args,
        ]

    def _run(self, directory, *args, data=None, allowed=(0,), extra_env=None, owner_config=False):
        env = git_env() | {"GIT_ALLOW_PROTOCOL": "", "GIT_ATTR_NOSYSTEM": "1"}
        if owner_config:
            env.pop("GIT_CONFIG_GLOBAL")
        if extra_env:
            env.update(extra_env)
        # Keep large Git output out of memory. A patch exceeding this limit
        # can't be used as approval for a write.
        try:
            with tempfile.TemporaryFile() as output:
                result = subprocess.run(
                    self._command(directory, *args), input=data,
                    stdin=subprocess.DEVNULL if data is None else None,
                    stdout=output, stderr=subprocess.PIPE, timeout=15, env=env,
                )
                if result.returncode not in allowed:
                    error = result.stderr[:1000].decode("utf-8", "replace").strip()
                    raise GitError(error or "Git could not finish this action.")
                output.seek(0)
                contents = output.read(MAX_DIFF_BYTES + 1)
        except subprocess.TimeoutExpired as exc:
            raise GitError("Git took too long to finish.") from exc
        if len(contents) > MAX_DIFF_BYTES:
            raise GitError("Git output exceeds the Studio review limit.")
        return contents

    def _settings(self):
        try:
            info = self.directory.lstat()
            objects = (self.directory / "objects").lstat()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise GitError("Studio Git needs a primary Git working tree.") from exc
        if (not self.repo.is_absolute() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid() or not stat.S_ISDIR(objects.st_mode)
                or objects.st_uid != os.getuid()
                or os.path.lexists(self.directory / "commondir")
                or (self.directory / "info").is_symlink()
                or b"\n" in os.fsencode(self.directory)):
            raise GitError("Studio Git needs an owner-owned primary Git working tree.")
        _read_file(self.directory / "config", INDEX_LIMIT)
        if _read_file(self.directory / "HEAD", 8192) is None:
            raise GitError("Git HEAD is missing.")
        config = self._run(self.directory, "config", "--null", "--list")
        settings = {}
        for record in config.split(b"\0"):
            name, _, value = record.partition(b"\n")
            if name in WORKTREE_SETTINGS:
                settings[name] = value or b"true"
            if name == b"core.bare" and value.lower() in {b"true", b"yes", b"on", b"1"}:
                raise GitError("Studio Git needs a working tree.")
            if name.startswith(b"extensions.") and name != b"extensions.objectformat":
                raise GitError("This Git repository extension is unsupported in Studio.")
            if name in {b"core.sparsecheckout", b"index.sparse", b"core.splitindex"}:
                # The command line disables split index. Older split indexes
                # also fail the shared-index check before we copy the index.
                if value.lower() not in {b"false", b"no", b"off", b"0"}:
                    raise GitError("Sparse and split indexes are unsupported in Studio.")
        if self._run(self.directory, "rev-parse", "--shared-index-path").strip():
            raise GitError("Split indexes are unsupported in Studio.")
        return settings

    def _head(self):
        ref = self._run(self.directory, "symbolic-ref", "--quiet", "--no-recurse", "HEAD",
                        allowed=(0, 1)).removesuffix(b"\n")
        oid = self._run(self.directory, "rev-parse", "--verify", "--quiet", "HEAD",
                        allowed=(0, 1)).strip()
        if (oid and not OID.fullmatch(oid)) or (ref and not ref.startswith(b"refs/heads/")):
            raise GitError("Git HEAD has an unsupported format.")
        if ref and self._run(self.directory, "symbolic-ref", "--quiet", "HEAD",
                             allowed=(0, 1)).removesuffix(b"\n") != ref:
            raise GitError("Git HEAD must point directly to a local branch.")
        return Head(ref, oid)

    def _blocked(self):
        if any(os.path.lexists(self.directory / marker) for marker in INTERRUPTED):
            return "Finish the current Git operation before making changes in Studio."
        return ""

    def _index(self):
        return _read_file(self.directory / "index", INDEX_LIMIT)

    @contextmanager
    def _sandbox(self, head, index, settings, *, write_objects=False):
        """Use Git with a private config, explicit index, and pinned view of HEAD."""
        with tempfile.TemporaryDirectory(prefix="kazeni-studio-git-") as name:
            directory = Path(name)
            (directory / "objects" / "info").mkdir(parents=True)
            (directory / "refs").mkdir()
            (directory / "info").mkdir()
            (directory / "HEAD").write_bytes((head.oid or b"ref: refs/heads/studio") + b"\n")
            (directory / "objects" / "info" / "alternates").write_bytes(
                os.fsencode(self.directory / "objects") + b"\n"
            )
            version = b"1" if self._run(self.directory, "rev-parse", "--show-object-format").strip() == b"sha256" else b"0"
            (directory / "config").write_bytes(
                b"[core]\n\trepositoryformatversion = " + version + b"\n"
                + (b"[extensions]\n\tobjectformat = sha256\n" if version == b"1" else b"")
            )
            for key, value in settings.items():
                self._run(directory, "config", "--local", key, value)
            shallow = _read_file(self.directory / "shallow", MAX_DIFF_BYTES)
            if shallow is not None:
                (directory / "shallow").write_bytes(shallow)
            for filename in ("attributes", "exclude"):
                contents = _read_file(self.directory / "info" / filename, MAX_DIFF_BYTES)
                if contents is not None:
                    (directory / "info" / filename).write_bytes(contents)
            if index is not None:
                (directory / "index").write_bytes(index)
            env = {"GIT_OBJECT_DIRECTORY": str(self.directory / "objects")} if write_objects else {}
            yield directory, env

    def snapshot(self):
        settings = self._settings()
        head, index = self._head(), self._index()
        branches = tuple(self._run(self.directory, "for-each-ref", "--format=%(refname:strip=2)",
                                   "refs/heads/").splitlines())
        with self._sandbox(head, index, settings) as (directory, _):
            status = self._run(directory, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                               "--no-renames", "--ignore-submodules=all")
            history = self._history(directory, head)
        entries = tuple(Entry(record[:2].decode("ascii"), record[3:])
                        for record in status.split(b"\0") if record)
        if self._head() != head or self._index() != index:
            raise GitError(STALE)
        blocked = self._blocked()
        if any(entry.code in UNMERGED for entry in entries):
            blocked = "Resolve conflicts before making changes in Studio."
        return Snapshot(head, _fingerprint(index), entries, branches, history, blocked)

    def _history(self, directory, head):
        if not head.oid:
            return ()
        return self._revisions(directory, head.oid)

    def _revisions(self, directory, revision):
        raw = self._run(directory, "log", f"-{HISTORY_LIMIT}", "--no-show-signature",
                        "--format=%H%x00%as%x00%s", revision, "--")
        return tuple(Revision(oid, date.decode("ascii", "replace"), subject.decode("utf-8", "replace"))
                     for line in raw.split(b"\n") if line
                     for oid, date, subject in [line.split(b"\0", 2)])

    def history_patch(self, revision):
        if not OID.fullmatch(revision):
            raise GitError("Choose a commit from the history list.")
        settings = self._settings()
        with self._sandbox(self._head(), None, settings) as (directory, _):
            return self._run(directory, "show", "--format=", "--no-show-signature",
                             "--diff-merges=first-parent", *DIFF, revision, "--")

    def _check(self, expected, index):
        if self._head() != expected.head or _fingerprint(index) != expected.index:
            raise GitError(STALE)
        if blocked := self._blocked():
            raise GitError(blocked)

    def _listing(self, directory):
        raw = self._run(directory, "ls-files", "--stage", "-z")
        entries = {}
        for record in raw.split(b"\0"):
            if not record:
                continue
            fields, path = record.split(b"\t", 1)
            mode, oid, stage = fields.split()
            if stage != b"0":
                raise GitError("Resolve conflicts before making changes in Studio.")
            entries[path] = (mode, oid)
        return entries

    def _candidate(self, directory, head, path, staged, env):
        if not path or any(part.lower() in {b"", b".", b"..", b".git"} for part in path.split(b"/")):
            raise GitError("Choose a file inside this working tree.")
        before = self._listing(directory)
        if staged:
            if head.oid:
                self._run(directory, "reset", "--quiet", head.oid, "--", path, extra_env=env)
            else:
                self._run(directory, "update-index", "--force-remove", "--", path, extra_env=env)
        else:
            attribute = self._run(directory, "check-attr", "-z", "filter", "--", path).split(b"\0")
            if attribute[2] not in {b"unspecified", b"unset"}:
                raise GitError("This path uses a Git filter. Stage it in your trusted Git client.")
            self._run(directory, "add", "--", path, extra_env=env)
        after = self._listing(directory)
        changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
        if changed != {path} or any(entries.get(path, (None,))[0] == b"160000" for entries in (before, after)):
            raise GitError("Git could not update just this file. Refresh or use your trusted Git client.")
        return after.get(path)

    def file_review(self, snapshot, path, *, staged):
        settings = self._settings()
        index = self._index()
        self._check(snapshot, index)
        with self._sandbox(snapshot.head, index, settings) as (directory, env):
            if staged:
                patch = self._run(directory, "diff", "--cached", *DIFF, "--", path)
            else:
                before = self._run(directory, "write-tree").strip()
            replacement = self._candidate(directory, snapshot.head, path, staged, env)
            if not staged:
                patch = self._run(directory, "diff", "--cached", *DIFF, before, "--", path)
        self._check(snapshot, self._index())
        if not patch:
            raise GitError(STALE)
        return FileReview(snapshot.head, snapshot.index, path, staged, replacement, patch)

    @contextmanager
    def _index_lock(self):
        lock = self.directory / "index.lock"
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError as exc:
            raise GitError("Another Git operation owns the index. Try again when it finishes.") from exc
        own_lock = os.fstat(fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                yield lock, stream
        finally:
            try:
                present = lock.lstat()
                if (present.st_dev, present.st_ino) == (own_lock.st_dev, own_lock.st_ino):
                    lock.unlink()
            except FileNotFoundError:
                pass

    def apply_file_review(self, review):
        settings = self._settings()
        with self._index_lock() as (lock, stream):
            index = self._index()
            self._check(review, index)
            with self._sandbox(review.head, index, settings, write_objects=True) as (directory, env):
                if self._candidate(directory, review.head, review.path, review.staged, env) != review.entry:
                    raise GitError(STALE)
                updated = _read_file(directory / "index", INDEX_LIMIT)
                if updated is None:
                    raise GitError("Git did not write the reviewed index.")
                stream.write(updated)
                stream.flush()
                if index is not None:
                    os.fchmod(stream.fileno(), (self.directory / "index").stat().st_mode & 0o777)
                os.fsync(stream.fileno())
                self._check(review, self._index())
                os.replace(lock, self.directory / "index")

    def _identity(self):
        # Read identity as data. Git config does not invoke hooks or helpers.
        env = {key: os.environ[key] for key in ("HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL")
               if key in os.environ}
        values = tuple(
            self._run(self.directory, "config", "--get", key, allowed=(0, 1), extra_env=env,
                      owner_config=True)
            .removesuffix(b"\n").decode("utf-8", "replace") for key in ("user.name", "user.email")
        )
        if any(not value or len(value) > 250 or value != value.strip()
               or re.search(r"[<>\x00-\x1f\x7f-\x9f]", value) for value in values):
            raise GitError("Set a Git user.name and user.email before committing.")
        return values

    def commit_review(self, snapshot):
        settings = self._settings()
        index = self._index()
        self._check(snapshot, index)
        if not snapshot.head.ref:
            raise GitError("Switch to a local branch before committing in Studio.")
        with self._sandbox(snapshot.head, index, settings) as (directory, _):
            patch = self._run(directory, "diff", "--cached", *DIFF)
            if not patch:
                raise GitError("Stage a file before committing.")
            tree = self._run(directory, "write-tree").strip()
        self._check(snapshot, self._index())
        return CommitReview(snapshot.head, snapshot.index, tree, self._identity(), patch)

    def commit(self, review, message):
        message = message.strip().encode("utf-8")
        if not message or len(message) > MESSAGE_LIMIT or b"\0" in message:
            raise GitError("Enter a commit message of up to 16 KiB.")
        settings = self._settings()
        with self._index_lock():
            index = self._index()
            self._check(review, index)
            if not review.head.ref:
                raise GitError("Switch to a local branch before committing in Studio.")
            name, email = review.identity
            if self._identity() != review.identity:
                raise GitError("The Git identity changed. Review the commit again.")
            with self._sandbox(review.head, index, settings, write_objects=True) as (directory, env):
                tree = self._run(directory, "write-tree", extra_env=env).strip()
                if tree != review.tree:
                    raise GitError(STALE)
                parents = ["-p", review.head.oid] if review.head.oid else []
                identity = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
                            "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
                commit = self._run(directory, "commit-tree", tree, *parents, "-F", "-",
                                   data=message + b"\n", extra_env=env | identity).strip()
            if not OID.fullmatch(commit):
                raise GitError("Git did not create a commit.")
            self._advance_head(review, commit)
        return commit

    def _advance_head(self, review, commit):
        # Preparing an update through HEAD holds both the symbolic HEAD lock
        # and the referent lock. Check the branch while those locks are held,
        # since two branches can have the same object ID.
        name, email = review.identity
        identity = {"GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
        old = review.head.oid or b"0" * len(commit)
        with self._ref_transaction("commit (Kazeni Studio)",
                                   b"update HEAD " + commit + b" " + old + b"\n", identity):
            self._check(review, self._index())

    @contextmanager
    def _ref_transaction(self, message, updates, identity=None):
        env = git_env() | {"GIT_ALLOW_PROTOCOL": ""} | (identity or {})
        command = self._command(self.directory, "update-ref", "-m", message, "--stdin")
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
        ) as process:
            try:
                def step(request, response):
                    process.stdin.write(request)
                    process.stdin.flush()
                    if not select.select([process.stdout], [], [], 15)[0]:
                        raise GitError("Git took too long to lock or update HEAD.")
                    if process.stdout.readline() != response:
                        raise GitError(STALE)

                step(b"start\n", b"start: ok\n")
                step(updates + b"prepare\n", b"prepare: ok\n")
                yield
                step(b"commit\n", b"commit: ok\n")
            except BrokenPipeError as exc:
                raise GitError(STALE) from exc
            finally:
                # Closing stdin aborts a prepared transaction if its check
                # failed. Waiting also lets Git remove its reference locks.
                process.stdin.close()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
