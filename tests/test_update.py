"""The package source, its keys, the migrations and the guest image, without an installed system."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import gzip
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import guest_iso

ROOT = Path(__file__).resolve().parents[1]
FINGERPRINT = "A" * 40


def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(ROOT / "desktop" / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


update, migrate = load("kazeni-update"), load("kazeni-migrate")


@contextmanager
def nothing():
    yield


class SweepTests(unittest.TestCase):
    def test_a_draft_or_a_link_does_not_stop_every_later_update(self):
        with tempfile.TemporaryDirectory() as temporary:
            state, other = Path(temporary, "state"), Path(temporary, "other")
            for folder in (state / ".source-abc", other):
                folder.mkdir(parents=True)
                (folder / "file").touch()
            draft, link = state / ".source-seen.json.tmp", state / ".source-link"
            draft.write_text("{")
            link.symlink_to(other)
            with patch.multiple(update, STATE=state, CACHE=state, GUEST_IMAGE=state / "image"):
                update.sweep()
            self.assertEqual(sorted(path.name for path in state.iterdir()), [".source-link", ".source-seen.json.tmp"])
            self.assertTrue((other / "file").exists())


class Temporary(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = io.StringIO()
        for redirect in (redirect_stdout(self.output), redirect_stderr(self.output)):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)


class SourceFile(Temporary):
    def setUp(self):
        super().setUp()
        (self.root / "pacman.conf").write_text("[options]\n[core]\nInclude = /etc/pacman.d/mirrorlist\n")
        patcher = patch.multiple(update, SOURCE=self.root / "kazeni.conf", PACMAN_CONF=self.root / "pacman.conf")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_image_has_no_source_by_default(self):
        self.assertIsNone(update.parse_source((ROOT / "packaging/source.conf").read_text()))
        self.assertIsNone(update.configured_source())

    def test_round_trip_and_one_include(self):
        for source in (update.Source("https://packages.example.org/kazeni", FINGERPRINT),
                       update.Source(f"file://{update.LOCAL}", FINGERPRINT),
                       update.Source("https://packages.example.org/kazeni", FINGERPRINT, listed=False), None):
            update.set_source(source)
            self.assertEqual(update.configured_source(), source)
        text = (self.root / "pacman.conf").read_text()
        self.assertEqual(text.count("Include = " + str(update.SOURCE)), 1)
        self.assertGreater(text.index(str(update.SOURCE)), text.index("[core]"))
        self.assertNotIn("[kazeni]", update.SOURCE.read_text())

    def test_bad_sources_are_refused(self):
        good = f"Server = https://example.org/x\nFingerprint = {FINGERPRINT}\n"
        update.parse_source(good)
        for text in (good.replace("https", "ftp"), good.replace("/x", "/x y"), good.replace("/x", "/$repo"),
                     good.replace("example.org/x", "example.org/x\nSigLevelX = Never"), good + good,
                     good.replace("A" * 40, "A" * 39), "Server = https://example.org\n", f"Fingerprint = {FINGERPRINT}\n",
                     good.replace("https://example.org/x", "file:///home/someone/repo"),
                     good + "Usage = All\n"):
            with self.subTest(text=text), self.assertRaises(update.UpdateError):
                update.parse_source(text)

    def test_signatures_are_required_for_the_package_list_of_kazeni(self):
        strict = "PackageRequired PackageTrustedOnly DatabaseRequired DatabaseTrustedOnly"
        arch = "PackageRequired PackageTrustedOnly DatabaseOptional DatabaseTrustedOnly"

        def check(repositories, kazeni):
            answers = {"--repo-list": repositories, "core": arch, "kazeni": kazeni}
            with patch.object(update, "output", side_effect=lambda *args: answers.get(args[2] if len(args) > 2 else args[1], arch)):
                update.check_package_signatures()
        check("core", "")
        with self.assertRaisesRegex(update.UpdateError, "do not agree"):
            check("core\nkazeni", strict)
        update.set_source(update.Source("https://example.org", FINGERPRINT))
        check("core\nkazeni", strict)
        with self.assertRaisesRegex(update.UpdateError, "kazeni must require"):
            check("core\nkazeni", arch)
        with self.assertRaisesRegex(update.UpdateError, "do not agree"):
            check("core", "")

    def test_a_list_may_not_be_older_than_the_last_one(self):
        source = update.Source("https://example.org", FINGERPRINT)
        with patch.object(update, "SEEN", self.root / "seen.json"):
            update.check_age(5, source)
            update.SEEN.write_text(json.dumps(dict(fingerprint=FINGERPRINT, signed=100)))
            update.check_age(100, source)
            with self.assertRaisesRegex(update.UpdateError, "older one was refused"):
                update.check_age(99, source)
            update.check_age(99, source._replace(fingerprint="B" * 40))
            for damaged in ("", "[]", "{}", '{"fingerprint": 1, "signed": 2}', json.dumps(dict(fingerprint=FINGERPRINT))):
                update.SEEN.write_text(damaged)
                update.check_age(1, source)
                self.assertIn("is damaged", self.output.getvalue())

    def offer(self, listed, installed="0.51.0-1"):
        source = update.Source("https://example.org", FINGERPRINT, listed=False)
        update.set_source(source)
        order = {"0.50.9-1": -1, "0.51.0-1": 0, "0.51.1-1": 1}

        def output(*args):
            return str(order[args[1]] - order[args[2]]) if args[0] == "vercmp" else f"kazeni {installed}"
        with (patch.object(update, "output", side_effect=output), patch.object(update, "signed_at", return_value=100),
              patch.object(update.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, listed)),
              patch.object(update, "SEEN", self.root / "seen.json")):
            return update.check_list(source, self.root)

    def test_an_older_or_incomplete_kazeni_is_refused(self):
        both = "kazeni kazeni {0}\nkazeni kazeni-desktop {0}"
        self.assertEqual(self.offer(both.format("0.51.1-1"))["kazeni"], "0.51.1-1")
        self.assertIn("[kazeni]", (self.root / "kazeni.conf").read_text())
        self.assertEqual(self.offer(both.format("0.51.0-1") + " [installed]")["kazeni"], "0.51.0-1")
        self.offer(both.format("0.51.0-1") + "\nkazeni quickshell 0.3.2-1.612011")
        with self.assertRaisesRegex(update.UpdateError, "offers Kazeni 0.50.9-1, but 0.51.0-1 is installed"):
            self.offer(both.format("0.50.9-1"))
        for listed in ("", "kazeni kazeni 0.51.1-1", "kazeni kazeni 0.51.1-1\nkazeni kazeni-desktop 0.51.0-1"):
            with self.subTest(listed=listed), self.assertRaisesRegex(update.UpdateError, "complete Kazeni"):
                self.offer(listed)
        with self.assertRaisesRegex(update.UpdateError, "contains glibc, which is not a package of Kazeni"):
            self.offer(both.format("0.51.1-1") + "\nkazeni glibc 99-1")

    def updating(self, **changes):
        """Run an update in which every contact with the system is replaced."""
        @contextmanager
        def lists():
            yield self.root / "lists"
        (self.root / "lists/sync").mkdir(parents=True, exist_ok=True)
        calls = []

        def note(name, result=None):
            def called(*args, **_):
                calls.append(name)
                if isinstance(answer := changes.get(name, result), BaseException):
                    raise answer
                return answer
            return called
        parts = dict(check_package_signatures=None, drop_bad_list=None, settle=False, check_list={}, pending_updates=([], []),
                     matching_quickshell=[], installed_package="0.51.0-1", create_checkpoint="entry.conf", install_lists=None,
                     fetch=b"", fetch_packages=None, offers={}, transact=True, finish=None)
        with patch.multiple(update, DB_LOCK=self.root / "db.lck", refreshed_lists=lists,
                            **{name: note(name, result) for name, result in parts.items()}):
            try:
                update.update("uuid")
            finally:
                self.calls = [name for name in calls if name in ("create_checkpoint", "install_lists", "transact", "finish")]

    def test_only_an_accepted_update_changes_anything(self):
        self.updating()
        self.assertEqual(self.calls, ["install_lists", "finish"])
        self.assertIn("Kazeni itself is not updated yet", self.output.getvalue())
        self.updating(pending_updates=(["linux"], []))
        self.assertEqual(self.calls, ["create_checkpoint", "install_lists", "transact", "finish"])
        with self.assertRaisesRegex(update.UpdateError, "No package was changed"):
            self.updating(pending_updates=(["linux"], []), transact=False)
        self.assertNotIn("finish", self.calls)
        with self.assertRaisesRegex(update.UpdateError, "Do not restart this computer.*\n.*choose entry.conf"):
            self.updating(pending_updates=(["linux"], []), transact=KeyboardInterrupt())
        self.updating(settle=True)
        self.assertEqual(self.calls, [])
        with self.assertRaisesRegex(update.UpdateError, "other Qt"):
            self.updating(pending_updates=(["linux"], []), matching_quickshell=update.UpdateError("other Qt"))
        self.assertEqual(self.calls, [])

    def test_arch_does_not_wait_for_the_source_of_kazeni(self):
        update.set_source(update.Source("https://example.org", FINGERPRINT, listed=False))
        # Any fault of the source, also one that nobody expected, and packages that do not arrive.
        kazeni = {"kazeni": "0.51.1-1", "kazeni-desktop": "0.51.1-1"}
        for fault in (dict(check_list=update.UpdateError("expired")), dict(fetch=ValueError("expired")),
                      dict(check_list=KeyError("expired")), dict(check_list=OSError("expired")),
                      dict(check_list=kazeni, fetch_packages=update.UpdateError("expired"))):
            with self.subTest(fault=fault), \
                    self.assertRaisesRegex(update.WithoutKazeni, "Kazeni itself was not updated.*expired"):
                self.updating(**fault, pending_updates=(["linux", "kazeni"], []))
            self.assertEqual(self.calls, ["create_checkpoint", "install_lists", "transact", "finish"])

    def test_packages_that_the_owner_holds_back_are_named(self):
        update.set_source(update.Source("https://example.org", FINGERPRINT))
        self.updating(check_list={"kazeni": "0.51.1-1", "kazeni-desktop": "0.51.1-1"}, pending_updates=([], ["kazeni"]))
        self.assertIn("holds back kazeni, so Kazeni 0.51.1-1 is not installed", self.output.getvalue())

    def quickshell(self, installed, arch, offered, qt, pending=("qt6-base",), strict=True):
        listed = {"qt6-base": [("extra", f"{qt}-1")], "quickshell": [("extra", arch), ("kazeni", offered)][:2 if offered else 1]}

        def compare(one, other):
            one, other = ([int(part) for part in item.replace("-", ".").split(".")] for item in (one, other))
            return (one > other) - (one < other)
        with (patch.object(update, "installed_packages", return_value={"quickshell": installed, "qt6-base": "6.12.1-2"}),
              patch.object(update, "compare", compare)):
            return update.matching_quickshell(listed, list(pending), strict)

    def test_quickshell_fits_the_qt_of_the_update(self):
        ours, newer = "0.3.2-1.612011", "0.3.2-1.613001"
        self.assertEqual(self.quickshell(ours, "0.3.2-1", None, "6.12.1"), [])
        self.assertEqual(self.quickshell(ours, "0.3.2-1", None, "6.12.2"), [])
        self.assertIn("made for Qt 6.12.1, and this update brings Qt 6.12.2", self.output.getvalue())
        with self.assertRaisesRegex(update.UpdateError, "was made for Qt 6.12.1"):
            self.quickshell(ours, "0.3.2-1", None, "6.13.0")
        # A repair cannot wait for a new Quickshell, because the system is only half updated.
        self.assertEqual(self.quickshell(ours, "0.3.2-1", None, "6.13.0", strict=False), [])
        self.assertIn("may not work until there is a new Quickshell", self.output.getvalue())
        self.assertEqual(self.quickshell(ours, "0.3.2-1", newer, "6.13.0"), ["kazeni/quickshell"])
        self.assertEqual(self.quickshell(ours, "0.3.2-2", None, "6.13.0", ("qt6-base", "quickshell")), [])
        self.assertEqual(self.quickshell(ours, "0.3.2-2", newer, "6.13.0", ("qt6-base", "quickshell")), [])
        self.assertEqual(self.quickshell(ours, "0.3.2-1", ours, "6.12.1", ()), [])

    def test_the_first_repository_of_pacman_decides_about_the_qt(self):
        listed = {"qt6-base": [("testing", "6.13.0-1"), ("extra", "6.12.1-1")], "quickshell": [("extra", "0.3.2-1")]}
        with (patch.object(update, "installed_packages", return_value={"quickshell": "0.3.2-1.612011", "qt6-base": "6.12.1-1"}),
              self.assertRaisesRegex(update.UpdateError, "Arch has Qt 6.13.0")):
            update.matching_quickshell(listed, ["qt6-base"])

    def test_a_server_can_neither_wait_for_ever_nor_write_to_the_terminal(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://[bad/x")
                    self.end_headers()
                elif self.path == "/words":
                    self.wfile.write(b"HTTP/1.0 404 \x1b[2J\x9b31mAll is well\r\n\r\n")
                else:
                    try:
                        for _ in range(100):
                            self.wfile.write(b"H")
                            time.sleep(0.05)
                    except OSError:
                        pass

            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started = time.monotonic()
        with patch.object(update, "FETCH_SECONDS", 1):
            for name, words in (("redirect", "could not be read"), ("words", "All is well"), ("slow", "within 1 seconds")):
                with self.subTest(name=name), self.assertRaisesRegex(update.UpdateError, words) as caught:
                    update.fetch(f"http://127.0.0.1:{server.server_port}/{name}")
                self.assertTrue(str(caught.exception).isprintable())
        self.assertLess(time.monotonic() - started, 4)

    def test_own_packages_are_always_fetched_again(self):
        names = ("kazeni-0.51.1-1-any.pkg.tar.zst", "kazeni-0.51.1-1-any.pkg.tar.zst.sig",
                 "kazeni-desktop-0.51.1-1-any.pkg.tar.zst.part")
        kept = ("kazeni-0.51.0-1-any.pkg.tar.zst", "kazeni-live-0.51.1-1-any.pkg.tar.zst", "linux-1-1-x86_64.pkg.tar.zst")
        for name in names + kept:
            (self.root / name).touch()
        with patch.object(update, "output", return_value=str(self.root)):
            update.forget_downloads({"kazeni": "0.51.1-1", "kazeni-desktop": "0.51.1-1"})
        self.assertEqual(sorted(path.name for path in self.root.glob("*.tar.*")), sorted(kept))


@unittest.skipUnless(shutil.which("gpg"), "Needs GnuPG")
class Keys(Temporary):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.keys = {}
        for name in ("good", "other"):
            home = Path(directory.name) / name
            home.mkdir(mode=0o700)
            cls.addClassCleanup(subprocess.run, ["gpgconf", "--homedir", home, "--kill", "all"])
            cls.gpg(home, "--passphrase", "", "--quick-generate-key", name, "ed25519", "sign", "1d")
            cls.keys[name] = (home, cls.gpg(home, "--armor", "--export"))

    @staticmethod
    def gpg(home, *args):
        return subprocess.run(["gpg", "--homedir", home, "--batch", "--yes", *args], check=True, capture_output=True).stdout

    def repository(self, key="good", signer=None):
        folder = self.root / "repository"
        folder.mkdir(exist_ok=True)
        (folder / "kazeni.asc").write_bytes(self.keys[key][1])
        for name in ("kazeni.db", "kazeni.files", "kazeni-1-1-any.pkg.tar.zst"):
            (folder / name).write_bytes(name.encode())
            self.gpg(self.keys[signer or key][0], "--detach-sign", folder / name)
        return folder

    def test_one_key_and_its_signature(self):
        folder = self.repository()
        with update.private_keyring(self.keys["good"][1]) as (home, fingerprint):
            self.assertRegex(fingerprint, "^[0-9A-F]{40}$")
            path = folder / "kazeni.db"
            self.assertGreater(update.signed_at(path, f"{path}.sig", home, fingerprint), 1_700_000_000)
            with self.assertRaisesRegex(update.UpdateError, "not signed by the key"):
                update.signed_at(path, f"{path}.sig", home, FINGERPRINT)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(update.UpdateError, "refused"):
                update.signed_at(path, f"{path}.sig", home, fingerprint)
            self.repository(signer="other")
            with self.assertRaisesRegex(update.UpdateError, "refused"):
                update.signed_at(path, f"{path}.sig", home, fingerprint)
        for key in (b"", b"junk", self.keys["good"][1] + self.keys["other"][1]):
            with self.assertRaisesRegex(update.UpdateError, "exactly one public key"):
                with update.private_keyring(key):
                    self.fail("accepted")

    def add(self, place, fingerprint):
        (self.root / "keyring").mkdir(mode=0o700, exist_ok=True)
        with (patch.multiple(update, STATE=self.root / "state", LOCAL=self.root / "state/source", SEEN=self.root / "state/seen",
                             KEY=self.root / "state/source.asc", KEYRING=self.root / "keyring",
                             SOURCE=self.root / "kazeni.conf", PACMAN_CONF=self.root / "pacman.conf", DATABASE=self.root),
              patch.object(update, "run") as run, patch.object(update.subprocess, "run", wraps=subprocess.run)):
            (self.root / "pacman.conf").touch()
            update.add_source(str(place), fingerprint)
            return [call.args for call in run.call_args_list], update.configured_source()

    def fingerprint(self, key="good"):
        with update.private_keyring(self.keys[key][1]) as (_, fingerprint):
            return fingerprint

    def test_a_directory_is_copied_after_the_fingerprint_was_confirmed(self):
        folder, fingerprint = self.repository(), self.fingerprint()
        with self.assertRaisesRegex(update.UpdateError, "fingerprint is different"):
            self.add(folder, FINGERPRINT)
        self.assertFalse((self.root / "state/source").exists())
        self.assertFalse((self.root / "kazeni.conf").exists())
        commands, source = self.add(folder, " ".join((fingerprint[:20].lower(), fingerprint[20:])))
        self.assertEqual([command[:2] for command in commands], [("pacman-key", "--add"), ("pacman-key", "--lsign-key")])
        self.assertEqual(source.fingerprint, fingerprint)
        self.assertEqual((self.root / "state/source/kazeni.db").read_bytes(), b"kazeni.db")
        # A newer version from the same key needs no second question.
        self.assertEqual(self.add(folder, None)[0], [])
        self.assertEqual(sorted(path.name for path in (self.root / "state").iterdir()), ["source", "source.asc"])
        # Pacman refuses all work while a list is missing, so it learns about the source with the first accepted list.
        self.assertFalse(source.listed)

    def test_new_signing_keys_and_revocations_arrive_with_the_source(self):
        home = self.root / "owner"
        home.mkdir(mode=0o700)
        self.addCleanup(subprocess.run, ["gpgconf", "--homedir", home, "--kill", "all"])

        def owner(*args, **options):
            return subprocess.run(["gpg", "--homedir", home, "--batch", "--yes", "--no-tty", "--pinentry-mode", "loopback",
                                   "--passphrase", "", *args], check=True, capture_output=True, **options).stdout

        def publish():
            self.keys["owner"] = (home, owner("--armor", "--export-options", "export-minimal", "--export"))
        self.addCleanup(self.keys.pop, "owner", None)
        owner("--quick-generate-key", "owner", "ed25519", "sign", "1d")
        publish()
        fingerprint = self.fingerprint("owner")
        self.add(self.repository("owner"), fingerprint)
        owner("--quick-add-key", fingerprint, "ed25519", "sign", "1d")
        publish()
        folder = self.repository("owner")  # GnuPG signs with the newest key.
        self.assertEqual([command[1] for command in self.add(folder, None)[0]], ["--add", "--lsign-key"])
        subprocess.run(["gpg", "--homedir", home, "--no-tty", "--pinentry-mode", "loopback", "--passphrase", "", "--command-fd", "0",
                        "--edit-key", fingerprint], input=b"key 1\nrevkey\ny\n1\n\ny\nsave\n", check=True, capture_output=True)
        (folder / "kazeni.asc").write_bytes(owner("--armor", "--export"))
        with self.assertRaisesRegex(update.UpdateError, "a key that its owner revoked"):
            self.add(folder, None)
        # The revocation stays, even if someone publishes the old key again.
        (folder / "kazeni.asc").write_bytes(self.keys["owner"][1])
        with self.assertRaisesRegex(update.UpdateError, "a key that its owner revoked"):
            self.add(folder, None)

    def test_only_a_guest_image_may_outlive_its_key(self):
        home = self.root / "short"
        home.mkdir(mode=0o700)
        self.addCleanup(subprocess.run, ["gpgconf", "--homedir", home, "--kill", "all"])
        self.gpg(home, "--passphrase", "", "--quick-generate-key", "short", "ed25519", "sign", "seconds=2")
        path = self.root / "SHA256SUMS"
        path.write_text("sums")
        self.gpg(home, "--detach-sign", path)
        time.sleep(3)
        with update.private_keyring(self.gpg(home, "--armor", "--export")) as (keyring, fingerprint):
            self.assertGreater(update.signed_at(path, f"{path}.sig", keyring, fingerprint, expired=True), 1_700_000_000)
            with self.assertRaisesRegex(update.UpdateError, r"expired on \d+ \w+ 20\d\d"):
                update.signed_at(path, f"{path}.sig", keyring, fingerprint)
            with self.assertRaisesRegex(update.UpdateError, "expired on"):
                update.check_key(keyring, fingerprint)
            path.write_text("other")
            with self.assertRaisesRegex(update.UpdateError, "not signed by the key"):
                update.signed_at(path, f"{path}.sig", keyring, fingerprint, expired=True)

    def test_a_source_is_forgotten_only_after_its_key(self):
        source = update.Source("https://example.org", self.fingerprint())
        keyring, seen = self.root / "keyring", self.root / "seen"
        keyring.mkdir(mode=0o700)
        (self.root / "sync").mkdir()
        subprocess.run(["gpg", "--homedir", keyring, "--batch", "--no-autostart", "--import"], input=self.keys["good"][1],
                       check=True, capture_output=True)
        seen.touch()
        with (patch.multiple(update, KEYRING=keyring, SEEN=seen, KEY=self.root / "key", DATABASE=self.root),
              tempfile.TemporaryDirectory() as programs, patch.dict(os.environ, PATH=f"{programs}:{os.environ['PATH']}")):
            program = Path(programs) / "pacman-key"
            program.write_text("#!/bin/sh\nexit 1\n")
            program.chmod(0o755)
            with self.assertRaisesRegex(update.UpdateError, "still trusts the key"):
                update.forget(source)
            self.assertTrue(seen.exists())
            program.write_text(f'#!/bin/sh\nexec gpg --homedir {keyring} --batch --yes --no-autostart --delete-keys "$2"\n')
            update.forget(source)
            self.assertFalse(seen.exists())
            update.forget(source)  # Repeats an interrupted removal.

    def test_directories_with_other_contents_are_refused(self):
        fingerprint = self.fingerprint()
        with self.assertRaisesRegex(update.UpdateError, "refused"):
            self.add(self.repository(signer="other"), fingerprint)
        folder = self.repository()
        (folder / "kazeni.db").unlink()
        with self.assertRaisesRegex(update.UpdateError, "not a package source"):
            self.add(folder, fingerprint)
        (folder / "kazeni.db").symlink_to("/etc/passwd")
        with self.assertRaises(OSError):
            self.add(folder, fingerprint)
        for place in ("ftp://example.org", "https://example.org/a b", str(self.root / "missing")):
            with self.assertRaisesRegex(update.UpdateError, "Name a directory"):
                self.add(place, fingerprint)

    def test_the_source_of_an_image_must_match_its_key(self):
        path = self.root / "source.conf"
        text = f"Server = https://example.org/kazeni\nFingerprint = {self.fingerprint()}\n"
        path.write_text(text + self.keys["good"][1].decode())
        update.builtin_source(path)
        path.write_text(text + self.keys["other"][1].decode())
        with self.assertRaisesRegex(update.UpdateError, "The key has the fingerprint"):
            update.builtin_source(path)
        path.write_text(text)
        with self.assertRaisesRegex(update.UpdateError, "public key"):
            update.builtin_source(path)

    def test_replace_the_guest_image(self):
        folder, target = self.root / "out", self.root / "installed"
        folder.mkdir()
        target.mkdir()
        iso = guest_iso.write(folder / "kazeni-0.51.0-x86_64.iso")
        (target / "guest.iso").write_bytes(b"old")

        def sign(key="good"):
            sums = subprocess.run(["sha256sum", iso.name], cwd=folder, capture_output=True, check=True).stdout
            (folder / "SHA256SUMS").write_bytes(sums)
            (folder / "build-key.asc").write_bytes(self.keys["good"][1])
            self.gpg(self.keys[key][0], "--detach-sign", folder / "SHA256SUMS")

        def replace(fingerprint=self.fingerprint()):
            from kazeni import guest_image
            with patch.multiple(update, GUEST_IMAGE=target / "guest.iso", image_tools=lambda: guest_image), \
                    patch.object(update.shutil, "disk_usage") as usage:
                usage.return_value.free = 1 << 40
                update.replace_image(iso, fingerprint)
        sign("other")
        with self.assertRaisesRegex(update.UpdateError, "refused"):
            replace()
        sign()
        with self.assertRaisesRegex(update.UpdateError, "fingerprint is different"):
            replace(FINGERPRINT)
        guest_iso.write(iso, "KAZENI 0.51.0, GUEST PROTOCOL 1", "2027010100000000")
        with self.assertRaisesRegex(update.UpdateError, "does not match its checksum"):
            replace()
        guest_iso.write(iso, "KAZENI 9.0.0, GUEST PROTOCOL 99")
        sign()
        with self.assertRaisesRegex(ValueError, "newer than these tools"):
            replace()
        self.assertEqual((target / "guest.iso").read_bytes(), b"old")
        guest_iso.write(iso)
        sign()
        replace()
        self.assertEqual((target / "guest.iso").read_bytes(), iso.read_bytes())
        self.assertEqual([path.name for path in target.iterdir()], ["guest.iso"])


class Transactions(Temporary):
    """The parts of a change of packages. scripts/update-container-test.py tries them with the real pacman."""

    def setUp(self):
        super().setUp()
        programs = self.root / "programs"
        programs.mkdir()
        self.programs = programs
        for item in (patch.dict(os.environ, PATH=f"{programs}:{os.environ['PATH']}"),
                     patch.multiple(update, DB_LOCK=self.root / "db.lck", UNFINISHED=self.root / "unfinished",
                                    ENTRIES=self.root / "entries", MODULES=self.root / "modules", DATABASE=self.root,
                                    PRESETS=self.root / "presets", HOOK_PRESET=self.root / "hook.preset",
                                    pacman_log=lambda: self.root / "pacman.log", RECORDS=self.root / "kept")):
            item.start()
            self.addCleanup(item.stop)

    def program(self, name, text):
        path = self.programs / name
        path.write_text(f"#!/bin/bash\n{text}\n")
        path.chmod(0o755)

    def test_failed_steps_are_read_from_the_words_of_pacman(self):
        self.program("pacman", """echo 'installing la...'
