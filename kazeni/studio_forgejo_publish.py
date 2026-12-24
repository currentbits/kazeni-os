"""Owner-reviewed Forgejo pull request publishing for Kazeni Studio.

Standard library only; nothing here runs on import or contacts the network on
its own. Two flows, both limited to the one repository the owner configured in
Studio → Forgejo:

* **Existing branch.** Open a pull request from a branch that already exists
  on that repository into another branch of the same repository. Fork heads
  (``user:branch``) are not accepted.
* **Local commits.** Publish a linear run of local commits to a *new* branch
  on that repository, then open the pull request. Studio never runs
  ``git push`` and never hands a credential to Git. It replays each commit
  through Forgejo's file API (``POST /repos/{owner}/{repo}/contents``) with the
  blob contents read from the local object store, and then checks that the
  tree Forgejo recorded is the local commit's tree object, bit for bit, and
  that its parent is the expected one. The first commit's parent must be the
  reviewed head of the remote base branch.

Review and authorization are separate steps:

1. ``prepare_remote`` / ``prepare_local`` read the current branch heads (and,
   for local commits, the local objects) and return a frozen ``Plan``.
   ``review_text(plan)`` is the exact text the owner reviews.
2. ``publish(plan, write_client, reader)`` performs the writes. Immediately
   before the first write it re-reads the branch heads with the write token
   and refuses if anything moved since review.

The write token is a separate input from the optional read token. It is held
only by the ``WriteClient`` built for one publish action and is never stored,
logged, put in a plan or sent anywhere but the configured host. Redirects and
environment proxies are refused for every request, as for reads.

Forgejo cannot make creating a pull request conditional on a head commit. The
head is checked just before the request and again in Forgejo's answer; a
mismatch after creation is reported, not hidden.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import base64
import re

from . import studio_forgejo as F

BRANCH_PAGE = 50
BRANCH_PAGES = 10                  # at most 500 branches are listed
TITLE_LIMIT = 255
BODY_LIMIT = 32 * 1024
MAX_CHAIN = 10                     # local commits published in one action
MAX_FILES = 200                    # changed files per commit
CONTENT_LIMIT = 4 * 1024 * 1024    # raw blob bytes sent per commit
MESSAGE_LIMIT = 16 * 1024          # characters of a local commit message
WRITE_RESPONSE = 6 * CONTENT_LIMIT  # the file API answers with the written contents
COMPARE_COMMITS = 50
MODE = "100644"                    # the only file mode Forgejo's file API writes

_OID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_BRANCH = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
_IDENT = re.compile(rb"^(?P<name>[^<>\n]*?) ?<(?P<email>[^<>\n]*)> (?P<time>\d{1,12}) (?P<tz>[+-]\d{4})$")
_PATH_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


class PublishError(ValueError):
    """Studio refused or could not finish a publish step. Never contains a token."""


# ------------------------------------------------------------------ validation

def check_branch(value, what="branch"):
    """A conservative subset of Git's ref name rules; returns the name or raises."""
    if not isinstance(value, str):
        raise PublishError(f"Enter the {what} name")
    name = value.strip()
    if not name:
        raise PublishError(f"Enter the {what} name")
    if (not _BRANCH.fullmatch(name) or ".." in name or "//" in name or name.startswith(("/", "-"))
            or name.endswith(("/", ".")) or name == "HEAD"
            or any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))):
        raise PublishError(f"The {what} name may use letters, digits and . _ / - in ordinary Git form")
    return name


def check_title(value):
    if not isinstance(value, str) or not value.strip():
        raise PublishError("Enter a pull request title")
    title = value.strip()
    if len(title) > TITLE_LIMIT or title != F.clean_line(title, TITLE_LIMIT):
        raise PublishError(f"The title must be one line of at most {TITLE_LIMIT} characters "
                           "without control or invisible characters")
    return title


def check_body(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PublishError("The description must be text")
    body = value.replace("\r\n", "\n").strip("\n")
    if len(body) > BODY_LIMIT:
        raise PublishError(f"The description is longer than {BODY_LIMIT // 1024} KiB")
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]", body):
        raise PublishError("The description contains control or invisible characters")
    return body


