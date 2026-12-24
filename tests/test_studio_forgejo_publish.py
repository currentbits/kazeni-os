"""Owner-reviewed Forgejo pull request publishing from Studio.

No test contacts the network. A fake Forgejo answers from a real bare Git
repository on disk, so the tree check runs against genuine Git trees.
"""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse

from kazeni import studio_forgejo as F
from kazeni import studio_forgejo_publish as P

try:
    from PySide6 import QtWidgets as W
    from kazeni.studio_forgejo_panel import ForgejoPanel
    from kazeni.studio_forgejo_publish_dialog import PublishDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    ForgejoPanel = PublishDialog = None

BASE = "https://forge.example.org"
READ = "read-token-value"
WRITE = "write-token-value"
ENV = {"PATH": os.defpath, "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
       "GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "ada@example.org",
       "GIT_COMMITTER_NAME": "Ada", "GIT_COMMITTER_EMAIL": "ada@example.org",
       "GIT_AUTHOR_DATE": "2026-12-01T10:00:00+01:00", "GIT_COMMITTER_DATE": "2026-12-01T10:00:00+01:00",
       "LC_ALL": "C"}


def git(cwd, *args, data=None, env=None):
    result = subprocess.run(["git", *args], cwd=cwd, input=data, capture_output=True, check=True,
                            env=ENV | (env or {}))
    return result.stdout.decode().strip()


def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class Response(io.BytesIO):
    def __init__(self, payload, status=200, headers=None):
        super().__init__(json.dumps(payload).encode())
        self.status, self.headers = status, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def http_error(url, code):
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO(b"{}"))


