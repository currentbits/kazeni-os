"""Forgejo connector tests. Standard library only; network use is a loopback fake."""
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import threading
import unittest

from kazeni import forgejo

SECRET = b"s3cret-webhook-key-0123456789"
REPO = "kazeni/desktop"
SHA = "a" * 39 + "1"
DELIVERY = "f6266f16-1bf3-46a5-9ea4-602e06ead473"
TOKEN = "tok_0123456789abcdef"


def sign(body, secret=SECRET):
    return hmac.new(secret, body, hashlib.sha256).hexdigest()


def push_body(**changes):
    data = {"ref": "refs/heads/main", "before": "b" * 40, "after": SHA,
            "repository": {"full_name": REPO}}
    data.update(changes)
    return json.dumps(data).encode()


def pr_body(action="synchronized", head_repo=REPO, base_repo=REPO, sha=SHA):
    return json.dumps({
        "action": action, "number": 7, "repository": {"full_name": REPO},
        "pull_request": {"number": 7, "head": {"sha": sha, "repo": {"full_name": head_repo}},
                         "base": {"sha": "c" * 40, "repo": {"full_name": base_repo}}},
    }).encode()


def headers(body, event="push", **extra):
    out = {"Content-Type": "application/json", "X-Forgejo-Event": event,
           "X-Gitea-Event": event, "X-Forgejo-Delivery": DELIVERY,
           "X-Forgejo-Signature": sign(body), "X-Gitea-Signature": sign(body)}
    out.update(extra)
    return out


def event(**changes):
    data = {"event": "push", "commit": SHA, "delivery": DELIVERY, "repository": REPO}
    data.update(changes)
    return data