def check_write_token(token):
    token = F.check_token(token)
    if not token:
        raise PublishError("Enter a Forgejo token with repository write access for this action")
    return token


def _oid(value):
    return value if isinstance(value, str) and _OID.fullmatch(value) else ""


# ---------------------------------------------------------------------- client

@dataclass(frozen=True)
class Branch:
    name: str
    sha: str


def _branch(data):
    if not isinstance(data, dict):
        return None
    name, commit = data.get("name"), data.get("commit")
    sha = _oid(commit.get("id")) if isinstance(commit, dict) else ""
    try:
        name = check_branch(name)
    except PublishError:
        return None
    return Branch(name, sha) if sha else None


def _read_message(code):
    if code in (401, 403):
        return f"Forgejo refused to list branches (HTTP {code}). Check the read token."
    if code == 404:
        return "Forgejo could not find that repository or branch (HTTP 404)."
    return F._http_message(code)


def list_branches(client):
    """(branches sorted by name, number of entries skipped as unusual)."""
    found, skipped = {}, 0
    for page in range(1, BRANCH_PAGES + 1):
        data, total = client._exchange("GET", client.config.api(
            "branches", query={"page": page, "limit": BRANCH_PAGE}), message=_read_message)
        if not isinstance(data, list):
            raise F.ForgejoError("Forgejo returned an unexpected branch list")
        for entry in data[:BRANCH_PAGE * 2]:
            branch = _branch(entry)
            if branch is None:
                skipped += 1
            else:
                found.setdefault(branch.name, branch)
        more = total > page * BRANCH_PAGE if total is not None else len(data) >= BRANCH_PAGE
        if not more:
            break
    return sorted(found.values(), key=lambda b: b.name.casefold()), skipped


def get_branch(client, name):
    """The branch's current head, or None if Forgejo answers 404."""
    name = check_branch(name)
    try:
        data, _ = client._exchange("GET", client.config.api("branches", *name.split("/")),
                                   message=_read_message)
    except F.ForgejoError as exc:
        if exc.status == 404:
            return None
        raise
    branch = _branch(data)
    if branch is None or branch.name != name:
        raise F.ForgejoError("Forgejo returned an unexpected branch")
    return branch


@dataclass(frozen=True)
class RemoteCommit:
    sha: str
    subject: str
    author: str


def compare(client, base_sha, head_sha):
    """(commits on head not on base, total count) or None when Forgejo cannot compare."""
    try:
        data, _ = client._exchange("GET", client.config.api("compare", f"{base_sha}...{head_sha}"),
                                   message=_read_message)
    except F.ForgejoError as exc:
        if exc.status in (404, 405, 422):
            return None
        raise
    if not isinstance(data, dict) or not isinstance(data.get("commits"), list):
        return None
    commits = []
    for entry in data["commits"][:COMPARE_COMMITS]:
        if not isinstance(entry, dict) or not _oid(entry.get("sha")):
            continue
        detail = entry.get("commit") if isinstance(entry.get("commit"), dict) else {}
        message = detail.get("message") if isinstance(detail.get("message"), str) else ""
        author = detail.get("author") if isinstance(detail.get("author"), dict) else {}
        commits.append(RemoteCommit(entry["sha"], F.clean_line(message.split("\n", 1)[0], 120) or "(no subject)",
                                    F.clean_line(author.get("name"), 60) or "unknown"))
    total = data.get("total_commits")
    if isinstance(total, bool) or not isinstance(total, int) or total < len(commits):
        total = len(commits)
    return commits, total


def _write_message(what):
    def message(code):
        if code in (401, 403):
            return (f"Forgejo refused to {what} (HTTP {code}). The write token needs repository write "
                    "access, and the account needs permission on this repository.")
        if code == 404:
            return f"Forgejo could not {what} (HTTP 404). Check the repository and branches."
        if code == 409:
            return f"Forgejo refused to {what} (HTTP 409). A pull request or branch with these names may already exist."
        if code == 422:
            return f"Forgejo rejected the request to {what} (HTTP 422)."
        if code == 423:
            return f"Forgejo refused to {what} (HTTP 423). The repository is locked or archived."
        if 300 <= code < 400:
            return f"Forgejo answered with a redirect (HTTP {code}). Studio does not follow redirects."
        return f"Forgejo could not {what} (HTTP {code})."
    return message


