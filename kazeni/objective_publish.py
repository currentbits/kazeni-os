"""Publish one reviewed objective commit through the selected repository's API."""
import base64
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import re
from types import SimpleNamespace
from urllib.parse import quote

from . import studio_forgejo as forgejo
from . import studio_forgejo_publish as studio


_BRANCH = re.compile(r"kazeni/objective-[0-9a-f]{24}")
_REPOSITORY = re.compile(r"https://([a-z0-9.-]+(?::[0-9]{1,5})?)/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
_SHA1 = re.compile(r"[0-9a-f]{40}")


class PartialPublish(ValueError):
    """The provider may have applied some writes before publication stopped."""


@dataclass(frozen=True)
class _GitHubChange(studio.Change):
    mode: str


def _github_changes(reader, parent, head):
    fields = reader.diff(parent, head).removesuffix(b"\0").split(b"\0")
    if len(fields) % 2:
        raise ValueError("Invalid change list")
    changes = []
    for metadata, raw_path in zip(fields[::2], fields[1::2]):
        old_mode, mode, old, new, status = metadata.decode("ascii").removeprefix(":").split()
        path = studio._path(raw_path, head)
        regular = ("100644", "100755")
        if status == "A" and mode in regular and _SHA1.fullmatch(new):
            changes.append(_GitHubChange("create", path, "", new, 0, mode))
        elif status == "M" and old_mode in regular and mode in regular and _SHA1.fullmatch(new):
            changes.append(_GitHubChange("update", path, old, new, 0, mode))
        elif status == "D" and old_mode in regular:
            changes.append(_GitHubChange("delete", path, old, "", 0, old_mode))
        else:
            raise ValueError("GitHub objective publication requires regular files")
    if not 0 < len(changes) <= studio.MAX_FILES:
        raise ValueError("The objective has an unsupported number of files")
    sizes = reader.sizes(sorted({change.new_blob for change in changes if change.new_blob}))
    if any(change.new_blob and change.new_blob not in sizes for change in changes):
        raise ValueError("A local objective blob is missing")
    changes = tuple(replace(change, size=sizes.get(change.new_blob, 0)) for change in changes)
    if sum(change.size for change in changes) > studio.CONTENT_LIMIT:
        raise ValueError("The objective file contents exceed the publication limit")
    return changes


def _object(value):
    return value if isinstance(value, dict) else {}


class _GitHub(forgejo.Client):
    def request(self, method, *path, payload=None):
        prefix = "https://api.github.com/repos/" + self.config.repository
        url = "/".join((prefix, *(quote(segment, safe="") for segment in path)))
        data, _ = self._exchange(method, url, payload, message=lambda code: f"GitHub returned HTTP {code}")
        return _object(data)

    def branch(self, name):
        ref = "refs/heads/" + name
        try:
            data = self.request("GET", "git", "ref", "heads", *name.split("/"))
        except forgejo.ForgejoError as exc:
            if exc.status == 404:
                return None
            raise
        sha = _object(data.get("object")).get("sha")
        if data.get("ref") != ref or not isinstance(sha, str) or not _SHA1.fullmatch(sha):
            raise ValueError("GitHub returned an unexpected branch")
        return sha


@dataclass
class _Publication:
    repository: str
    provider: str
    client: object
    plan: studio.Plan
    files: dict
    forgejo_payload: dict | None = None

    def branch(self, name):
        if self.provider == "github":
            return self.client.branch(name)
        branch = studio.get_branch(self.client, name)
        return branch.sha if branch else None

    def positions(self, head=None):
        if self.branch(self.plan.head.name) != head:
            raise ValueError("The objective branch position changed. Review the repository again.")
        if self.branch(self.plan.base.name) != self.plan.base.sha:
            raise ValueError("The destination branch moved. Review the repository again.")

    def review(self):
        plan = self.plan
        commit = plan.commits[0]
        if self.provider == "forgejo":
            return "Repository: " + self.repository + "\n" + studio.review_text(plan)
        files = "\n".join(f"  {change.operation} {change.path}" for change in commit.changes)
        return (
            f"GitHub repository: {self.repository}\n"
            f"Destination: {plan.base.name} ({plan.base.sha})\n"
            f"New branch: {plan.head.name}\n"
            f"Reviewed commit: {plan.head.sha}\n"
            f"Reviewed tree: {commit.tree}\n\n"
            f"Files\n{files}\n\n"
            f"Pull request title\n{plan.title}\n\n"
            f"Pull request description\n{plan.body}\n\n"
            "GitHub will create one commit with the reviewed tree and parent. "
            "The remote commit ID may differ.\n"
        )

    def token(self):
        # The owner-side approval store associates this fingerprint with the objective.
        data = json.dumps([self.provider, self.repository, asdict(self.plan)], sort_keys=True)
        return hashlib.sha256(data.encode("ascii")).hexdigest()

    def github_commit(self, base_tree):
        client, plan = self.client, self.plan
        commit = plan.commits[0]
        entries = []
        for change in commit.changes:
            sha = None
            if change.new_blob:
                content = base64.b64encode(self.files[change.new_blob]).decode("ascii")
                response = client.request("POST", "git", "blobs", payload={"content": content, "encoding": "base64"})
                sha = response.get("sha")
                if sha != change.new_blob:
                    raise ValueError("GitHub returned an unexpected blob")
            entries.append({"path": change.path, "mode": change.mode, "type": "blob", "sha": sha})
        response = client.request("POST", "git", "trees", payload={"base_tree": base_tree, "tree": entries})
        if response.get("sha") != commit.tree:
            raise ValueError("GitHub returned an unexpected tree")
        response = client.request("POST", "git", "commits", payload={
            "message": commit.message, "tree": commit.tree, "parents": [plan.base.sha],
            "author": asdict(commit.author), "committer": asdict(commit.committer),
        })
        return studio._written_commit({"commit": response})

    def write(self):
        plan = self.plan
        base_tree = None
        if self.provider == "github":
            data = self.client.request("GET", "git", "commits", plan.base.sha)
            base_tree = _object(data.get("tree")).get("sha")
            if (data.get("sha") != plan.base.sha or not isinstance(base_tree, str)
                    or not _SHA1.fullmatch(base_tree)):
                raise ValueError("GitHub did not return the reviewed base commit")
        self.positions()
        try:
            if self.provider == "github":
                head, tree, parents = self.github_commit(base_tree)
            else:
                head, tree, parents = studio._written_commit(self.client.change_files(self.forgejo_payload))
            if not head or tree != plan.commits[0].tree or parents != [plan.base.sha]:
                raise ValueError("The remote commit differs from the reviewed tree or parent")
            if self.provider == "github":
                self.positions()
                ref = "refs/heads/" + plan.head.name
                data = self.client.request("POST", "git", "refs", payload={"ref": ref, "sha": head})
                if data.get("ref") != ref or _object(data.get("object")).get("sha") != head:
                    raise ValueError("GitHub returned an unexpected new branch")
            self.positions(head)
            if self.provider == "github":
                data = self.client.request("POST", "pulls", payload={
                    "base": plan.base.name, "head": plan.head.name,
                    "title": plan.title, "body": plan.body,
                })
            else:
                data = self.client.create_pull(plan.base.name, plan.head.name, plan.title, plan.body)
            return self.result(_object(data), head)
        except (ValueError, OSError):
            raise PartialPublish(
                "Publication could not be verified. The remote may contain new objects, the branch, "
                "or the pull request. Inspect the repository before trying again."
            ) from None

    def result(self, data, head):
        number = data.get("number")
        if type(number) is not int or not 0 < number < 2 ** 31:
            raise ValueError("The provider did not return a pull request number")
        for key, name, sha in (("base", self.plan.base.name, self.plan.base.sha),
                               ("head", self.plan.head.name, head)):
            side = _object(data.get(key))
            repo = _object(side.get("repo")).get("full_name")
            if (side.get("ref") != name or side.get("sha") != sha or not isinstance(repo, str)
                    or repo.casefold() != self.plan.config.repository.casefold()):
                raise ValueError("The provider returned an unexpected pull request")
        pull_path = "pull" if self.provider == "github" else "pulls"
        return {"url": f"{self.repository}/{pull_path}/{number}", "number": number,
                "branch": self.plan.head.name, "head": head}


def destination(provider, repository, base):
    match = _REPOSITORY.fullmatch(repository) if isinstance(repository, str) else None
    if not match or provider not in ("github", "forgejo"):
        raise ValueError("Select an HTTPS repository for the publication provider")
    host, name = match.groups()
    if (repository.lower().endswith(".git") or any(part in (".", "..") for part in name.split("/"))
            or (host == "github.com") != (provider == "github")
            or provider == "forgejo" and host.split(":")[0] in ("github.com", "api.github.com")):
        raise ValueError("Select a repository on the publication provider")
    studio.check_branch(base)
    return forgejo.Config.make("https://" + host, name)


def _plan(mission, provider, repository, base, branch, head, commit, title, body, credential):
    config = destination(provider, repository, base)
    if not isinstance(branch, str) or not _BRANCH.fullmatch(branch) or studio.check_branch(base) != base or base == branch:
        raise ValueError("Choose distinct destination and objective branches")
    if (not studio._oid(head) or not studio._oid(commit) or len(head) != len(commit)
            or provider == "github" and not _SHA1.fullmatch(head)):
        raise ValueError("Expected a complete local commit ID and base commit ID")
    credential = studio.check_write_token(credential)
    title, body = studio.check_title(title), studio.check_body(body)
    studio._no_tokens((credential,), repository, title, body, base, branch, head, commit)

    reader = studio.LocalReader(mission.repo)
    try:
        # Refuse a chain before reading its file changes.
        tree, parents, author, committer, message = studio.parse_commit(head, reader.commit(head))
        if parents != [commit]:
            raise ValueError("The objective commit must have the reviewed base as its only parent")
        if provider == "github":
            changes = _github_changes(reader, commit, head)
            commits = (studio.LocalCommit(head, commit, tree, author, committer, message, changes),)
        else:
            commits = studio.local_chain(reader, head, commit)
        reviewed = commits[0]
        studio._no_tokens((credential,), reviewed.message, *asdict(reviewed.author).values(),
                          *asdict(reviewed.committer).values(), *(change.path for change in reviewed.changes))
        files = {}
        for change in reviewed.changes:
            if change.new_blob:
                if change.new_blob not in files:
                    files[change.new_blob] = reader.blob(change.new_blob)
                content = files[change.new_blob]
                if len(content) != change.size or credential.encode("ascii") in content:
                    raise ValueError("The selected file contents are invalid for publication")
    except (ValueError, OSError):
        raise ValueError("The local objective commit could not be verified for publication") from None
    plan = studio.Plan(config, "local", studio.Branch(base, commit), studio.Branch(branch, head),
                       title, body, commits)
    if provider == "github":
        client = _GitHub(forgejo.Config("https://api.github.com", config.repository), credential)
        return _Publication(repository, provider, client, plan, files)
    client = studio.WriteClient(config, credential)
    payload = studio._file_payload(plan, reviewed, SimpleNamespace(blob=files.__getitem__), True)
    return _Publication(repository, provider, client, plan, files, payload)


def prepare(mission, provider, repository, base, branch, head, commit, title, body, credential):
    """Return repository state and exact text for the owner's publication review."""
    publication = _plan(mission, provider, repository, base, branch, head, commit, title, body, credential)
    try:
        publication.positions()
    except OSError:
        raise ValueError("The remote repository branches could not be checked") from None
    return {"token": publication.token(), "review": publication.review()}


def publish(mission, provider, repository, base, branch, head, commit, title, body, credential, reviewed):
    """Revalidate the approved fingerprint and release one new branch and pull request."""
    publication = _plan(mission, provider, repository, base, branch, head, commit, title, body, credential)
    if reviewed != publication.token():
        raise ValueError("The publication details changed. Review them again.")
    try:
        return publication.write()
    except OSError:
        raise ValueError("The remote repository state could not be checked") from None