echo 'error: command failed to execute correctly' >&2
printf '(1/9) upgrading lb   [------]   0%%\\r(1/9) upgrading lb   [######] 100%%\\n'
echo '( 2/19) Updating linux initcpios...'
echo '==> ERROR: something'
printf '\\033[1;31merror: \\033[0mcommand terminated by signal 2: Interrupt\\n' >&2
echo '(3/9) Finishing the Kazeni update...'
echo 'error: command failed to execute correctly'
echo 'Interrupt signal received'""")
        self.assertEqual(update.run_pacman("-Su"), update.Outcome(0, ["installing la", "Updating linux initcpios"], False))
        self.program("pacman", "sleep 30 & echo '(1/1) Fine...'; exit 3")
        started = time.monotonic()
        self.assertEqual(update.run_pacman("-Su"), update.Outcome(3, [], False))
        self.assertLess(time.monotonic() - started, 10)  # It does not wait for a program that stays behind.
        for reason, expected in (("download library error", True), ("invalid or corrupted package (checksum)", True),
                                 ("conflicting files", False)):
            self.program("pacman", f"echo 'error: failed to commit transaction ({reason})'; exit 1")
            self.assertEqual(update.run_pacman("-Su").unavailable, expected)

    def test_only_unfinished_programs_count_as_damage(self):
        self.program("pacman-conf", "[[ $1 == NoExtract ]] && printf '%s\\n' 'usr/share/man/*' '!usr/share/man/keep*'; true")
        self.program("pacman", """cat <<END