class WriteClient(F.Client):
    """The only object that sends Forgejo writes. Built per publish action."""

    def __init__(self, config, token, opener=None):
        super().__init__(config, check_write_token(token), opener)

    def holds(self, text):
        return bool(self._token) and self._token in text

    def create_pull(self, base, head, title, body):
        data, _ = self._exchange("POST", self.config.api("pulls"),
                                 {"base": base, "head": head, "title": title, "body": body},
                                 message=_write_message("create the pull request"))
        return data

    def change_files(self, payload):
        data, _ = self._exchange("POST", self.config.api("contents"), payload, limit=WRITE_RESPONSE,
                                 message=_write_message("write the commit"))
        return data


# -------------------------------------------------------------- local commits

@dataclass(frozen=True)
class Identity:
    name: str
    email: str
    date: str                      # RFC 3339 with the original offset


@dataclass(frozen=True)
class Change:
    operation: str                 # "create", "update" or "delete"
    path: str
    old_blob: str                  # empty for create
    new_blob: str                  # empty for delete
    size: int                      # bytes of the new blob


@dataclass(frozen=True)
class LocalCommit:
    oid: str
    parent: str
    tree: str
    author: Identity
    committer: Identity
    message: str
    changes: tuple

    @property
    def subject(self):
        return F.clean_line(self.message.split("\n", 1)[0], 120) or "(no subject)"


def _identity(raw, what):
    match = _IDENT.fullmatch(raw)
    if not match:
        raise PublishError(f"The commit {what} line has an unsupported format")
    try:
        name, email = match["name"].decode("utf-8"), match["email"].decode("utf-8")
    except UnicodeDecodeError:
        raise PublishError(f"The commit {what} is not UTF-8") from None
    if F.clean_line(name, 200) != name or F.clean_line(email, 200) != email:
        raise PublishError(f"The commit {what} contains unsupported characters")
    tz = match["tz"].decode()
    offset = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * (1 if tz[0] == "+" else -1)
    try:
        when = datetime.fromtimestamp(int(match["time"]), timezone(offset))
    except (OverflowError, ValueError, OSError):
        raise PublishError(f"The commit {what} date is out of range") from None
    return Identity(name, email, when.isoformat())


def parse_commit(oid, raw):
    """(tree, parents, author, committer, message) from ``git cat-file commit`` output."""
    header, sep, message = raw.partition(b"\n\n")
    if not sep:
        header, message = raw.rstrip(b"\n"), b""
    tree, parents, author, committer = None, [], None, None
    for line in header.split(b"\n"):
        if line.startswith(b" "):
            continue                                  # continuation of gpgsig or mergetag
        key, _, value = line.partition(b" ")
        if key == b"tree":
            tree = value.decode("ascii", "replace")
        elif key == b"parent":
            parents.append(value.decode("ascii", "replace"))
        elif key == b"author":
            author = _identity(value, "author")
        elif key == b"committer":
            committer = _identity(value, "committer")
        elif key == b"encoding" and value.lower() not in (b"utf-8", b"utf8"):
            raise PublishError(f"Commit {oid[:12]} uses the {value.decode('ascii', 'replace')[:20]} "
                               "encoding; Studio publishes UTF-8 messages only")
    if not _oid(tree) or not all(_oid(p) for p in parents) or author is None or committer is None:
        raise PublishError(f"Commit {oid[:12]} has an unsupported format")
    try:
        text = message.decode("utf-8")
    except UnicodeDecodeError:
        raise PublishError(f"The message of commit {oid[:12]} is not UTF-8") from None
    if "\0" in text or len(text) > MESSAGE_LIMIT:
        raise PublishError(f"The message of commit {oid[:12]} is too long or contains NUL")
    return tree, parents, author, committer, text


def _path(raw, oid):
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PublishError(f"Commit {oid[:12]} changes a path that is not UTF-8") from None
    parts = path.split("/")
    if (not path or len(path) > 1024 or _PATH_CONTROL.search(path)
            or any(part in ("", ".", "..") for part in parts) or parts[0] == ".git"):
        raise PublishError(f"Commit {oid[:12]} changes a path Studio will not publish")
    return path