class FakeForgejo:
    """Answers the Forgejo API subset Studio uses from a bare repository.

    ``tamper`` lets a test make the server write something else, and
    ``fail`` maps "METHOD path-prefix" to an exception raised instead.
    """

    def __init__(self, bare):
        self.bare, self.requests, self.pulls, self.fail, self.tamper = bare, [], [], {}, None

    def heads(self):
        out = git(self.bare, "for-each-ref", "--format=%(refname:strip=2) %(objectname)", "refs/heads/")
        return dict(line.split(" ") for line in out.splitlines() if line)

    def open(self, request, timeout=None):
        self.requests.append(request)
        method = request.get_method()
        url = urllib.parse.urlsplit(request.full_url)
        assert f"{url.scheme}://{url.netloc}" == BASE, request.full_url
        path = urllib.parse.unquote(url.path.split("/api/v1/repos/team/app/", 1)[1])
        for key, error in self.fail.items():
            if f"{method} {path}".startswith(key):
                raise error
        body = json.loads(request.data) if request.data else None
        if method == "GET" and path == "branches":
            heads = self.heads()
            return Response([{"name": n, "commit": {"id": s}} for n, s in sorted(heads.items())],
                            headers={"X-Total-Count": str(len(heads))})
        if method == "GET" and path.startswith("branches/"):
            name = path[len("branches/"):]
            sha = self.heads().get(name)
            if sha is None:
                raise http_error(request.full_url, 404)
            return Response({"name": name, "commit": {"id": sha}})
        if method == "GET" and path.startswith("compare/"):
            base, head = path[len("compare/"):].split("...")
            out = git(self.bare, "log", "--format=%H%x00%s%x00%an", f"{base}..{head}")
            commits = [{"sha": h, "commit": {"message": s, "author": {"name": a}}}
                       for h, s, a in (line.split("\0") for line in out.splitlines())]
            return Response({"total_commits": len(commits), "commits": commits})
        if method == "POST" and path == "contents":
            return Response(self.change_files(body), 201)
        if method == "POST" and path == "pulls":
            heads = self.heads()
            if body["head"] not in heads or body["base"] not in heads:
                raise http_error(request.full_url, 404)
            if any(p["head"] == body["head"] and p["base"] == body["base"] for p in self.pulls):
                raise http_error(request.full_url, 409)
            number = len(self.pulls) + 1
            self.pulls.append(dict(body, number=number))
            return Response({"number": number, "html_url": "https://evil.example/pr",
                             "head": {"ref": body["head"], "sha": heads[body["head"]]},
                             "base": {"ref": body["base"]}}, 201)
        raise AssertionError(f"unexpected {method} {path}")

    def change_files(self, body):
        heads = self.heads()
        new = body.get("new_branch")
        if new and new in heads:
            raise http_error(BASE, 422)
        parent = heads[body["branch"]]
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index"), "GIT_WORK_TREE": tmp}
            git(self.bare, "read-tree", parent, env=env)
            for entry in body["files"]:
                current = git(self.bare, "ls-files", "-s", "--", entry["path"], env=env).split(" ")
                if entry["operation"] in ("update", "delete") and current[1:2] != [entry["sha"]]:
                    raise http_error(BASE, 422)
                if entry["operation"] == "delete":
                    git(self.bare, "update-index", "--force-remove", "--", entry["path"], env=env)
                    continue
                content = __import__("base64").b64decode(entry["content"])
                if self.tamper == "content":
                    content += b"tampered"
                blob = git(self.bare, "hash-object", "-w", "--stdin", data=content)
                git(self.bare, "update-index", "--add", "--cacheinfo", f"100644,{blob},{entry['path']}", env=env)
            tree = git(self.bare, "write-tree", env=env)
        ident = {"GIT_AUTHOR_NAME": body["author"]["name"], "GIT_AUTHOR_EMAIL": body["author"]["email"],
                 "GIT_COMMITTER_NAME": body["committer"]["name"], "GIT_COMMITTER_EMAIL": body["committer"]["email"],
                 "GIT_AUTHOR_DATE": body["dates"]["author"], "GIT_COMMITTER_DATE": body["dates"]["committer"]}
        sha = git(self.bare, "commit-tree", tree, "-p", parent, "-F", "-", data=body["message"].encode(), env=ident)
        git(self.bare, "update-ref", f"refs/heads/{new or body['branch']}", sha)
        return {"files": [], "commit": {"sha": sha, "tree": {"sha": tree}, "parents": [{"sha": parent}]}}

    def writes(self):
        return [r for r in self.requests if r.get_method() != "GET"]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "app"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("hello\n")
        (self.repo / "old.txt").write_text("old\n")
        self.base_sha = commit_all(self.repo, "Initial")
        self.bare = root / "server.git"
        git(root, "clone", "-q", "--bare", str(self.repo), str(self.bare))
        self.server = FakeForgejo(self.bare)
        self.config = F.Config.make(BASE, "team/app")
        self.read = F.Client(self.config, READ, self.server)

    def tearDown(self):
        self.tmp.cleanup()

    def write_client(self):
        return P.WriteClient(self.config, WRITE, self.server)

    def server_branch(self, name, files, message="Feature"):
        """Create a branch on the fake server with one commit on top of main."""
        work = Path(self.tmp.name) / f"work-{name.replace('/', '-')}"
        git(self.tmp.name, "clone", "-q", str(self.bare), str(work))
        git(work, "checkout", "-q", "-b", name)
        for path, text in files.items():
            (work / path).write_text(text)
        sha = commit_all(work, message)
        git(work, "push", "-q", "origin", name)
        return sha

    def local_commits(self):
        (self.repo / "README.md").write_text("hello\nworld\n")
        (self.repo / "data.bin").write_bytes(bytes(range(256)))
        first = commit_all(self.repo, "Add data")
        (self.repo / "old.txt").unlink()
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "guide.md").write_text("# Guide\n")
        second = commit_all(self.repo, "Move docs\n\nLonger body.")
        return first, second