class VerifyTest(unittest.TestCase):
    def test_push(self):
        body = push_body()
        self.assertEqual(forgejo.verify(body, headers(body), SECRET, REPO), {
            "event": "push", "commit": SHA, "delivery": DELIVERY, "repository": REPO,
            "ref": "refs/heads/main", "fork": False})

    def test_sha256_object_format_and_header_case(self):
        sha = "d" * 64
        body = push_body(after=sha)
        lower = {k.lower(): v for k, v in headers(body).items()}
        self.assertEqual(forgejo.verify(body, lower, SECRET, REPO)["commit"], sha)

    def test_pull_request(self):
        for action in forgejo.PR_ACTIONS:
            body = pr_body(action)
            got = forgejo.verify(body, headers(body, "pull_request"), SECRET, REPO)
            self.assertEqual((got["event"], got["commit"], got["ref"], got["fork"]),
                             ("pull_request", SHA, "refs/pull/7/head", False))

    def test_fork_pull_request_is_marked(self):
        body = pr_body(head_repo="mallory/desktop")
        self.assertTrue(forgejo.verify(body, headers(body, "pull_request"), SECRET, REPO)["fork"])
        body = pr_body(head_repo=None)
        self.assertTrue(forgejo.verify(body, headers(body, "pull_request"), SECRET, REPO)["fork"])

    def test_signature_is_over_exact_bytes(self):
        body = push_body()
        h = headers(body)
        for tampered in (body + b" ", body.replace(b"main", b"mair"), b" " + body):
            with self.assertRaisesRegex(ValueError, "signature"):
                forgejo.verify(tampered, h, SECRET, REPO)
        with self.assertRaisesRegex(ValueError, "signature"):
            forgejo.verify(body, h, SECRET + b"x", REPO)

    def test_bad_signatures(self):
        body = push_body()
        for value in ("", "sha256=" + sign(body), sign(body)[:-1], "z" * 64, "é" * 64):
            h = headers(body, **{"X-Forgejo-Signature": value})
            with self.assertRaises(ValueError):
                forgejo.verify(body, h, SECRET, REPO)
        h = headers(body)
        del h["X-Forgejo-Signature"], h["X-Gitea-Signature"]
        with self.assertRaisesRegex(ValueError, "missing"):
            forgejo.verify(body, h, SECRET, REPO)
        # One valid copy does not excuse a forged second copy.
        h = headers(body, **{"X-Gitea-Signature": "0" * 64})
        with self.assertRaises(ValueError):
            forgejo.verify(body, h, SECRET, REPO)
        # A GitHub-style header alone is not accepted.
        h = {"X-Hub-Signature-256": "sha256=" + sign(body), "X-Forgejo-Event": "push",
             "X-Forgejo-Delivery": DELIVERY}
        with self.assertRaisesRegex(ValueError, "missing"):
            forgejo.verify(body, h, SECRET, REPO)

    def test_errors_do_not_leak_secret_or_signature(self):
        body = push_body(repository={"full_name": "other/repo"})
        try:
            forgejo.verify(body, headers(body), SECRET, REPO)
        except ValueError as error:
            text = repr(error)
        self.assertNotIn(SECRET.decode(), text)
        self.assertNotIn(sign(body), text)
        self.assertNotIn("other/repo", text)

    def test_weak_secret_and_bad_inputs(self):
        body = push_body()
        with self.assertRaisesRegex(ValueError, "secret"):
            forgejo.verify(body, headers(body, **{"X-Forgejo-Signature": sign(body, b"short"),
                                                  "X-Gitea-Signature": sign(body, b"short")}),
                           b"short", REPO)
        with self.assertRaises(ValueError):
            forgejo.verify(body.decode(), headers(body), SECRET, REPO)
        with self.assertRaises(ValueError):
            forgejo.verify(body, headers(body), SECRET.decode(), REPO)
        for repo in ("desktop", "a/b/c", "../x", "", None):
            with self.assertRaises(ValueError):
                forgejo.verify(body, headers(body), SECRET, repo)
        with self.assertRaisesRegex(ValueError, "too large"):
            forgejo.verify(b" " * (forgejo.MAX_BODY + 1), {}, SECRET, REPO)

    def test_repository_allowlist(self):
        body = push_body(repository={"full_name": "kazeni/other"})
        with self.assertRaisesRegex(ValueError, "allowlisted"):
            forgejo.verify(body, headers(body), SECRET, REPO)
        body = push_body(repository={"full_name": "Kazeni/Desktop"})
        self.assertEqual(forgejo.verify(body, headers(body), SECRET, REPO)["repository"], REPO)
        body = pr_body(base_repo="kazeni/other")
        with self.assertRaisesRegex(ValueError, "base"):
            forgejo.verify(body, headers(body, "pull_request"), SECRET, REPO)

    def test_header_consistency(self):
        body = push_body()
        with self.assertRaisesRegex(ValueError, "disagree"):
            forgejo.verify(body, headers(body, **{"X-Gitea-Event": "pull_request"}), SECRET, REPO)
        with self.assertRaisesRegex(ValueError, "repeated"):
            forgejo.verify(body, headers(body, **{"X-Forgejo-Event": ["push", "push"]}), SECRET, REPO)
        h = headers(body)
        h["x-forgejo-delivery"] = "11111111-1111-4111-8111-111111111111"
        with self.assertRaisesRegex(ValueError, "conflicting"):
            forgejo.verify(body, h, SECRET, REPO)
        for delivery in ("", "not-a-uuid", "../../etc/passwd", DELIVERY + "0"):
            with self.assertRaisesRegex(ValueError, "delivery"):
                forgejo.verify(body, headers(body, **{"X-Forgejo-Delivery": delivery}), SECRET, REPO)
        with self.assertRaisesRegex(ValueError, "content type"):
            forgejo.verify(body, headers(body, **{"Content-Type": "application/x-www-form-urlencoded"}),
                           SECRET, REPO)
        with self.assertRaises(ValueError):
            forgejo.verify(body, "not a dict", SECRET, REPO)
        h = headers(body)
        del h["X-Forgejo-Event"], h["X-Gitea-Event"]
        with self.assertRaisesRegex(ValueError, "Event"):
            forgejo.verify(body, h, SECRET, REPO)

    def test_payload_validation(self):
        cases = [b"[]", b"not json", b'{"a": 1, "a": 2}', b'{"x": NaN}', b"\xff\xfe",
                 push_body(after="A" * 40), push_body(after="abc"), push_body(after=None)]
        for body in cases:
            with self.assertRaises(ValueError) as caught:
                forgejo.verify(body, headers(body), SECRET, REPO)
            self.assertNotIsInstance(caught.exception, forgejo.Ignored)
        body = pr_body(sha="e" * 12)
        with self.assertRaisesRegex(ValueError, "commit"):
            forgejo.verify(body, headers(body, "pull_request"), SECRET, REPO)

    def test_ignored_events(self):
        cases = [(push_body(ref="refs/tags/v1"), "push"),
                 (push_body(after="0" * 40), "push"),
                 (pr_body("closed"), "pull_request"),
                 (pr_body("label_updated"), "pull_request"),
                 (push_body(), "ping"), (push_body(), "issues"), (push_body(), "delete")]
        for body, kind in cases:
            with self.assertRaises(forgejo.Ignored):
                forgejo.verify(body, headers(body, kind), SECRET, REPO)

    def test_ignored_only_after_authentication(self):
        body = pr_body("closed")
        with self.assertRaises(ValueError) as caught:
            forgejo.verify(body, headers(body, "pull_request", **{"X-Forgejo-Signature": "0" * 64}),
                           SECRET, REPO)
        self.assertNotIsInstance(caught.exception, forgejo.Ignored)


class ClaimTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.chmod(self.root, 0o700)
        self.dir = self.root / "deliveries"

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_claim_wins(self):
        self.assertTrue(forgejo.claim(self.dir, event()))
        self.assertFalse(forgejo.claim(self.dir, event()))
        self.assertFalse(forgejo.claim(self.dir, event(commit="f" * 40)))
        self.assertTrue(forgejo.claim(self.dir, event(delivery="11111111-1111-4111-8111-111111111111")))
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        files = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(files, ["11111111-1111-4111-8111-111111111111.json", DELIVERY + ".json"])
        record = self.dir / (DELIVERY + ".json")
        self.assertEqual(stat.S_IMODE(record.stat().st_mode), 0o600)
        data = json.loads(record.read_text())
        self.assertEqual(data["commit"], SHA)
        self.assertIn("claimed_at", data)

    def test_extra_event_fields_are_not_persisted(self):
        forgejo.claim(self.dir, event(ref="refs/heads/main", fork=False, junk="x"))
        data = json.loads((self.dir / (DELIVERY + ".json")).read_text())
        self.assertEqual(set(data), {"event", "commit", "delivery", "repository", "claimed_at"})

    def test_concurrent_claims(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(forgejo.claim(self.dir, event())))
                   for _ in range(16)]
        self.dir.mkdir(mode=0o700)
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count(True), 1)
        self.assertEqual([p.name for p in self.dir.iterdir()], [DELIVERY + ".json"])

    def test_rejects_shared_or_linked_directory(self):
        self.dir.mkdir(mode=0o755)
        os.chmod(self.dir, 0o755)
        with self.assertRaises(PermissionError):
            forgejo.claim(self.dir, event())
        link = self.root / "link"
        private = self.root / "private"
        private.mkdir(mode=0o700)
        link.symlink_to(private)
        with self.assertRaises(OSError):
            forgejo.claim(link, event())
        with self.assertRaises(OSError):
            forgejo.claim(self.root / "missing" / "deliveries", event())

    def test_rejects_invalid_event(self):
        for bad in (event(delivery="../escape"), event(commit="0" * 40), event(event="tag"),
                    event(repository="x"), "nope"):
            with self.assertRaises(ValueError):
                forgejo.claim(self.dir, bad)


class ReadDeliveryTest(unittest.TestCase):
    def test_reads_relay_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = push_body()
            (Path(tmp) / "h.json").write_text(json.dumps(headers(body)))
            (Path(tmp) / "b").write_bytes(body)
            got_body, got_headers = forgejo.read_delivery(Path(tmp) / "h.json", Path(tmp) / "b")
            self.assertEqual(forgejo.verify(got_body, got_headers, SECRET, REPO)["commit"], SHA)
            (Path(tmp) / "h.json").write_text("[1]")
            with self.assertRaises(ValueError):
                forgejo.read_delivery(Path(tmp) / "h.json", Path(tmp) / "b")
            (Path(tmp) / "h.json").write_text("{" + " " * forgejo.MAX_HEADERS + "}")
            with self.assertRaisesRegex(ValueError, "too large"):
                forgejo.read_delivery(Path(tmp) / "h.json", Path(tmp) / "b")
            with self.assertRaises(OSError):
                forgejo.read_delivery(Path(tmp) / "missing", Path(tmp) / "b")