def parse_raw_diff(oid, raw):
    """Changes from ``git diff-tree -r -z --raw --no-renames`` output.

    Only ordinary non-executable files can be published through the file API;
    anything else is refused with the reason.
    """
    fields = raw.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()
    if len(fields) % 2:
        raise PublishError(f"Git returned an unexpected change list for {oid[:12]}")
    changes = []
    for meta, path in zip(fields[0::2], fields[1::2]):
        parts = meta.decode("ascii", "replace").lstrip(":").split(" ")
        if len(parts) != 5:
            raise PublishError(f"Git returned an unexpected change list for {oid[:12]}")
        old_mode, new_mode, old_blob, new_blob, status = parts
        name = _path(path, oid)
        if status == "A" and new_mode == MODE:
            changes.append(Change("create", name, "", new_blob, 0))
        elif status == "M" and old_mode == new_mode == MODE:
            changes.append(Change("update", name, old_blob, new_blob, 0))
        elif status == "D" and old_mode == MODE:
            changes.append(Change("delete", name, old_blob, "", 0))
        else:
            kind = {"120000": "symbolic link", "160000": "submodule", "100755": "executable file"}
            what = kind.get(new_mode if status != "D" else old_mode, "file mode or type change")
            raise PublishError(f"Commit {oid[:12]} changes {name!r} as a {what}. Forgejo's file API "
                               "writes ordinary files only; push this commit with Git instead")
    if not changes:
        raise PublishError(f"Commit {oid[:12]} changes no files; Studio does not publish empty commits")
    if len(changes) > MAX_FILES:
        raise PublishError(f"Commit {oid[:12]} changes more than {MAX_FILES} files")
    return changes


class LocalReader:
    """Reads commits and blobs from the Studio checkout through GitStore's hardened runner.

    Only object-store reads are made: ``cat-file`` and ``diff-tree`` with the
    protocol allowlist empty, hooks off and the owner's global configuration
    ignored. Nothing contacts a remote or writes to the repository.
    """

    def __init__(self, repo, *, scratch=False):
        from .studio_git_store import GitStore    # PySide-free; imported lazily for headless use
        self.store = GitStore(repo)
        self.directory = self.store.repo if scratch else self.store.directory
        self._checked = scratch                 # only for a private repository created by Studio

    def _git(self, *args, data=None, allowed=(0,)):
        if not self._checked:
            self.store._settings()
            self._checked = True
        return self.store._run(self.directory, *args, data=data, allowed=allowed)

    def history(self):
        """[(oid, date, subject)] for recent commits on HEAD, newest first."""
        snapshot = self.store.snapshot()
        return [(r.oid.decode("ascii"), r.date, F.clean_line(r.subject, 120)) for r in snapshot.history]

    def head_label(self):
        return self.store.snapshot().head.label

    def object_format(self):
        return self._git("rev-parse", "--show-object-format").strip().decode("ascii", "replace")

    def has_commit(self, oid):
        return bool(self._git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{oid}^{{commit}}",
                              allowed=(0, 1)).strip())

    def commit(self, oid):
        return self._git("cat-file", "commit", oid)

    def diff(self, parent, oid):
        return self._git("diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-commit-id",
                         "--ignore-submodules=none", parent, oid, "--")

    def sizes(self, blobs):
        if not blobs:
            return {}
        out = self._git("cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
                        data="".join(b + "\n" for b in blobs).encode("ascii"))
        sizes = {}
        for line in out.decode("ascii", "replace").splitlines():
            parts = line.split(" ")
            if len(parts) == 3 and parts[1] == "blob" and parts[2].isdigit():
                sizes[parts[0]] = int(parts[2])
        return sizes

    def blob(self, oid):
        return self._git("cat-file", "blob", oid)