class ValidationTests(unittest.TestCase):
    def test_branch_names(self):
        for good in ("main", "feature/x", "release-1.2", "a_b"):
            self.assertEqual(P.check_branch(f" {good} "), good)
        for bad in ("", "a..b", "a//b", "/a", "a/", "a.", ".a", "a/.b", "a.lock", "HEAD", "-x", "a b",
                    "a:b", "a~1", "a^", "a@{1}", "user:branch", "a\\b", "é", None):
            with self.subTest(bad=bad), self.assertRaises(P.PublishError):
                P.check_branch(bad)

    def test_title_body_and_token(self):
        self.assertEqual(P.check_title(" Fix it "), "Fix it")
        for bad in ("", "  ", "a\nb", "x" * 256, "a\u202eb"):
            with self.subTest(bad=bad), self.assertRaises(P.PublishError):
                P.check_title(bad)
        self.assertEqual(P.check_body("line\r\nnext\n"), "line\nnext")
        for bad in ("a\x00b", "a\u200bb", "x" * (P.BODY_LIMIT + 1)):
            with self.assertRaises(P.PublishError):
                P.check_body(bad)
        for bad in ("", None, "two words"):
            with self.assertRaises(ValueError):
                P.check_write_token(bad)

    def test_raw_diff_refuses_what_the_file_api_cannot_write(self):
        z = "0" * 40
        ok = f":000000 100644 {z} {'1' * 40} A\0new.txt\0:100644 100644 {'2' * 40} {'3' * 40} M\0a.txt\0" \
             f":100644 000000 {'4' * 40} {z} D\0gone.txt\0"
        changes = P.parse_raw_diff("c" * 40, ok.encode())
        self.assertEqual([c.operation for c in changes], ["create", "update", "delete"])
        for meta, word in ((f":000000 100755 {z} {'1' * 40} A", "executable"),
                           (f":000000 120000 {z} {'1' * 40} A", "symbolic link"),
                           (f":000000 160000 {z} {'1' * 40} A", "submodule"),
                           (f":100644 100755 {'1' * 40} {'1' * 40} M", "executable"),
                           (f":100644 120000 {'1' * 40} {'2' * 40} T", "symbolic link")):
            with self.subTest(meta=meta), self.assertRaisesRegex(P.PublishError, word):
                P.parse_raw_diff("c" * 40, f"{meta}\0x\0".encode())
        for path in ("../x", ".git/config", "a//b", "a\u202eb"):
            with self.subTest(path=path), self.assertRaises(P.PublishError):
                P.parse_raw_diff("c" * 40, f":000000 100644 {z} {'1' * 40} A\0{path}\0".encode())
        with self.assertRaisesRegex(P.PublishError, "no files"):
            P.parse_raw_diff("c" * 40, b"")

    def test_commit_parsing(self):
        raw = (b"tree " + b"a" * 40 + b"\nparent " + b"b" * 40 + b"\n"
               b"author Ada L <ada@example.org> 1764579600 +0100\n"
               b"committer Bob <bob@example.org> 1764579600 -0530\n"
               b"gpgsig -----BEGIN PGP SIGNATURE-----\n ignored\n -----END PGP SIGNATURE-----\n\nSubject\n\nBody\n")
        tree, parents, author, committer, message = P.parse_commit("c" * 40, raw)
        self.assertEqual((tree, parents), ("a" * 40, ["b" * 40]))
        self.assertEqual(author, P.Identity("Ada L", "ada@example.org", "2025-12-01T10:00:00+01:00"))
        self.assertEqual(committer.date, "2025-12-01T03:30:00-05:30")
        self.assertEqual(message, "Subject\n\nBody\n")
        with self.assertRaisesRegex(P.PublishError, "encoding"):
            P.parse_commit("c" * 40, raw.replace(b"\n\nSubject", b"\nencoding ISO-8859-1\n\nSubject"))
        with self.assertRaisesRegex(P.PublishError, "UTF-8"):
            P.parse_commit("c" * 40, raw + b"\xff")