class FakeForgejo(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        length = int(self.headers.get("Content-Length", 0))
        server.requests.append((self.path, dict(self.headers), self.rfile.read(length)))
        if self.path.startswith("/redirect"):
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{server.server_port}/stolen")
            self.end_headers()
            return
        code = server.reply
        text = f"internal detail SERVERSECRET echo {self.headers.get('Authorization')}".encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)


class PostStatusTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeForgejo)
        self.server.requests = []
        self.server.reply = 201
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_posts_status(self):
        for state in forgejo.STATES:
            self.assertEqual(forgejo.post_status(self.base, TOKEN, event(), state, "Tests\npassed"), 201)
        path, sent, body = self.server.requests[-1]
        self.assertEqual(path, f"/api/v1/repos/kazeni/desktop/statuses/{SHA}")
        self.assertEqual(sent["Authorization"], "token " + TOKEN)
        self.assertEqual(json.loads(body), {"state": "error", "context": "kazeni-ci",
                                            "description": "Tests passed"})

    def test_subpath_and_target_url(self):
        forgejo.post_status(self.base + "/forge/", TOKEN, event(), "pending", "x" * 500,
                            target_url="https://ci.example/runs/1")
        path, _, body = self.server.requests[-1]
        self.assertTrue(path.startswith("/forge/api/v1/repos/"))
        data = json.loads(body)
        self.assertEqual(len(data["description"]), forgejo.MAX_DESCRIPTION)
        self.assertEqual(data["target_url"], "https://ci.example/runs/1")

    def test_server_error_is_sanitized(self):
        self.server.reply = 500
        with self.assertRaises(OSError) as caught:
            forgejo.post_status(self.base, TOKEN, event(), "success", "ok")
        text = repr(caught.exception) + str(caught.exception.__cause__) + str(caught.exception.__context__)
        self.assertIn("HTTP 500", str(caught.exception))
        self.assertNotIn("SERVERSECRET", text)
        self.assertNotIn(TOKEN, text)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_redirect_is_not_followed(self):
        with self.assertRaisesRegex(OSError, "HTTP 307"):
            forgejo.post_status(self.base + "/redirect", TOKEN, event(), "success", "ok")
        self.assertEqual([p for p, _, _ in self.server.requests if p == "/stolen"], [])

    def test_connection_failure_is_oserror(self):
        port = self.server.server_port
        self.tearDown()
        with self.assertRaisesRegex(OSError, "failed") as caught:
            forgejo.post_status(f"http://127.0.0.1:{port}", TOKEN, event(), "success", "ok")
        self.assertNotIn(TOKEN, str(caught.exception))
        self.setUp()

    def test_rejects_untrusted_urls_without_network(self):
        for url in ("http://forge.example", "http://localhost:3000", "ftp://127.0.0.1",
                    "https://user:pw@forge.example", "https://forge.example/?x=1",
                    "https://forge.example/#f", "https://", "file:///etc/passwd",
                    "https://forge.example:99999", "https://forge.example\n/x", 5):
            with self.assertRaises(ValueError):
                forgejo.post_status(url, TOKEN, event(), "success", "ok")
        self.assertEqual(self.server.requests, [])

    def test_rejects_bad_inputs(self):
        cases = [(TOKEN, event(), "warning", "ok"), ("", event(), "success", "ok"),
                 ("tok en", event(), "success", "ok"), ("t\n", event(), "success", "ok"),
                 (TOKEN, event(commit="abc"), "success", "ok"),
                 (TOKEN, event(), "success", None), (TOKEN, event(), "success", "leak " + TOKEN)]
        for token, ev, state, description in cases:
            with self.assertRaises(ValueError):
                forgejo.post_status(self.base, token, ev, state, description)
        with self.assertRaises(ValueError):
            forgejo.post_status(self.base, TOKEN, event(), "success", "ok", target_url="javascript:x")
        with self.assertRaises(ValueError):
            forgejo.post_status(self.base, TOKEN, event(), "success", "ok", context="a b")
        self.assertEqual(self.server.requests, [])

    def test_ipv6_loopback(self):
        class IPv6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6

        try:
            server = IPv6Server(("::1", 0), FakeForgejo)
        except OSError:
            self.skipTest("no IPv6 loopback")
        server.requests, server.reply = [], 201
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            forgejo.post_status(f"http://[::1]:{server.server_port}", TOKEN, event(), "success", "ok")
            self.assertEqual(len(server.requests), 1)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