warning: one: /usr/bin/one (No such file or directory)
warning: two: /usr/lib/two (Size mismatch)
warning: three: /usr/lib/three (SHA256 checksum mismatch)
warning: four: /usr/share/man/four (No such file or directory)
warning: five: /usr/share/man/keep/five (No such file or directory)
warning: six: /usr/lib/six (Modification time mismatch)
warning: six: /usr/lib/six (GID mismatch)
warning: seven: /etc/seven (Size mismatch)
backup file: eight: /etc/eight (Size mismatch)
END""")
        self.assertEqual(update.damaged_packages(["one"]), ["five", "one", "three", "two"])
        self.assertEqual(update.damaged_packages(["one"], missing=True), ["five", "one"])
        self.assertEqual(update.damaged_packages([]), [])

    def record(self, name, version="1-1", files=(), desc="x"):
        folder = self.root / "local" / f"{name}-{version}"
        folder.mkdir(parents=True)
        (folder / "desc").write_text(desc)
        (folder / "files").write_text("%FILES%\n" + "".join(f"{file}\n" for file in files) + "\n%BACKUP%\netc/x\tabc\n")
        return folder

    def boot(self, name="linux", version="7.1.0-arch1-1"):
        folder, boot = update.MODULES / version, self.root / "boot"
        folder.mkdir(parents=True)
        boot.mkdir(exist_ok=True)
        update.PRESETS.mkdir(exist_ok=True)
        for path in (folder / "vmlinuz", boot / f"vmlinuz-{name}"):
            path.write_text(name)
        (folder / "modules.dep").touch()
        (boot / f"initramfs-{name}.img").write_text(f"usr/lib/modules/{version}/kernel")
        update.HOOK_PRESET.write_text(f"ALL_kver='{boot}/vmlinuz-%PKGBASE%'\nPRESETS=('default')\n"
                                      f"default_image='{boot}/initramfs-%PKGBASE%.img'\n")
        (update.PRESETS / f"{name}.preset").write_text(update.HOOK_PRESET.read_text().replace("%PKGBASE%", name))
        self.record(name, files=["usr/", f"usr/lib/modules/{version}/vmlinuz"])
        self.program("lsinitcpio", 'cat "$2"')
        return folder, boot

    def test_every_kernel_its_modules_and_its_boot_image_belong_together(self):
        folder, boot = self.boot()
        self.boot("linux-lts", "6.18.1-1-lts")
        self.record("linux-headers", files=["usr/lib/modules/7.1.0-arch1-1/build/Makefile"])
        self.assertEqual(update.kernels(), {"linux": folder, "linux-lts": update.MODULES / "6.18.1-1-lts"})
        self.assertEqual(update.boot_problems(), {})
        (boot / "initramfs-linux-lts.img").unlink()
        self.assertEqual(update.boot_problems(), {"linux-lts": f"{boot}/initramfs-linux-lts.img is missing."})
        (update.PRESETS / "linux-lts.preset").unlink()
        self.assertIn("has no preset", update.boot_problems()["linux-lts"])
        (boot / "initramfs-linux.img").write_text("usr/lib/modules/7.0.9-arch1-1/kernel")
        self.assertIn("was not made for the installed kernel linux", update.boot_problems()["linux"])
        self.program("lsinitcpio", 'cat "$2"; exit 1')
        self.assertIn("damaged", update.boot_problems()["linux"])
        (boot / "vmlinuz-linux").write_text("older")
        self.assertIn("vmlinuz-linux is not the installed kernel linux", update.boot_problems()["linux"])
        (folder / "modules.dep").unlink()
        self.assertIn("not complete", update.boot_problems()["linux"])

    def test_a_preset_can_make_several_images(self):
        _, boot = self.boot()
        (update.PRESETS / "linux.preset").write_text(
            f"ALL_kver={boot}/vmlinuz-linux\nPRESETS=(default fallback)\ndefault_image={boot}/initramfs-linux.img\n"
            f"fallback_uki={boot}/fallback.efi\necho noise\n")
        self.assertEqual(update.boot_files("linux"), [(f"{boot}/vmlinuz-linux", f"{boot}/initramfs-linux.img", ""),
                                                      (f"{boot}/vmlinuz-linux", "", f"{boot}/fallback.efi")])
        self.assertIn("fallback.efi is missing", update.boot_problems()["linux"])

    def test_a_boot_image_is_made_as_the_hook_does_it(self):
        _, boot = self.boot()
        for path in (boot / "vmlinuz-linux", update.PRESETS / "linux.preset"):
            path.unlink()  # The hook removes both before pacman changes the first package.
        self.program("depmod", "exit 0")
        self.program("mkinitcpio", "exit 1")
        with patch.object(update.os, "fsync"):
            self.assertFalse(update.rebuild_boot("linux"))
        self.assertEqual(update.boot_problems(), {})
        self.assertEqual(sorted(path.name for path in boot.iterdir()), ["initramfs-linux.img", "vmlinuz-linux"])

    def test_no_checkpoint_without_the_kernel_of_kazeni(self):
        self.boot("linux-lts", "6.18.1-1-lts")
        with self.assertRaisesRegex(update.UpdateError, "package linux is not installed.*nothing was changed"):
            update.create_checkpoint("uuid")

    def test_the_lock_of_pacman(self):
        self.assertFalse(update.abandoned_lock())
        with update.DB_LOCK.open("x"), self.assertRaisesRegex(update.UpdateError, f"process {os.getpid()}, is changing"):
            update.abandoned_lock()
        self.assertTrue(update.abandoned_lock())
        with self.assertRaisesRegex(update.UpdateError, "Run sudo kazeni-update to repair it"), update.package_db_lock():
            self.fail("An abandoned lock was taken over")

    def test_only_the_owner_can_open_a_lock(self):
        path = self.root / "lock"
        path.touch(mode=0o644)
        with update.private_lock(path):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        (self.root / "link").symlink_to(path)
        with self.assertRaises(OSError):
            update.private_lock(self.root / "link")

    def log(self, *lines):
        with update.pacman_log().open("a") as log:
            log.write("".join(f"[2026-12-25T01:00:00+0000] {line}\n" for line in lines))

    def test_the_log_tells_what_pacman_did(self):
        self.assertEqual(update.log_since(0), (set(), set(), None))
        self.log("[PACMAN] Running 'pacman -Syu'", "[ALPM] transaction started", "[ALPM] installed old (1-1)",
                 "[ALPM] transaction completed")
        start = update.log_end()
        self.log("[PACMAN] Running 'pacman -Su'")
        self.assertEqual(update.last_run(), 0)  # The new run has not changed anything yet.
        self.assertEqual(update.log_since(start), (set(), set(), None))
        self.log("[ALPM] transaction started", "[ALPM] upgraded linux (7.0-1 -> 7.1-1)", "[ALPM] reinstalled la (1-1)",
                 "[ALPM] removed lb (1-1)", "[ALPM-SCRIPTLET] [ALPM] transaction completed",
                 "[ALPM-SCRIPTLET] [2026] [ALPM] transaction completed")
        self.assertEqual(update.log_since(start), ({"linux", "la"}, {"lb"}, "started"))
        self.log("[ALPM] transaction interrupted")
        self.assertEqual(update.log_since(start)[2], "interrupted")
        # A later attempt that changed nothing does not hide it.
        self.log("[PACMAN] Running 'pacman -Syu'", "[PACMAN] synchronizing package lists")
        self.assertEqual(update.last_run(), start)
        self.assertEqual(update.log_since(10 ** 6), (set(), set(), None))  # Another log took its place.

    def test_a_record_that_was_cut_short_is_found(self):
        self.record("good")
        self.record("gtk-layer-shell", desc="")
        self.record("base", "3-1")
        (self.root / "local/ALPM_DB_VERSION").write_text("9")
        self.assertEqual(update.lost_records(), {"gtk-layer-shell": self.root / "local/gtk-layer-shell-1-1"})
        self.assertEqual(update.installed_packages(), {"good": "1-1", "base": "3-1"})

    def test_the_same_build_is_installed_again(self):
        offered = {"quickshell": [("extra", "0.3.2-1"), ("kazeni", "0.3.2-1.613001")], "la": [("core", "3-1")],
                   "old": [("core", "1-1")]}
        wanted = {"quickshell": "0.3.2-1.613001", "la": "2-1", "own": "1-1", "old": "2-1"}
        with patch.object(update, "compare", lambda one, other: (one > other) - (one < other)):
            self.assertEqual(update.choose(wanted, offered, True), (["kazeni/quickshell"], ["la"], {"own": "1-1", "old": "2-1"}))
            self.assertEqual(update.choose(wanted, offered, False),
                             (["core/la", "kazeni/quickshell"], [], {"own": "1-1", "old": "2-1"}))
            self.assertEqual(update.choose({"la": None}, offered, True), (["core/la"], [], {}))

    def test_only_begun_files_are_replaced(self):
        folder = self.root / "files"
        inside = str(folder)[1:]
        special = ("of,comma", "back\\x2dslash", "f\u00fcr", "sp ace")
        for name in ("mixed/begun", "mixed/owned", "mixed/stranger", "whole/one", "whole/below/two", "mixed/link",
                     *(f"mixed/{name}" for name in special), "odd?/one", "whole/cut"):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).touch()
        self.record("other", files=[f"{inside}/mixed/owned"])

        def listed(*names):
            quoted = (re.sub(r"[^A-Za-z0-9/._-]", lambda match: "".join(f"\\{byte:03o}" for byte in match[0].encode()), name)
                      for name in names)
            return "".join(f"./{name} time=1.0 size=0\n" for name in (".PKGINFO", *quoted)).encode()
        kept = update.RECORDS / "one" / "la-2-1"
        kept.mkdir(parents=True)
        text = listed(*(f"{inside}/{name}" for name in (
            "mixed", "whole", "mixed/begun", "mixed/owned", "mixed/never", "whole/one", "whole/below/two", "odd?/one",
            *(f"mixed/{name}" for name in special))))
        (kept / "mtree").write_bytes(gzip.compress(b"#mtree\n" + text + f"./{inside}/mixed/stranger".encode()))
        self.assertEqual(update.overwrite({"lb"}), [])
        # Another file is in /whole, so only its folder below can be named as a whole.
        self.assertEqual(update.overwrite({"la"}), ["--overwrite", ",".join(sorted(f"{inside}/{name}" for name in (
            "mixed/begun", "mixed/back?x2dslash", "mixed/f\u00fcr", "mixed/of?comma", "mixed/sp ace", "odd?/one",
            "whole/one", "whole/below/*")))])
        (folder / "whole/cut").unlink()
        self.assertIn(f"{inside}/whole/*", update.overwrite({"la"})[1].split(","))
        with patch.object(update, "sum", lambda _: 2_000_000, create=True), \
                self.assertRaisesRegex(update.UpdateError, "la left more files"):
            update.overwrite({"la"})
        # Pacman was killed while it wrote the list.
        data = (kept / "mtree").read_bytes()
        for size in (0, 5, len(data) // 2, len(data) - 1):
            (kept / "mtree").write_bytes(data[:size])
            self.assertNotIn("stranger", str(update.overwrite({"la"})))

    def test_a_lock_belongs_to_root_alone(self):
        with update.package_db_lock():
            self.assertEqual(update.DB_LOCK.stat().st_mode & 0o777, 0o600)
        self.assertFalse(update.DB_LOCK.exists())

    def test_a_repair_goes_on_without_the_programs_of_a_lost_package(self):
        with patch.object(update.subprocess, "Popen", side_effect=FileNotFoundError("systemd-inhibit")):
            with update.no_shutdown():
                self.assertIn("Do not turn this computer off", self.output.getvalue())
            with self.assertRaises(KeyError), update.no_shutdown():
                raise KeyError
        with patch.object(update.subprocess, "run", side_effect=FileNotFoundError("lsinitcpio")):
            self.assertFalse(update.initial_image_fits("image", "7.1"))


class States(Temporary):
    """Every state after a change of packages, and what a repair does in it. Pacman is replaced by a small model that
    writes the same log. scripts/update-container-test.py tries the same states with the real one."""

    def setUp(self):
        super().setUp()
        self.system, self.offered = {"la": "1-1", "lb": "1-1"}, {name: [("core", "2-1")] for name in ("la", "lb")}
        self.broken_boot, self.edited, self.runs, self.answers, self.asked = {}, set(), [], [], 0
        self.rebuilt, self.script = [], []
        (self.root / "local").mkdir()
        (self.root / "entries").mkdir()
        (self.root / "entries/entry.conf").touch()
        self.log("[PACMAN] Running 'pacman -Syu'", "[ALPM] transaction started", "[ALPM] transaction completed")
        self.records()
        parts = dict(DATABASE=self.root, DB_LOCK=self.root / "db.lck", UNFINISHED=self.root / "unfinished",
                     pacman_log=lambda: self.root / "pacman.log", RECORDS=self.root / "kept", ENTRIES=self.root / "entries",
                     main_system=lambda: "uuid", boot_problems=lambda: dict(self.broken_boot), kernels=lambda: {"linux": 0, "lts": 0},
                     offers=lambda *_: self.offered, run_pacman=self.pacman, finish=lambda: None, agreed=self.agree,
                     pending_updates=lambda *_: ([], []), damaged_packages=self.damaged, no_shutdown=nothing,
                     rebuild_boot=self.rebuild, compare=lambda one, other: (one > other) - (one < other), overwrite=lambda _: [])
        for item in (patch.multiple(update, **parts), patch.object(update.os, "sync"), patch.object(update.time, "sleep"),
                     patch.object(update.os, "fsync")):
            item.start()
            self.addCleanup(item.stop)

    def log(self, *lines):
        with (self.root / "pacman.log").open("a") as log:
            log.write("".join(f"[2026-12-25T01:00:00+0000] {line}\n" for line in lines))

    def records(self):
        shutil.rmtree(self.root / "local")
        for name, version in self.system.items():
            folder = self.root / "local" / f"{name}-{version}"
            folder.mkdir(parents=True)
            (folder / "files").touch()
            (folder / "desc").write_text("x")
        (self.root / "local").mkdir(exist_ok=True)

    def install(self, *names, version="2-1"):
        for name in names:
            self.log(f"[ALPM] upgraded {name} (1-1 -> {version})")
            self.system[name] = version
            self.edited.discard(name)
        self.records()

    def lose(self, name, version="2-1"):
        """Pacman was killed while it unpacked this package."""
        self.system.pop(name, None)
        self.records()
        (self.root / "local" / f"{name}-{version}").mkdir()
        (self.root / "db.lck").touch()

    def pacman(self, *args):
        self.runs.append(args)
        return self.script.pop(0)()

    def everything(self, *, failed=(), status=0):
        def answer():
            self.log("[ALPM] transaction started")
            self.install("la", "lb")
            self.log("[ALPM] transaction completed")
            return update.Outcome(status, list(failed), False)
        return answer

    def stopped(self, how, *names, lost=None, status=0):
        def answer():
            self.log("[ALPM] transaction started")
            self.install(*names)
            if how:
                self.log(f"[ALPM] transaction {how}")
            if lost:
                self.lose(lost)
            return update.Outcome(status, [], False)
        return answer

    @staticmethod
    def refused(unavailable=False):
        return lambda: update.Outcome(1, [], unavailable)

    def damaged(self, names, missing=False):
        return [] if missing else sorted(set(names) & self.edited)

    def rebuild(self, name):
        self.rebuilt.append(name)
        return self.broken_boot.pop(name, None) != "for ever"

    def agree(self, _):
        self.asked += 1
        answer = self.answers.pop(0)
        return answer() if callable(answer) else answer

    def transact(self, *script, answers=(), **options):
        self.script, self.answers = list(script), list(answers)
        try:
            return update.transact(["la", "lb"], "entry.conf", "-Su", **options)
        finally:
            self.assertEqual((self.script, self.answers), ([], []))

    def settle(self, *script, answers=()):
        self.script, self.answers = list(script), list(answers)
        try:
            return update.settle()
        finally:
            self.assertEqual((self.script, self.answers), ([], []))

    def marked(self, expected):
        self.assertEqual(update.UNFINISHED.exists(), expected)

    def test_complete(self):
        self.assertTrue(self.transact(self.everything()))
        self.marked(False)
        self.assertEqual(self.asked, 0)

    def test_declined_or_refused_needs_no_repair_whatever_the_owner_changed(self):
        self.edited = {"la", "lb"}
        self.assertFalse(self.transact(self.refused()))
        self.marked(False)
        self.assertEqual((self.asked, len(self.runs)), (0, 1))

    def test_complete_but_a_local_program_changes_a_file(self):
        def patched():
            answer = self.everything()()
            self.edited.add("la")
            return answer
        self.assertTrue(self.transact(patched))
        self.marked(False)
        self.assertIn("Some files of la differ", self.output.getvalue())
        self.assertEqual((self.asked, len(self.runs)), (0, 1))

    def test_killed_before_the_first_package(self):
        def killed():
            update.DB_LOCK.touch()
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.transact(killed)
        self.marked(True)
        self.assertTrue(self.settle(answers=[True]))
        self.assertIn("had not changed any package", self.output.getvalue())
        self.marked(False)
        self.assertFalse(update.DB_LOCK.exists())
        self.assertEqual(len(self.runs), 1)

    def test_only_pacman_was_killed_before_the_first_package(self):
        def killed():
            update.DB_LOCK.touch()
            return update.Outcome(-9, [], False)
        self.assertFalse(self.transact(killed, answers=[True]))
        self.marked(False)

    def test_an_installed_package_without_a_source_is_not_called_complete(self):
        self.log("[PACMAN] Running 'pacman -U own'", "[ALPM] transaction started")
        self.install("own")
        self.edited.add("own")
        update.DB_LOCK.touch()
        with self.assertRaisesRegex(update.UpdateError, "not this: own 2-1 could not be installed again"):
            self.settle(lambda: update.Outcome(0, [], False), answers=[True])
        self.assertNotIn("The packages are complete", self.output.getvalue())
        self.marked(False)

    def test_the_hook_before_the_first_package_removed_the_boot_image(self):
        def aborted():
            self.broken_boot["linux"] = "gone"
            return update.Outcome(1, ["Removing linux initcpios"], False)
        self.assertFalse(self.transact(aborted, answers=[True]))  # Repaired, but not updated.
        self.assertEqual((self.rebuilt, len(self.runs)), (["linux"], 1))
        self.marked(False)

    def test_interrupted_between_packages(self):
        self.assertTrue(self.transact(self.stopped("interrupted", "la"), self.everything(), answers=[True]))
        self.assertEqual(self.runs[1], ("-Su", "--", "core/la"))
        self.assertIn("installs the updates that are still missing", self.output.getvalue())
        self.marked(False)

    def test_a_repair_that_was_interrupted_before_its_first_package(self):
        with self.assertRaisesRegex(update.UpdateError, "The repair did not finish.*interrupted"):
            self.transact(self.stopped("interrupted", "la"), self.stopped("interrupted"), answers=[True])
        self.marked(True)
        self.assertTrue(self.settle(self.everything(), answers=[True]))

    def test_no_space_left(self):
        with self.assertRaisesRegex(update.UpdateError, "did not finish.*could not change all.*choose entry.conf"):
            self.transact(self.stopped("failed", "la", status=1), self.stopped("failed", "la", status=1), answers=[True])
        self.marked(True)

    def test_a_lost_package_is_never_forgotten(self):
        with self.assertRaisesRegex(update.UpdateError, "Nothing was repaired.*choose entry.conf"):
            self.transact(self.stopped(None, lost="la", status=-9), answers=[False])
        for _ in range(3):
            with self.assertRaisesRegex(update.UpdateError, "did not finish.*not complete: la"):
                self.settle(self.refused(), answers=[True])
            self.assertTrue((self.root / "local/la-2-1").is_dir())  # Pacman refuses to work without it too.
            self.marked(True)
        # The repair itself is killed, so nothing puts the record back.
        move, moves = shutil.move, []

        def once(*args):
            if moves:
                raise KeyboardInterrupt
            moves.append(move(*args))
        with self.assertRaises(KeyboardInterrupt), patch.object(update.shutil, "move", once):
            self.settle(self.refused(), answers=[True])
        self.assertEqual([path.name for path in update.kept_records()], ["la-2-1"])
        self.assertTrue(self.settle(self.everything(), answers=[True]))
        self.assertEqual(self.runs[-1], ("-Su", "--", "core/la"))
        self.assertFalse(update.kept_records())
        self.marked(False)

    def test_a_record_that_a_killed_repair_moved_away_still_counts(self):
        (update.RECORDS / "one" / "la-2-1").mkdir(parents=True)
        self.system.pop("la")
        self.records()
        self.assertTrue(self.settle(self.everything(), answers=[True]))
        self.assertEqual(self.runs, [("-S", "--", "core/la")])
        self.assertFalse(update.kept_records())

    def test_a_package_without_a_source_is_named_and_holds_nothing_back(self):
        self.log("[PACMAN] Running 'pacman -U own'", "[ALPM] transaction started")
        self.lose("own")
        with self.assertRaisesRegex(update.UpdateError, "own 2-1 is not installed completely, and no package list has it"):
            self.settle(lambda: update.Outcome(0, [], False), answers=[True])
        self.assertEqual(self.runs, [("-Su", "--")])  # Nobody knows whether it was a part of an update.
        self.assertNotIn("Repaired.", self.output.getvalue())
        self.marked(False)
        self.assertFalse(self.settle())
        self.assertIn("own 2-1 is still not installed completely", self.output.getvalue())
        self.assertEqual([path.name for path in update.kept_records()], ["own-2-1"])
        self.system["own"] = "2-1"
        self.records()
        self.assertFalse(self.settle())
        self.assertEqual(update.kept_records(), [])

    def test_a_package_that_lost_even_its_record_is_not_forgotten(self):
        self.system["own"] = "1-1"
        self.records()

        def killed():
            self.log("[ALPM] transaction started")
            self.system.pop("own")
            self.records()
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.transact(killed)
        with self.assertRaisesRegex(update.UpdateError, "did not finish"):
            self.settle(self.refused(), answers=[True])
        self.marked(True)
        with self.assertRaisesRegex(update.UpdateError, "own 1-1 is not installed completely, and no package list has it"):
            self.settle(self.everything(), answers=[True])
        self.marked(False)
        for _ in range(2):
            self.assertFalse(self.settle())
        self.assertEqual(self.output.getvalue().count("own 1-1 is still not installed completely"), 2)
        self.assertEqual([path.name for path in update.kept_records()], ["own-1-1"])
        # As soon as a list has it, it comes back by itself.
        self.offered["own"] = [("extra", "1-1")]

        def back():
            self.system["own"] = "1-1"
            self.records()
            return update.Outcome(0, [], False)
        self.assertTrue(self.settle(back, answers=[True]))
        self.assertEqual((self.runs[-1], update.kept_records()), (("-S", "--", "extra/own"), []))

    def test_the_log_was_moved_away(self):
        for lost in (None, "la"):
            with self.subTest(lost=lost):
                self.system = {"la": "1-1", "lb": "1-1"}
                self.records()

                def killed():
                    self.stopped(None, *([] if lost else ["la"]), lost=lost)()
                    update.pacman_log().unlink()
                    raise KeyboardInterrupt
                with self.assertRaises(KeyboardInterrupt):
                    self.transact(killed)
                self.assertTrue(self.settle(self.everything(), answers=[True]))
                self.assertEqual(self.runs[-1], ("-Su", "--", "core/la"))
        # An update that ended well is not doubted because of that.
        self.system = {"la": "1-1", "lb": "1-1"}
        self.records()

        def well():
            self.install("la", "lb")
            update.pacman_log().unlink()
            return update.Outcome(0, [], False)
        self.assertTrue(self.transact(well))
        self.marked(False)

    def test_killed_during_the_last_steps(self):
        def killed():
            self.everything()()
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.transact(killed)
        self.assertTrue(self.settle(self.everything(), answers=[True]))
        self.assertEqual(self.runs[1], ("-S", "--", "core/la", "core/lb"))
        self.assertIn("before its last steps", self.output.getvalue())

    def test_a_failed_step_runs_once_more(self):
        self.assertTrue(self.transact(self.everything(failed=["fonts"]), self.everything(), answers=[True]))
        with self.assertRaisesRegex(update.UpdateError, "Everything else is repaired.*did not work: fonts"):
            self.transact(self.everything(failed=["fonts"]), self.everything(failed=["fonts"]), answers=[True])
        self.marked(False)

    def test_a_declined_repair_of_a_failed_step_is_no_success(self):
        with self.assertRaisesRegex(update.UpdateError, "did not finish"):
            self.transact(self.everything(failed=["fonts"]), self.refused(), answers=[True])
        self.marked(True)

    def test_a_failed_step_of_a_removal_cannot_run_again(self):
        def removed():
            self.log("[ALPM] transaction started", "[ALPM] removed la (1-1)", "[ALPM] transaction completed")
            self.system.pop("la")
            self.records()
            return update.Outcome(0, ["fonts"], False)
        with self.assertRaisesRegex(update.UpdateError, "The packages are changed, but These steps failed: fonts"):
            self.transact(removed, removing=True)
        self.marked(False)

    def test_boot_images(self):
        step = "Updating linux initcpios"

        def broken(**problems):
            def answer():
                self.broken_boot.update(problems)
                return self.everything(failed=[step])()
            return answer
        self.assertTrue(self.transact(broken(linux="gone"), answers=[True]))
        self.assertEqual((self.rebuilt, len(self.runs)), (["linux", "lts"], 1))  # No package is installed again.
        # A second kernel is named, but it does not hold back later updates.
        with patch.object(self, "rebuild", return_value=False), \
                patch.object(update, "rebuild_boot", return_value=False), \
                self.assertRaisesRegex(update.UpdateError, "Everything else is repaired.*initcpios.*lts has no image"):
            self.transact(broken(lts="lts has no image"), answers=[True])
        self.marked(False)
        # What was missing before is the choice of the owner.
        self.assertTrue(self.transact(self.everything()))
        self.broken_boot.clear()
        # The kernel that Kazeni starts is never left like this.
        with patch.object(update, "rebuild_boot", return_value=False), \
                self.assertRaisesRegex(update.UpdateError, "The repair did not finish.*linux has no image"):
            self.transact(broken(linux="linux has no image"), answers=[True])
        self.marked(True)
        update.UNFINISHED.unlink()
        with self.assertRaisesRegex(update.UpdateError, "linux has no image.*Run sudo kazeni-update to repair"):
            self.transact()
        self.marked(False)

    def test_a_mirror_that_moved_on(self):
        renewed = []

        def renew():
            renewed.append(True)
            self.offered = {name: [("core", "3-1")] for name in ("la", "lb")}
        with patch.object(update, "renew_lists", renew):
            self.assertTrue(self.transact(self.stopped("interrupted", "la"), self.refused(unavailable=True), self.everything(),
                                          answers=[True]))
            self.assertEqual(self.runs[1:], [("-Su", "--", "core/la")] * 2)
            # Someone fetched newer lists before the repair, so the versions are gone. Then only a full update is right.
            self.runs.clear()
            self.offered = {name: [("core", "3-1")] for name in ("la", "lb")}
            self.assertTrue(self.transact(self.everything(failed=["fonts"]), self.everything(), answers=[True]))
            self.assertEqual(self.runs[1], ("-Su", "--", "core/la", "core/lb"))
        self.assertEqual(len(renewed), 2)

    def test_another_program_starts_while_the_question_is_open(self):
        def start():
            self.other = update.DB_LOCK.open("x")
            self.addCleanup(self.other.close)
            return True
        with self.assertRaisesRegex(update.UpdateError, "is changing packages"):
            self.transact(self.stopped("interrupted", "la"), answers=[start])
        self.assertTrue(update.DB_LOCK.exists())
        self.marked(True)

    def test_a_damaged_marker_is_treated_like_a_foreign_pacman(self):
        for text in ("", "[]", '{"names": 1}'):
            update.UNFINISHED.write_text(text)
            self.log("[PACMAN] Running 'pacman -Su'", "[ALPM] transaction started")
            self.install("la")
            with self.subTest(text=text):
                self.assertTrue(self.settle(self.everything(), answers=[True]))

    def test_nothing_happens_in_a_recovery_system(self):
        with patch.object(update, "main_system", side_effect=update.UpdateError("This is a recovery system")):
            with self.assertRaisesRegex(update.UpdateError, "recovery system"):
                self.transact()
            self.marked(False)
            update.DB_LOCK.touch()
            with self.assertRaisesRegex(update.UpdateError, "recovery system"):
                self.settle()
        self.assertTrue(update.DB_LOCK.exists())
        self.assertEqual(self.runs, [])

    def test_the_way_back_names_only_what_exists(self):
        self.assertIn("choose entry.conf", update.way_back(dict(recovery="entry.conf")))
        self.assertIn("no recovery entry to go back to", update.way_back({}))
        (update.ENTRIES / "kazeni-recovery-1.conf").touch()
        self.assertIn("has older ones", update.way_back(dict(recovery="gone.conf")))


class MainSystem(unittest.TestCase):
    def test_a_recovery_system_is_refused_in_plain_words(self):
        def check(root):
            with patch.object(update, "output", side_effect=lambda *args: "vfat" if args[-1] == "/boot" else root), \
                    patch.object(update.Path, "is_file", return_value=True), patch.object(update.Path, "is_dir", return_value=True):
                return update.main_system()
        uuid = "00000000-0000-0000-0000-000000000000"
        self.assertEqual(check(f"btrfs /@ {uuid}"), uuid)
        with self.assertRaisesRegex(update.UpdateError, "This is a recovery system.*restart and choose Kazeni in the boot menu"):
            check(f"btrfs /kazeni-recovery-20261225T000000Z-00000000 {uuid}")
        with self.assertRaisesRegex(update.UpdateError, "main Kazeni"):
            check(f"btrfs /@other {uuid}")


class Texts(unittest.TestCase):
    def state(self, **row):
        row = dict(version="0.51.0-1", available=None, held=False, checked=True, failed=None, unfinished=False,
                   source=dict(server="https://example.org", local=False), image_problem="-", image=None) | row
        return update.explain(row)

    def test_versions_that_differ_only_in_the_package_number(self):
        self.assertIn("Kazeni 0.51.1 is waiting. Kazeni 0.51.0 is installed.", self.state(available="0.51.1-1")["state"])
        self.assertIn("Kazeni 0.51.0-2 is waiting. Kazeni 0.51.0-1 is installed.", self.state(available="0.51.0-2")["state"])
        self.assertIn("IgnorePkg", self.state(available="0.51.1-1", held=True)["state"])

    def test_an_unfinished_change_comes_first(self):
        failed = dict(name="step", message="Why.")
        self.assertIn("step", self.state(failed=failed)["problem"])
        self.assertIn("did not finish", self.state(failed=failed, unfinished=True)["problem"])


class Migrations(Temporary):
    def setUp(self):
        super().setUp()
        self.log = self.root / "log"
        (self.root / "migrations/system").mkdir(parents=True)
        (self.root / "installed").write_text("0.51.0\n")
        self.release("0.51.0")
        patcher = patch.multiple(migrate, INSTALLED=self.root / "installed", RELEASE=self.root / "os-release",
                                 MIGRATIONS=self.root / "migrations", SYSTEM_STATE=self.root / "state/migrations.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        root = patch.object(migrate.os, "geteuid", return_value=0)
        root.start()
        self.addCleanup(root.stop)

    def release(self, version):
        (self.root / "os-release").write_text(f'ID=kazeni\nVERSION_ID="{version}"\n')

    def add(self, name, body=""):
        path = self.root / "migrations/system" / name
        path.write_text(f"#!/bin/sh\necho {name} >> {self.log}\n{body}\n")
        path.chmod(0o755)

    def ran(self):
        return self.log.read_text().split() if self.log.exists() else []

    def state(self):
        return json.loads((self.root / "state/migrations.json").read_text())

    def test_each_runs_once_in_order_and_never_for_an_earlier_version(self):
        self.add("0.51.0-01-old")
        self.assertEqual(migrate.main(["system"]), 0)
        self.assertEqual(self.ran(), [])
        self.add("0.51.10-01-last")
        self.add("0.51.2-02-second")
        self.add("0.51.2-01-first")
        (self.root / "migrations/system/README").touch()
        self.release("0.51.10")
        for _ in range(2):
            self.assertEqual(migrate.main(["system"]), 0)
            self.assertEqual(self.ran(), ["0.51.2-01-first", "0.51.2-02-second", "0.51.10-01-last"])
        self.assertEqual([row["name"] for row in self.state()["done"]], self.ran())
        self.assertEqual((self.root / "installed").read_text(), "0.51.10\n")

    def test_a_failure_is_recorded_and_repeated_without_the_later_ones(self):
        self.add("0.51.1-01-first")
        self.add("0.51.1-02-broken", f"[ -e {self.root}/fixed ] || {{ echo 'No space left'; exit 3; }}")
        self.add("0.51.1-03-later")
        self.release("0.51.1")
        self.assertEqual(migrate.main(["system"]), 1)
        self.assertEqual(self.state()["failed"]["message"], "No space left")
        self.assertIn("The Kazeni step 0.51.1-02-broken failed: No space left", self.output.getvalue())
        # The packages are there, so the version is true although a step is missing.
        self.assertEqual((self.root / "installed").read_text(), "0.51.1\n")
        (self.root / "fixed").touch()
        self.assertEqual(migrate.main(["system"]), 0)
        self.assertIsNone(self.state()["failed"])
        self.assertEqual(self.ran(), ["0.51.1-01-first", "0.51.1-02-broken", "0.51.1-02-broken", "0.51.1-03-later"])

    def test_a_slow_migration_is_stopped(self):
        self.add("0.51.1-01-slow", "sleep 30")
        self.release("0.51.1")
        with patch.dict(migrate.LIMITS, system=1.3):
            self.assertEqual(migrate.main(["system"]), 1)
        self.assertIn("did not finish within 1 seconds", self.state()["failed"]["message"])

    def test_slow_migrations_share_one_limit(self):
        self.add("0.51.1-01-slow", "sleep 1")
        self.add("0.51.1-02-next", "true")
        self.release("0.51.1")
        with patch.dict(migrate.LIMITS, system=1.9):
            self.assertEqual(migrate.main(["system"]), 1)
        self.assertEqual(self.state()["failed"]["name"], "0.51.1-02-next")
        self.assertIn("took all of the time", self.state()["failed"]["message"])
        self.assertLess(migrate.LIMITS["user"], 30)  # The limit of the unit.
        self.assertEqual((migrate.SYSTEM_STATE.with_name("migrations.lock").stat().st_mode & 0o777), 0o600)

    def test_nothing_happens_in_a_live_system_or_guest(self):
        (self.root / "installed").unlink()
        self.add("0.51.1-01-first")
        self.release("0.51.1")
        self.assertEqual(migrate.main(["system"]), 0)
        self.assertFalse((self.root / "state").exists())

    def test_a_user_starts_with_the_version_of_the_account(self):
        (self.root / "migrations/user").mkdir()
        self.add("0.51.1-01-x")
        (self.root / "migrations/system/0.51.1-01-x").rename(self.root / "migrations/user/0.51.1-01-x")
        self.release("0.51.1")
        with patch.object(migrate.os, "geteuid", return_value=1000), \
                patch.dict(os.environ, HOME=str(self.root), XDG_STATE_HOME=str(self.root / "home")):
            path = self.root / "home/kazeni/migrations.json"
            path.parent.mkdir(parents=True, mode=0o700)
            path.write_text('{"position": "0.51.0"}')
            self.assertEqual(migrate.main(["user"]), 0)
            self.assertEqual(self.ran(), ["0.51.1-01-x"])
            path.unlink()  # Without a record, the account is as new as the system.
            self.assertEqual(migrate.main(["user"]), 0)
            self.assertEqual(self.ran(), ["0.51.1-01-x"])
            path.write_text("[]")
            with self.assertRaisesRegex(ValueError, "damaged"):
                migrate.main(["user"])
            with self.assertRaises(SystemExit):
                migrate.main(["system"])


if __name__ == "__main__":
    unittest.main()