def local_chain(reader, tip, base_sha):
    """The linear commits from ``base_sha`` (exclusive) to ``tip``, oldest first."""
    tip, base_sha = _oid(tip), _oid(base_sha)
    if not tip:
        raise PublishError("Choose a local commit")
    if not base_sha:
        raise PublishError("The remote base branch has no usable head commit")
    if len(tip) != len(base_sha):
        raise PublishError("The local repository and Forgejo use different object formats")
    if not reader.has_commit(base_sha):
        raise PublishError(f"The base head {base_sha[:12]} is not in this checkout. Fetch the base branch "
                           "with Git, rebase your commits onto it, then review again")
    if tip == base_sha:
        raise PublishError("The selected commit is the base head itself; there is nothing to publish")
    chain, current = [], tip
    while current != base_sha:
        if len(chain) == MAX_CHAIN:
            raise PublishError(f"The selected commit is more than {MAX_CHAIN} commits ahead of the base "
                               "head, or is not based on it. Rebase onto the reviewed base head first")
        tree, parents, author, committer, message = parse_commit(current, reader.commit(current))
        if not parents:
            raise PublishError(f"The selected commit is not based on the base head {base_sha[:12]}. "
                               "Rebase onto the reviewed base head first")
        if len(parents) != 1:
            raise PublishError(f"Commit {current[:12]} is a merge commit; Studio publishes "
                               "a linear series on top of the base head only")
        changes = parse_raw_diff(current, reader.diff(parents[0], current))
        chain.append(LocalCommit(current, parents[0], tree, author, committer, message, tuple(changes)))
        current = parents[0]
    chain.reverse()
    for position, commit in enumerate(chain):
        sizes = reader.sizes(sorted({c.new_blob for c in commit.changes if c.new_blob}))
        resized = []
        for change in commit.changes:
            size = sizes.get(change.new_blob, -1) if change.new_blob else 0
            if size < 0:
                raise PublishError(f"Blob for {change.path!r} is missing from this checkout")
            resized.append(Change(change.operation, change.path, change.old_blob, change.new_blob, size))
        if sum(c.size for c in resized) > CONTENT_LIMIT:
            raise PublishError(f"Commit {commit.oid[:12]} adds more than {CONTENT_LIMIT // (1024 * 1024)} MiB "
                               "of file contents; push it with Git instead")
        chain[position] = LocalCommit(commit.oid, commit.parent, commit.tree, commit.author,
                                      commit.committer, commit.message, tuple(resized))
    return tuple(chain)


# ------------------------------------------------------------------------ plan

@dataclass(frozen=True)
class Plan:
    """Everything the owner reviews. Holds no token and no file contents."""
    config: F.Config
    source: str                    # "remote", "local" or "agent"
    base: Branch                   # reviewed base branch and head commit
    head: Branch                   # remote: existing head; local: new branch name and local tip
    title: str
    body: str
    commits: tuple = ()            # RemoteCommit (remote) or LocalCommit (local)
    total: object = None           # remote: commits on head not on base, None when unknown
    agent_task: str = ""
    patch_sha256: str = ""

    @property
    def request(self):
        """The owner's inputs this plan answers, for staleness checks in the dialog."""
        tip = self.agent_task if self.source == "agent" else self.head.sha if self.source == "local" else ""
        return (self.config, self.source, self.base.name, self.head.name, tip, self.title, self.body)


def prepare_remote(client, base, head, title, body, tokens=()):
    """Read the current heads of two branches of the configured repository and return a Plan."""
    base, head = check_branch(base, "base branch"), check_branch(head, "head branch")
    if base == head:
        raise PublishError("Choose different base and head branches")
    title, body = check_title(title), check_body(body)
    _no_tokens(tokens, title, body)
    base_branch, head_branch = get_branch(client, base), get_branch(client, head)
    if base_branch is None:
        raise PublishError(f"The base branch {base!r} does not exist on Forgejo")
    if head_branch is None:
        raise PublishError(f"The head branch {head!r} does not exist on Forgejo")
    if base_branch.sha == head_branch.sha:
        raise PublishError("The head branch points at the same commit as the base branch")
    found = compare(client, base_branch.sha, head_branch.sha)
    commits, total = found if found is not None else ((), None)
    if total == 0:
        raise PublishError("The head branch has no commits that are not already on the base branch")
    return Plan(client.config, "remote", base_branch, head_branch, title, body, tuple(commits), total)