class RemoteBranchTests(Fixture):
    def test_lists_branches_and_hides_unusual_names(self):
        self.server_branch("feature/x", {"a.txt": "a\n"})
        with patch.object(self.server, "heads", return_value={"main": self.base_sha, "bad name": self.base_sha}):
            branches, skipped = P.list_branches(self.read)
        self.assertEqual([b.name for b in branches], ["main"])
        self.assertEqual(skipped, 1)
        branches, _ = P.list_branches(self.read)
        self.assertEqual([b.name for b in branches], ["feature/x", "main"])
        self.assertTrue(all(r.get_header("Authorization") == f"token {READ}" for r in self.server.requests))

    def test_review_then_create_pull_request(self):
        head = self.server_branch("feature/x", {"a.txt": "a\n"}, "Add a")
        plan = P.prepare_remote(self.read, "main", "feature/x", "Add a", "Adds a.\n")
        self.assertEqual((plan.base, plan.head), (P.Branch("main", self.base_sha), P.Branch("feature/x", head)))
        text = P.review_text(plan)
        for expected in (BASE, "team/app", self.base_sha, head, "Commits on feature/x not on main: 1",
                         "Add a", "Adds a.", f"{BASE}/team/app/pulls"):
            self.assertIn(expected, text)
        self.assertEqual(self.server.writes(), [])
        result = P.publish(plan, self.write_client())
        self.assertEqual((result.number, result.link, result.head_sha), (1, f"{BASE}/team/app/pulls/1", head))
        self.assertEqual(result.warnings, [])
        self.assertEqual(self.server.pulls, [{"base": "main", "head": "feature/x", "title": "Add a",
                                              "body": "Adds a.", "number": 1}])
        [write] = self.server.writes()
        self.assertEqual(write.get_header("Authorization"), f"token {WRITE}")
        self.assertEqual(write.get_header("Content-type"), "application/json")
        record = P.result_record(plan, result)
        self.assertEqual(record["url"], f"{BASE}/team/app/pulls/1")
        self.assertNotIn(WRITE, json.dumps(record))

    def test_refuses_stale_heads_without_writing(self):
        self.server_branch("feature/x", {"a.txt": "a\n"})
        plan = P.prepare_remote(self.read, "main", "feature/x", "T", "")
        self.server_branch("feature/x-2", {"b.txt": "b\n"})
        git(self.bare, "update-ref", "refs/heads/feature/x", self.server.heads()["feature/x-2"])
        with self.assertRaisesRegex(P.PublishError, "head branch .* changed"):
            P.publish(plan, self.write_client())
        plan = P.prepare_remote(self.read, "main", "feature/x", "T", "")
        git(self.bare, "update-ref", "refs/heads/main", self.server.heads()["feature/x-2"])
        with self.assertRaisesRegex(P.PublishError, "base branch .* changed"):
            P.publish(plan, self.write_client())
        self.assertEqual(self.server.writes(), [])

    def test_prepare_refusals(self):
        self.server_branch("feature/x", {"a.txt": "a\n"})
        with self.assertRaisesRegex(P.PublishError, "different"):
            P.prepare_remote(self.read, "main", "main", "T", "")
        with self.assertRaisesRegex(P.PublishError, "does not exist"):
            P.prepare_remote(self.read, "main", "nope", "T", "")
        git(self.bare, "branch", "same", "main")
        with self.assertRaisesRegex(P.PublishError, "same commit"):
            P.prepare_remote(self.read, "main", "same", "T", "")
        with self.assertRaisesRegex(P.PublishError, "access token"):
            P.prepare_remote(self.read, "main", "feature/x", "T", f"see {READ}", tokens=(READ,))
        plan = P.prepare_remote(self.read, "main", "feature/x", "T", f"see {WRITE}")
        with self.assertRaisesRegex(P.PublishError, "write token"):
            P.publish(plan, self.write_client())
        self.assertEqual(self.server.writes(), [])

    def test_compare_is_optional(self):
        self.server_branch("feature/x", {"a.txt": "a\n"})
        self.server.fail["GET compare/"] = http_error(BASE, 404)
        plan = P.prepare_remote(self.read, "main", "feature/x", "T", "")
        self.assertIsNone(plan.total)
        self.assertIn("did not provide a comparison", P.review_text(plan))

    def test_write_errors(self):
        self.server_branch("feature/x", {"a.txt": "a\n"})
        plan = P.prepare_remote(self.read, "main", "feature/x", "T", "")
        P.publish(plan, self.write_client())
        with self.assertRaisesRegex(P.PublishError, "HTTP 409") as caught:
            P.publish(plan, self.write_client())
        self.assertNotIsInstance(caught.exception, P.PartialPublish)
        for code, word in ((403, "write access"), (307, "redirect")):
            self.server.fail["POST pulls"] = http_error(BASE, code)
            with self.assertRaisesRegex(P.PublishError, word):
                P.publish(plan, self.write_client())
        self.server.fail["POST pulls"] = urllib.error.URLError(ConnectionResetError())
        with self.assertRaisesRegex(P.PartialPublish, "may or may not"):
            P.publish(plan, self.write_client())
        self.server.fail["POST pulls"] = http_error(BASE, 502)
        with self.assertRaisesRegex(P.PartialPublish, "may or may not"):
            P.publish(plan, self.write_client())

    def test_writes_never_leave_the_configured_host(self):
        client = self.write_client()
        with self.assertRaisesRegex(F.ForgejoError, "configured Forgejo"):
            client._exchange("POST", "https://evil.example/api/v1/repos/team/app/pulls", {})
        self.assertEqual(self.server.requests, [])


