import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from kazeni import objective_publish as publisher


BRANCH = "kazeni/objective-" + "7" * 24
CREDENTIAL = "mock-objective-credential"
REMOTE_HEAD = "b" * 40


class _Response(io.BytesIO):
    status = 200
    headers = {}

    def __init__(self, value):
        super().__init__(json.dumps(value).encode())


class _Remote:
    def __init__(self, case, provider):
        self.case = case
        self.github = provider == "github"
        self.host = "api.github.com" if self.github else "forge.example"
        self.base = case.base
        self.head = None
        self.posts = []
        self.pr_base = case.base
        self.remote_tree = case.tree

    def open(self, request, timeout):
        parts = urlsplit(request.full_url)
        self.case.assertEqual((parts.scheme, parts.netloc), ("https", self.host))
        self.case.assertEqual(request.get_header("Authorization"), f"token {CREDENTIAL}")
        path = parts.path.split("/repos/example/project/", 1)[1]
        if request.get_method() == "GET":
            if path == f"git/commits/{self.case.base}":
                return _Response({"sha": self.case.base, "tree": {"sha": self.case.base_tree}})
            name = path.removeprefix("git/ref/heads/" if self.github else "branches/")
            self.case.assertIn(name, ("main", BRANCH))
            head = self.base if name == "main" else self.head
            if head is None:
                raise HTTPError(request.full_url, 404, CREDENTIAL, {}, io.BytesIO())
            if self.github:
                return _Response({"ref": "refs/heads/" + name, "object": {"sha": head}})
            return _Response({"name": name, "commit": {"id": head}})
        self.case.assertEqual(request.get_method(), "POST")
        payload = json.loads(request.data)
        self.case.assertNotIn(CREDENTIAL, request.data.decode())
        self.posts.append((path, payload))
        commit = {"sha": REMOTE_HEAD, "tree": {"sha": self.remote_tree},
                  "parents": [{"sha": self.case.base}]}
        if path == "git/blobs":
            return _Response({"sha": self.case.blob})
        if path == "git/trees":
            self.case.assertEqual(payload["base_tree"], self.case.base_tree)
            return _Response({"sha": self.remote_tree})
        if path == "git/commits":
            return _Response(commit)
        if path in ("git/refs", "contents"):
            self.case.assertIsNone(self.head)
            self.head = REMOTE_HEAD
            if self.github:
                return _Response({"ref": "refs/heads/" + BRANCH, "object": {"sha": self.head}})
            self.case.assertEqual((payload["branch"], payload["new_branch"]), ("main", BRANCH))
            return _Response({"commit": commit})
        self.case.assertEqual(path, "pulls")
        self.case.assertEqual(payload, {"base": "main", "head": BRANCH, "title": "Ship objective", "body": "Details"})
        return _Response({
            "number": 12, "html_url": f"https://untrusted.example/{CREDENTIAL}",
            "base": {"ref": "main", "sha": self.pr_base, "repo": {"full_name": "example/project"}},
            "head": {"ref": BRANCH, "sha": self.head, "repo": {"full_name": "example/project"}},
        })


class ObjectivePublicationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.git("init", "--quiet")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.test")
        (self.repo / "example.txt").write_text("before\n")
        self.git("add", "example.txt")
        self.git("commit", "--quiet", "-m", "Base")
        self.base = self.git("rev-parse", "HEAD")
        self.base_tree = self.git("rev-parse", "HEAD^{tree}")
        (self.repo / "example.txt").write_text("after\n")
        self.git("commit", "--quiet", "-am", "Change example")
        self.head = self.git("rev-parse", "HEAD")
        self.tree = self.git("rev-parse", "HEAD^{tree}")
        self.blob = self.git("rev-parse", "HEAD:example.txt")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def inputs(self, provider):
        site = "github.com" if provider == "github" else "forge.example"
        return dict(mission=SimpleNamespace(repo=self.repo), provider=provider,
                    repository=f"https://{site}/example/project", base="main", branch=BRANCH,
                    head=self.head, commit=self.base, title="Ship objective", body="Details",
                    credential=CREDENTIAL)

    def test_publishes_reviewed_tree_and_builds_the_url_locally(self):
        for provider in ("github", "forgejo"):
            with self.subTest(provider=provider):
                args = self.inputs(provider)
                remote = _Remote(self, provider)
                with patch.object(publisher.forgejo, "_opener", return_value=remote):
                    review = publisher.prepare(**args)
                    for text in (args["repository"], self.head, self.base, BRANCH,
                                 "example.txt", args["title"], args["body"]):
                        self.assertIn(text, review["review"])
                    self.assertNotIn(CREDENTIAL, str(review))
                    self.assertEqual(remote.posts, [])
                    result = publisher.publish(**args, reviewed=review["token"])
                pull_path = "pull" if provider == "github" else "pulls"
                self.assertEqual(result, {"url": f"{args['repository']}/{pull_path}/12",
                                          "number": 12, "branch": BRANCH, "head": REMOTE_HEAD})
                expected = ["git/blobs", "git/trees", "git/commits", "git/refs"] if remote.github else ["contents"]
                self.assertEqual([path for path, _ in remote.posts], [*expected, "pulls"])

    def test_github_keeps_the_executable_mode(self):
        (self.repo / "example.txt").chmod(0o755)
        self.git("add", "example.txt")
        self.git("commit", "--quiet", "--amend", "--no-edit")
        self.head = self.git("rev-parse", "HEAD")
        self.tree = self.git("rev-parse", "HEAD^{tree}")
        args = self.inputs("github")
        remote = _Remote(self, "github")
        with patch.object(publisher.forgejo, "_opener", return_value=remote):
            review = publisher.prepare(**args)
            publisher.publish(**args, reviewed=review["token"])
        self.assertEqual(dict(remote.posts)["git/trees"]["tree"][0]["mode"], "100755")

    def test_changed_review_or_existing_branch_causes_no_writes(self):
        args = self.inputs("github")
        remote = _Remote(self, "github")
        with patch.object(publisher.forgejo, "_opener", return_value=remote):
            review = publisher.prepare(**args)
            with self.assertRaisesRegex(ValueError, "details changed"):
                publisher.publish(**(args | {"title": "Changed"}), reviewed=review["token"])
            remote.head = REMOTE_HEAD
            with self.assertRaisesRegex(ValueError, "branch position changed"):
                publisher.publish(**args, reviewed=review["token"])
            self.assertEqual(remote.posts, [])

    def test_bad_tree_or_pr_reports_partial_and_stops(self):
        for provider, issue in (("github", "tree"), ("forgejo", "base")):
            with self.subTest(provider=provider):
                args = self.inputs(provider)
                remote = _Remote(self, provider)
                if issue == "tree":
                    remote.remote_tree = "1" * 40
                else:
                    remote.pr_base = "1" * 40
                with patch.object(publisher.forgejo, "_opener", return_value=remote):
                    review = publisher.prepare(**args)
                    with self.assertRaisesRegex(publisher.PartialPublish, "could not be verified"):
                        publisher.publish(**args, reviewed=review["token"])
                self.assertEqual([path for path, _ in remote.posts],
                                 ["git/blobs", "git/trees"] if issue == "tree" else ["contents", "pulls"])

    def test_repository_redirectors_and_credential_in_blob_are_refused(self):
        args = self.inputs("github")
        with patch.object(publisher.forgejo, "_opener") as opener:
            for repository in ("https://github.com.evil.example/example/project",
                               "https://github.com@example.org/example/project",
                               "https://github.com/example/project.git"):
                with self.subTest(repository=repository), self.assertRaises(ValueError):
                    publisher.prepare(**(args | {"repository": repository}))
            (self.repo / "example.txt").write_text(CREDENTIAL)
            self.git("commit", "--quiet", "--amend", "-am", "Updated")
            with self.assertRaisesRegex(ValueError, "could not be verified") as raised:
                publisher.prepare(**(args | {"head": self.git("rev-parse", "HEAD")}))
            self.assertNotIn(CREDENTIAL, str(raised.exception))
            opener.assert_not_called()