def prepare_local(client, reader, base, new_branch, tip, title, body, tokens=(), *, expected_base=""):
    """Check a local commit series against the remote base head and return a Plan."""
    base, new_branch = check_branch(base, "base branch"), check_branch(new_branch, "new branch")
    if base == new_branch:
        raise PublishError("Choose a new branch name different from the base branch")
    title, body = check_title(title), check_body(body)
    _no_tokens(tokens, base, new_branch, title, body)
    base_branch = get_branch(client, base)
    if base_branch is None:
        raise PublishError(f"The base branch {base!r} does not exist on Forgejo")
    if expected_base and expected_base != base_branch.sha:
        raise PublishError(f"The base branch {base!r} must point to the agent's original commit "
                           f"{expected_base[:12]}. Choose a matching base branch.")
    if get_branch(client, new_branch) is not None:
        raise PublishError(f"A branch named {new_branch!r} already exists on Forgejo. Studio only "
                           "publishes to a new branch; choose another name")
    chain = local_chain(reader, tip, base_branch.sha)
    for commit in chain:
        _no_tokens(tokens, commit.message, *(c.path for c in commit.changes))
    return Plan(client.config, "local", base_branch, Branch(new_branch, chain[-1].oid), title, body, chain)


def _no_tokens(tokens, *texts):
    for token in tokens:
        token = token.strip() if isinstance(token, str) else ""
        if token and any(token in text for text in texts):
            raise PublishError("The data selected for publishing contains an access token. "
                               "Remove the token before publishing.")


def review_text(plan):
    """The exact text the owner reviews before authorizing the writes."""
    config = plan.config
    lines = ["Destination", f"  Forgejo: {config.base_url}", f"  Repository: {config.repository}",
             f"  Pull requests: {config.link('pulls')}", "",
             f"Base branch: {plan.base.name}", f"  head commit {plan.base.sha}"]
    if plan.source == "remote":
        lines += [f"Head branch: {plan.head.name} (already on Forgejo)", f"  head commit {plan.head.sha}", ""]
        if plan.total is None:
            lines.append("Forgejo did not provide a comparison. Check the commits on Forgejo before creating.")
        else:
            lines.append(f"Commits on {plan.head.name} not on {plan.base.name}: {plan.total}"
                         + (f" (first {len(plan.commits)} shown)" if plan.total > len(plan.commits) else ""))
            lines += [f"  {c.sha[:12]}  {c.subject}  · {c.author}" for c in plan.commits]
        lines += ["", "Writes after authorization",
                  "  1. Check that both branch heads are unchanged.",
                  f"  2. Create one pull request {plan.head.name} → {plan.base.name}."]
    else:
        files = sum(len(c.changes) for c in plan.commits)
        size = sum(ch.size for c in plan.commits for ch in c.changes)
        lines += [f"New branch: {plan.head.name} (must not exist yet)"]
        if plan.source == "agent":
            lines += [f"  prepared commit {plan.head.sha}", "",
                      f"Agent session: {plan.agent_task}", f"Export SHA-256: {plan.patch_sha256}"]
            commit_label = "Commits from the export to publish"
        else:
            lines += [f"  local tip {plan.head.sha}"]
            commit_label = "Local commits to publish"
        lines += ["", f"{commit_label}: {len(plan.commits)} · {files} file change"
                  f"{'s' * (files != 1)} · {size} bytes of contents"]
        for commit in plan.commits:
            lines += ["", f"  {commit.oid}", f"    parent {commit.parent}", f"    tree   {commit.tree}",
                      f"    author {commit.author.name} <{commit.author.email}> {commit.author.date}",
                      f"    committer {commit.committer.name} <{commit.committer.email}> {commit.committer.date}",
                      f"    {commit.subject}"]
            for change in commit.changes:
                sign = {"create": "A", "update": "M", "delete": "D"}[change.operation]
                lines.append(f"      {sign} {change.path}" + (f" ({change.size} bytes)" if change.new_blob else ""))
        lines += ["", "Writes after authorization",
                  "  1. Check that the base head is unchanged and the new branch does not exist.",
                  f"  2. Replay {len(plan.commits)} commit{'s' * (len(plan.commits) != 1)} through Forgejo's "
                  "file API, creating the new branch from the base head.",
                  "  3. After each commit, require Forgejo's tree and parent to match the local commit.",
                  f"  4. Create one pull request {plan.head.name} → {plan.base.name}.",
                  "  Forgejo records new commit IDs; the trees are identical to the local ones."]
    lines += ["", "Pull request title", f"  {plan.title}", "", "Pull request description",
              *(("  " + line) if line else "" for line in (plan.body or "(empty)").split("\n"))]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------- publish