class LocalCommitTests(Fixture):
    def test_publishes_local_commits_with_identical_trees(self):
        first, second = self.local_commits()
        plan = P.prepare_local(self.read, P.LocalReader(self.repo), "main", "studio/docs", second,
                               "Move docs", "Body")
        self.assertEqual([c.oid for c in plan.commits], [first, second])
        self.assertEqual(plan.head, P.Branch("studio/docs", second))
        text = P.review_text(plan)
        for expected in (first, second, "M README.md", "A data.bin (256 bytes)", "D old.txt",
                         "A docs/guide.md", "New branch: studio/docs", self.base_sha):
            self.assertIn(expected, text)
        self.assertEqual(self.server.writes(), [])

        result = P.publish(plan, self.write_client(), P.LocalReader(self.repo))
        remote_head = self.server.heads()["studio/docs"]
        self.assertEqual(git(self.bare, "rev-parse", f"{remote_head}^{{tree}}"),
                         git(self.repo, "rev-parse", f"{second}^{{tree}}"))
        self.assertEqual(git(self.bare, "rev-parse", f"{remote_head}~2"), self.base_sha)
        self.assertEqual(git(self.bare, "log", "-1", "--format=%an <%ae>%n%B", remote_head),
                         "Ada <ada@example.org>\nMove docs\n\nLonger body.")
        self.assertTrue(result.branch_created)
        self.assertEqual([local for local, _ in result.commits], [first, second])
        self.assertEqual((result.number, result.head_sha), (1, remote_head))
        writes = self.server.writes()
        self.assertEqual([w.full_url.rsplit("/", 1)[1] for w in writes], ["contents", "contents", "pulls"])
        self.assertTrue(all(w.get_header("Authorization") == f"token {WRITE}" for w in writes))
        payload = json.loads(writes[0].data)
        self.assertEqual((payload["branch"], payload["new_branch"]), ("main", "studio/docs"))
        self.assertNotIn("new_branch", json.loads(writes[1].data))
        self.assertEqual(json.loads(writes[1].data)["branch"], "studio/docs")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), second)        # local checkout untouched
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_refuses_existing_branch_and_unrelated_base(self):
        _, second = self.local_commits()
        self.server_branch("taken", {"x.txt": "x\n"})
        with self.assertRaisesRegex(P.PublishError, "already exists"):
            P.prepare_local(self.read, P.LocalReader(self.repo), "main", "taken", second, "T", "")
        moved = self.server_branch("moved", {"y.txt": "y\n"})
        git(self.bare, "update-ref", "refs/heads/main", moved)
        with self.assertRaisesRegex(P.PublishError, "not in this checkout"):
            P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", second, "T", "")
        git(self.repo, "fetch", "-q", str(self.bare), "main")
        with self.assertRaisesRegex(P.PublishError, "not based on the base head"):
            P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", second, "T", "")
        self.assertEqual(self.server.writes(), [])

    def test_refuses_unpublishable_commits(self):
        (self.repo / "run.sh").write_text("#!/bin/sh\n")
        os.chmod(self.repo / "run.sh", 0o755)
        tip = commit_all(self.repo, "Script")
        with self.assertRaisesRegex(P.PublishError, "executable"):
            P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", tip, "T", "")
        git(self.repo, "reset", "-q", "--hard", self.base_sha)
        (self.repo / "link").symlink_to("README.md")
        tip = commit_all(self.repo, "Link")
        with self.assertRaisesRegex(P.PublishError, "symbolic link"):
            P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", tip, "T", "")
        git(self.repo, "reset", "-q", "--hard", self.base_sha)
        (self.repo / "a.txt").write_text("a\n")
        tip = commit_all(self.repo, f"Leak {WRITE}")
        with self.assertRaisesRegex(P.PublishError, "access token"):
            P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", tip, "T", "", tokens=(WRITE,))
        plan = P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", tip, "T", "")
        with self.assertRaisesRegex(P.PublishError, "write token"):
            P.publish(plan, self.write_client(), P.LocalReader(self.repo))
        with patch.object(P, "CONTENT_LIMIT", 1):
            with self.assertRaisesRegex(P.PublishError, "MiB"):
                P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", tip, "T", "")
        with patch.object(P, "MAX_CHAIN", 0):
            with self.assertRaisesRegex(P.PublishError, "more than 0 commits"):
                P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new", tip, "T", "")
        git(self.repo, "checkout", "-q", "-b", "side", self.base_sha)
        (self.repo / "b.txt").write_text("b\n")
        commit_all(self.repo, "Side")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "Merge", "side")
        with self.assertRaisesRegex(P.PublishError, "merge"):
            P.prepare_local(self.read, P.LocalReader(self.repo), "main", "new",
                            git(self.repo, "rev-parse", "HEAD"), "T", "")
        self.assertEqual(self.server.writes(), [])

    def test_tree_mismatch_stops_before_the_pull_request(self):
        _, second = self.local_commits()
        plan = P.prepare_local(self.read, P.LocalReader(self.repo), "main", "studio/x", second, "T", "")
        self.server.tamper = "content"
        with self.assertRaisesRegex(P.PartialPublish, "tree differs") as caught:
            P.publish(plan, self.write_client(), P.LocalReader(self.repo))
        self.assertTrue(caught.exception.result.branch_created)
        self.assertEqual(len(caught.exception.result.commits), 1)
        self.assertEqual(self.server.pulls, [])

    def test_stale_or_failed_local_publish(self):
        _, second = self.local_commits()
        plan = P.prepare_local(self.read, P.LocalReader(self.repo), "main", "studio/x", second, "T", "")
        self.server_branch("studio/x", {"z.txt": "z\n"})
        with self.assertRaisesRegex(P.PublishError, "now exists"):
            P.publish(plan, self.write_client(), P.LocalReader(self.repo))
        self.assertEqual(self.server.writes(), [])
        plan = P.prepare_local(self.read, P.LocalReader(self.repo), "main", "studio/y", second, "T", "")
        self.server.fail["POST contents"] = http_error(BASE, 403)
        with self.assertRaisesRegex(P.PublishError, "write access") as caught:
            P.publish(plan, self.write_client(), P.LocalReader(self.repo))
        self.assertNotIsInstance(caught.exception, P.PartialPublish)
        self.server.fail["POST contents"] = urllib.error.URLError(TimeoutError())
        with self.assertRaisesRegex(P.PartialPublish, "may or may not have created"):
            P.publish(plan, self.write_client(), P.LocalReader(self.repo))
        del self.server.fail["POST contents"]
        self.server.fail["POST pulls"] = http_error(BASE, 422)
        with self.assertRaisesRegex(P.PartialPublish, "was published; create the pull request") as caught:
            P.publish(plan, self.write_client(), P.LocalReader(self.repo))
        self.assertEqual(len(caught.exception.result.commits), 2)
        self.assertIn("studio/y", self.server.heads())