@dataclass
class Result:
    number: int = 0
    link: str = ""
    head_sha: str = ""                         # head commit Forgejo reported for the pull request
    branch_created: bool = False
    commits: list = field(default_factory=list)  # [(local oid, Forgejo oid)]
    warnings: list = field(default_factory=list)


class PartialPublish(PublishError):
    """Some writes succeeded before a later step failed. ``result`` says which."""

    def __init__(self, message, result):
        super().__init__(message)
        self.result = result


def _verify_unchanged(client, plan):
    base = get_branch(client, plan.base.name)
    if base is None or base.sha != plan.base.sha:
        raise PublishError(f"The base branch {plan.base.name!r} changed on Forgejo since review. Review again")
    head = get_branch(client, plan.head.name)
    if plan.source == "remote" and (head is None or head.sha != plan.head.sha):
        raise PublishError(f"The head branch {plan.head.name!r} changed on Forgejo since review. Review again")
    if plan.source != "remote" and head is not None:
        raise PublishError(f"A branch named {plan.head.name!r} now exists on Forgejo. Review again")


def _file_payload(plan, commit, reader, first):
    files, total = [], 0
    for change in commit.changes:
        entry = {"operation": change.operation, "path": change.path}
        if change.new_blob:
            content = reader.blob(change.new_blob)
            total += len(content)
            if len(content) != change.size or total > CONTENT_LIMIT:
                raise PublishError(f"The contents of {change.path!r} differ from the reviewed size")
            entry["content"] = base64.b64encode(content).decode("ascii")
        if change.old_blob:
            entry["sha"] = change.old_blob
        files.append(entry)
    payload = {"branch": plan.base.name if first else plan.head.name, "files": files,
               "message": commit.message,
               "author": {"name": commit.author.name, "email": commit.author.email},
               "committer": {"name": commit.committer.name, "email": commit.committer.email},
               "dates": {"author": commit.author.date, "committer": commit.committer.date}}
    if first:
        payload["new_branch"] = plan.head.name
    return payload


def _written_commit(data):
    commit = data.get("commit") if isinstance(data, dict) else None
    if not isinstance(commit, dict):
        return "", "", []
    tree = commit.get("tree") if isinstance(commit.get("tree"), dict) else {}
    parents = commit.get("parents") if isinstance(commit.get("parents"), list) else []
    return (_oid(commit.get("sha")), _oid(tree.get("sha")),
            [_oid(p.get("sha")) if isinstance(p, dict) else "" for p in parents])


def publish(plan, client, reader=None, progress=None):
    """Perform the reviewed writes and return a Result.

    Raises PublishError before any write when the reviewed state is stale, and
    PartialPublish when a branch was created but a later step failed.
    """
    if not isinstance(plan, Plan) or plan.source not in ("remote", "local"):
        raise PublishError("Review the pull request again")
    return _publish(plan, client, reader, progress)