@unittest.skipIf(PublishDialog is None, "PySide6 is not installed")
class DialogTests(Fixture):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def dialog(self, **extra):
        opened = []
        dialog = PublishDialog(None, self.config, READ, self.repo, self.server, background=False,
                               open_url=opened.append, clipboard=opened.append, **extra)
        self.addCleanup(dialog.deleteLater)
        return dialog, opened

    def test_nothing_is_sent_before_load(self):
        dialog, _ = self.dialog()
        self.assertEqual(self.server.requests, [])
        self.assertFalse(dialog.create_button.isEnabled())
        self.assertFalse(dialog.token.isEnabled())
        self.assertEqual(dialog.token.echoMode(), W.QLineEdit.Password)

    def test_remote_flow_with_review_and_single_use_token(self):
        head = self.server_branch("feature/x", {"a.txt": "a\n"}, "Add a")
        dialog, opened = self.dialog()
        records = []
        dialog.published.connect(records.append)
        self.assertTrue(dialog.load())
        self.assertEqual(dialog.base_box.currentData(), "main")
        dialog.head_box.setCurrentIndex(dialog.head_box.findData("feature/x"))
        dialog.title.setText("Add a")
        dialog.body.setPlainText("Adds a.")
        self.assertTrue(dialog.prepare())
        self.assertIn(head, dialog.review.toPlainText())
        self.assertTrue(dialog.token.isEnabled())
        self.assertFalse(dialog.create_button.isEnabled())
        dialog.token.setText(WRITE)
        self.assertTrue(dialog.create_button.isEnabled())

        dialog.title.setText("Add a!")                   # editing after review discards plan and token
        self.assertIsNone(dialog.plan)
        self.assertEqual(dialog.token.text(), "")
        self.assertFalse(dialog.create_button.isEnabled())
        self.assertFalse(dialog.create())
        self.assertEqual(self.server.writes(), [])

        dialog.prepare()
        dialog.review.setPlainText(dialog.review.toPlainText() + "x")  # text on screen must be the plan's
        dialog.token.setText(WRITE)
        self.assertFalse(dialog.create())
        self.assertEqual(self.server.writes(), [])

        dialog.prepare()
        dialog.token.setText(WRITE)
        self.assertTrue(dialog.create())
        self.assertEqual(dialog.token.text(), "")
        self.assertEqual(len(self.server.pulls), 1)
        self.assertEqual(self.server.pulls[0]["title"], "Add a!")
        self.assertEqual(records[0]["url"], f"{BASE}/team/app/pulls/1")
        self.assertIn("pulls/1", dialog.message.text())
        dialog.open_button.click()
        self.assertEqual(opened, [f"{BASE}/team/app/pulls/1"])
        reads = [r for r in self.server.requests if r.get_method() == "GET"]
        self.assertTrue(any(r.get_header("Authorization") == f"token {READ}" for r in reads))
        self.assertTrue(all(r.get_header("Authorization") == f"token {WRITE}" for r in self.server.writes()))

    def test_local_flow(self):
        _, second = self.local_commits()
        dialog, _ = self.dialog()
        dialog.local_radio.click()
        self.assertEqual(dialog.create_button.text(), "Publish and create pull request")
        dialog.load()
        self.assertEqual(dialog.commit_box.currentData(), second)
        dialog.new_branch.setText("studio/docs")
        dialog.title.setText("Move docs")
        dialog.prepare()
        self.assertIn("Local commits to publish: 2", dialog.review.toPlainText())
        dialog.token.setText(WRITE)
        self.assertTrue(dialog.create())
        self.assertIn("studio/docs", self.server.heads())
        self.assertEqual(self.server.pulls[0]["head"], "studio/docs")
        self.assertEqual(dialog.result["local_commits"][-1], second)

    def test_errors_are_shown_and_close_clears_the_token(self):
        self.server_branch("feature/x", {"a.txt": "a\n"})
        dialog, _ = self.dialog()
        dialog.load()
        dialog.head_box.setCurrentIndex(dialog.head_box.findData("feature/x"))
        dialog.title.setText("T")
        dialog.prepare()
        self.server.fail["POST pulls"] = http_error(BASE, 403)
        dialog.token.setText(WRITE)
        dialog.create()
        self.assertIn("write access", dialog.message.text())
        self.assertEqual(dialog.message.objectName(), "studioError")
        self.assertIsNone(dialog.plan)
        dialog.prepare()
        dialog.token.setText(WRITE)
        dialog.reject()
        self.assertEqual(dialog.token.text(), "")

    def test_panel_button_opens_dialog_only_after_load(self):
        panel = ForgejoPanel(opener=self.server, repo=self.repo, background=False)
        self.addCleanup(panel.deleteLater)
        self.assertFalse(panel.publish_button.isEnabled())
        self.assertIsNone(panel.publish_dialog())
        panel.address.setText(BASE)
        panel.repository.setText("team/app")
        with patch.object(F.Client, "list_page",
                          return_value=F.Page("issues", "open", 1, [], False, 0)):
            panel.load()
        self.assertTrue(panel.publish_button.isEnabled())
        dialog = panel.publish_dialog()
        self.addCleanup(dialog.deleteLater)
        self.assertEqual((dialog.config, dialog.repo), (panel.config, panel.repo))
        created = []
        panel.pull_request_created.connect(created.append)
        self.server_branch("feature/x", {"a.txt": "a\n"})
        dialog.load()
        dialog.head_box.setCurrentIndex(dialog.head_box.findData("feature/x"))
        dialog.title.setText("T")
        dialog.prepare()
        dialog.token.setText(WRITE)
        dialog.create()
        self.assertEqual(created[0]["number"], 1)
        self.assertIn("Created pull request !1", panel.message.text())
        panel.repository.setText("team/other")
        self.assertFalse(panel.publish_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