def _publish(plan, client, reader, progress, *, before_write=None):
    if not isinstance(client, WriteClient) or client.config != plan.config:
        raise PublishError("Review the pull request again")
    local = plan.source != "remote"
    if local and reader is None:
        raise PublishError("Local commits cannot be read in this window")
    texts = [plan.title, plan.body, plan.base.name, plan.head.name]
    for commit in plan.commits if local else ():
        texts.extend((commit.message, *(change.path for change in commit.changes)))
    if any(client.holds(text) for text in texts):
        raise PublishError("The data selected for publishing contains the write token. "
                           "Remove the token before publishing.")
    note = progress or (lambda text: None)
    note("Checking that the reviewed branches are unchanged …")
    _verify_unchanged(client, plan)
    if before_write is not None:
        before_write()
    result = Result()
    head_sha = plan.head.sha
    if local:
        parent = plan.base.sha
        for index, commit in enumerate(plan.commits):
            note(f"Writing commit {index + 1} of {len(plan.commits)} ({commit.oid[:12]}) …")
            payload = _file_payload(plan, commit, reader, index == 0)
            try:
                data = client.change_files(payload)
            except (OSError, ValueError) as exc:
                unsure = _uncertain(exc)
                if not result.branch_created and not unsure:
                    raise PublishError(str(exc)) from None
                if not result.branch_created:
                    raise PartialPublish(f"{exc}. Forgejo may or may not have created {plan.head.name!r}; "
                                         "check the repository before retrying", result) from None
                raise PartialPublish(f"{exc}. The branch {plan.head.name!r} exists with "
                                     f"{len(result.commits)}{' or more' if unsure else ''} of "
                                     f"{len(plan.commits)} commits; no pull request was created",
                                     result) from None
            result.branch_created = True
            sha, tree, parents = _written_commit(data)
            if not sha:
                raise PartialPublish(f"Forgejo did not report the commit it wrote on {plan.head.name!r}; "
                                     "no pull request was created. Inspect the branch on Forgejo", result)
            result.commits.append((commit.oid, sha))
            if tree != commit.tree or parents != [parent]:
                raise PartialPublish(f"Forgejo wrote commit {sha[:12]} on {plan.head.name!r}, but its "
                                     f"{'tree' if tree != commit.tree else 'parent'} differs from local commit "
                                     f"{commit.oid[:12]}. No pull request was created; inspect or delete the "
                                     "branch on Forgejo", result)
            parent = sha
        head_sha = parent
        if head_sha != plan.head.sha:
            result.warnings.append("Forgejo recorded new commit IDs with the same trees as the local commits.")
    note(f"Creating the pull request {plan.head.name} → {plan.base.name} …")
    try:
        data = client.create_pull(plan.base.name, plan.head.name, plan.title, plan.body)
    except (OSError, ValueError) as exc:
        if _uncertain(exc):
            raise PartialPublish(f"{exc}. Forgejo may or may not have created the pull request; check the "
                                 "repository's pull requests before retrying", result) from None
        if result.branch_created:
            raise PartialPublish(f"{exc}. The branch {plan.head.name!r} was published; create the pull "
                                 "request from it as an existing branch", result) from None
        raise PublishError(str(exc)) from None
    number = data.get("number") if isinstance(data, dict) else None
    if isinstance(number, bool) or not isinstance(number, int) or not 0 < number < 2 ** 31:
        raise PartialPublish("Forgejo did not report a pull request number. Check the repository's pull "
                             "requests before retrying", result)
    result.number = number
    result.link = plan.config.link("pulls", number)
    head = data.get("head") if isinstance(data.get("head"), dict) else {}
    result.head_sha = _oid(head.get("sha"))
    if result.head_sha != head_sha:
        result.warnings.append(f"Forgejo reports head commit {result.head_sha[:12] or 'unknown'} for the new pull "
                               f"request, not the reviewed {head_sha[:12]}. Check the pull request.")
    if _ref(data.get("base")) not in ("", plan.base.name) or _ref(head) not in ("", plan.head.name):
        result.warnings.append("Forgejo reports different branches for the new pull request. Check it.")
    return result


def _uncertain(exc):
    """True when a failed write may still have been applied by Forgejo."""
    if not isinstance(exc, F.ForgejoError):
        return False
    return exc.status is None or exc.status >= 500 or 200 <= exc.status < 300


def _ref(value):
    return value.get("ref") if isinstance(value, dict) and isinstance(value.get("ref"), str) else ""


def result_record(plan, result):
    """A plain dict summarizing a finished publish (no token, no contents)."""
    return {"version": 1, "source": "studio-forgejo-publish", "kind": plan.source,
            "base_url": plan.config.base_url, "repository": plan.config.repository,
            "number": result.number, "url": result.link,
            "base": plan.base.name, "base_sha": plan.base.sha,
            "head": plan.head.name, "head_sha": result.head_sha,
            "local_commits": [local for local, _ in result.commits],
            "forgejo_commits": [remote for _, remote in result.commits],
            "warnings": list(result.warnings)}
