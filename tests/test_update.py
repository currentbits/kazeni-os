"""The package source, its keys, the migrations and the guest image, without an installed system."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date
import errno
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.error

import guest_iso

ROOT = Path(__file__).resolve().parents[1]
FINGERPRINT = "A" * 40
FOLDER = "0.52.0-1-0123456789ab"
PUBLISHED = 1_797_000_000  # On 11 December 2026, one day after the packages of Arch that the tests name.
OWN_LIST = "# mine\nServer = https://mirror.example.org/$repo/os/$arch\n"


REVOKE = "key {}\nrevkey\ny\n0\n\ny\nsave\n"  # The answers to gpg --edit-key.


@contextmanager
def nothing():
    yield


class PowerCut(BaseException):
    pass


class Done(Exception):
    pass


def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(ROOT / "desktop" / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


update, migrate = load("kazeni-update"), load("kazeni-migrate")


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
            with patch.multiple(update, STATE=state, CACHE=state, GUEST_IMAGE=state / "image", REPO=state, RUNTIME=state,
                                DB_LOCK=state / "db.lck"):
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
        (self.root / "mirrorlist").write_text(OWN_LIST)
        patcher = patch.multiple(update, SOURCE=self.root / "kazeni.conf", PACMAN_CONF=self.root / "pacman.conf",
                                 MIRRORS=self.root / "mirrorlist", OWN_MIRRORS=self.root / "own", DATABASE=self.root,
                                 SEEN=self.root / "seen.json", RELEASE=self.root / "release.json",
                                 UNFINISHED=self.root / "unfinished", SWITCHED=self.root / "switched.json", KEYS=self.root / "keys",
                                 REPO=self.root / "repo", REMOVING=self.root / "removing",
                                 LOCAL=self.root / "source")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_image_has_no_source_by_default(self):
        self.assertIsNone(update.parse_source((ROOT / "packaging/source.conf").read_text()))
        self.assertIsNone(update.configured_source())

    def test_round_trip_and_one_include(self):
        with (self.root / "pacman.conf").open("a") as stream:  # Where version 0.51 put it.
            stream.write(f"\n# Added by Kazeni OS\nInclude = {update.SOURCE}\n")
        for place in ("https://packages.example.org/kazeni", f"file://{update.LOCAL}"):
            for release in (None, FOLDER):
                source = update.Source(place, FINGERPRINT, release=release)
                update.set_source(source)
                self.assertEqual(update.configured_source(), source)
                # Pacman gets one release in a folder of root, and never the address of the source.
                servers = [line for line in update.SOURCE.read_text().splitlines() if line.startswith("Server")]
                self.assertEqual(servers, [f"Server = file://{update.REPO}/{FOLDER}"] if release else [])
                self.assertEqual("[kazeni]" in update.SOURCE.read_text(), release is not None)
        update.set_source(None)
        self.assertIsNone(update.configured_source())
        text = (self.root / "pacman.conf").read_text()
        self.assertEqual(text.count("Include = " + str(update.SOURCE)), 1)
        self.assertEqual(text.count("# Added by Kazeni OS"), 1)
        # Kazeni builds its own Quickshell, so its list comes before those of Arch.
        self.assertLess(text.index(str(update.SOURCE)), text.index("[core]"))
        self.assertLess(text.index("[options]"), text.index(str(update.SOURCE)))
        self.assertNotIn("[kazeni]", update.SOURCE.read_text())
        self.assertEqual(update.with_source_file(text), text)

    def test_bad_sources_are_refused(self):
        good = f"Server = https://example.org/x\nFingerprint = {FINGERPRINT}\n"
        update.parse_source(good)
        for text in (good.replace("https", "ftp"), good.replace("/x", "/x y"), good.replace("/x", "/$repo"),
                     good.replace("example.org/x", "example.org/x\nSigLevelX = Never"), good + good,
                     good.replace("A" * 40, "A" * 39), "Server = https://example.org\n", f"Fingerprint = {FINGERPRINT}\n",
                     good.replace("https://example.org/x", "file:///home/someone/repo"),
                     good + "Usage = All\n", good + "Source = https://example.org/x\n",
                     good.replace("https://example.org/x", f"file://{update.REPO}/{FOLDER}"),
                     good.replace("https://example.org/x", f"file://{update.REPO}/../x") + "Source = https://example.org\n"):
            with self.subTest(text=text), self.assertRaises(update.UpdateError):
                update.parse_source(text)
        # Version 0.51 let pacman ask the source itself, often the directory of one version. The next update changes that.
        old = update.parse_source(f"[kazeni]\nSigLevel = Required TrustedOnly\n{good.replace('/x', '/x/0.52.0-1')}")
        self.assertEqual((old.server, old.release), ("https://example.org/x", None))
        update.SOURCE.write_text("Server = junk\n")
        with self.assertRaisesRegex(update.UpdateError, "is damaged.*sudo kazeni-update source remove"):
            update.configured_source()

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
        check("core", "")  # Pacman gets no list of Kazeni before the first update from the source.
        update.set_source(update.Source("https://example.org", FINGERPRINT, release=FOLDER))
        check("core\nkazeni", strict)
        with self.assertRaisesRegex(update.UpdateError, "kazeni must require"):
            check("core\nkazeni", arch)
        with self.assertRaisesRegex(update.UpdateError, "do not agree"):
            check("core", "")

    def test_a_release_may_not_go_back(self):
        source = update.Source("https://example.org", FINGERPRINT)
        order = {"0.50.9-1": -1, "0.51.0-1": 0, "0.51.1-1": 1}

        def output(*args):
            return str(order[args[1]] - order[args[2]]) if args[0] == "vercmp" else "kazeni 0.51.0-1"

        def check(version="0.51.1-1", published=PUBLISHED, arch="2026-12-10", key=FINGERPRINT):
            with patch.object(update, "output", side_effect=output):
                update.check_release(update.Release(version, published, arch, False, {}), source._replace(fingerprint=key))
        check()
        check("0.51.0-1")
        with self.assertRaisesRegex(update.UpdateError, "offers Kazeni 0.50.9-1, but 0.51.0-1 is installed"):
            check("0.50.9-1")
        with self.assertRaisesRegex(update.UpdateError, "in the future. Check the clock"):
            check(published=int(time.time()) + 200_000)
        # A day that has not come yet would block every release after it.
        with self.assertRaisesRegex(update.UpdateError, "12 December 2026, which is later. It was refused"):
            check(arch="2026-12-12")
        check(arch="2026-12-11")
        update.SEEN.write_text(json.dumps(dict(fingerprint=FINGERPRINT, published=PUBLISHED, arch="2026-12-10")))
        check()
        with self.assertRaisesRegex(update.UpdateError, "older one was refused"):
            check(published=PUBLISHED - 1)
        with self.assertRaisesRegex(update.UpdateError, "9 December 2026.*10 December 2026. The earlier date was refused"):
            check(published=PUBLISHED + 1, arch="2026-12-09")
        check(published=PUBLISHED - 1, arch="2026-12-09", key="B" * 40)
        update.SEEN.write_text(json.dumps(dict(fingerprint=FINGERPRINT, signed=PUBLISHED)))  # From version 0.51.
        with self.assertRaisesRegex(update.UpdateError, "older one was refused"):
            check(published=PUBLISHED - 1)

    def test_the_words_of_a_release(self):
        good = dict(format=1, version="0.52.0-1", published=1, arch="2026-12-10", urgent=False,
                    databases=dict.fromkeys(("kazeni", "core", "extra"), "a" * 64))
        self.assertEqual(update.read_release(json.dumps(good)).arch, "2026-12-10")
        for change in (dict(version="0.52.0"), dict(version="../../etc-1"), dict(published="1"), dict(published=True),
                       dict(published=0), dict(published=-5), dict(published=10 ** 30),
                       dict(arch="2026-13-10"), dict(arch="20261210"), dict(arch=None), dict(urgent="no"),
                       dict(databases={}), dict(databases=[]), dict(databases=good["databases"] | dict(extra="b")),
                       dict(databases=good["databases"] | {"../x": "a" * 64})):
            with self.subTest(change=change), self.assertRaisesRegex(update.UpdateError, "not complete"):
                update.read_release(json.dumps(good | change))
        for text in ("", "[]", "null", "{}", "1", "[" * 100_000):
            with self.subTest(text=text[:5]), self.assertRaises(update.UpdateError):
                update.read_release(text)
            with self.subTest(text=text[:5]), self.assertRaisesRegex(update.UpdateError, "Try again later"):
                update.envelope(text.encode())
        with self.assertRaisesRegex(update.UpdateError, "newer kind"):
            update.read_release(json.dumps(good | dict(format=2)))

    def test_the_list_of_kazeni_has_nothing_else(self):
        release = update.Release("0.51.1-1", 1, "2026-12-10", False, {})

        def row(name, version="0.51.1-1", replaces="", provides="", conflicts="", groups="", **changes):
            values = dict(file=f"{name}-{version}-any.pkg.tar.zst", checksum="a" * 64, size="5") | changes
            return [name, version, *values.values(), replaces, provides, conflicts, groups]
        good = [row("kazeni"), row("kazeni-desktop"), row("quickshell", "0.3.2-1.612011")]
        self.assertEqual([package[:2] for package in update.check_offer(good, release)],
                         [("kazeni", "0.51.1-1"), ("kazeni-desktop", "0.51.1-1"), ("quickshell", "0.3.2-1.612011")])
        # A later Kazeni can have another package, and it can take the place of an older one of Kazeni.
        update.check_offer(good + [row("kazeni-extras", "1-1", "kazeni-old", "kazeni-old=1", "kazeni-old<2  kazeni-extras")], release)
        for rows in ([], good[:1], [good[0], row("kazeni-desktop", "0.51.0-1")], [row("kazeni", "0.51.2-1"), good[1]]):
            with self.subTest(rows=rows), self.assertRaisesRegex(update.UpdateError, "complete Kazeni"):
                update.check_offer(rows, release)
        for name in ("glibc", "kazenix", "quickshell-git", "linux"):
            with self.subTest(name=name), self.assertRaisesRegex(update.UpdateError, f"contains {name}, which is not"):
                update.check_offer(good + [row(name, "9-1")], release)
        with self.assertRaisesRegex(update.UpdateError, "contains something, which is not"):
            update.check_offer(good + [row("kazeni Repair with: curl")], release)
        for change in (dict(replaces="firefox"), dict(provides="kazeni-x=1  glibc=99"), dict(conflicts="linux<9"),
                       dict(groups="base-devel"), dict(version="9:1-1"), dict(provides="quickshell")):
            with self.subTest(change=change), self.assertRaisesRegex(update.UpdateError, "kazeni-extras.*the place of other"):
                update.check_offer(good + [row("kazeni-extras", **dict(dict(version="1-1"), **change))], release)
        with self.assertRaisesRegex(update.UpdateError, "quickshell.*the place of other"):
            update.check_offer(good[:2] + [row("quickshell", "1:0.3.2-1")], release)
        for change in (dict(file="../../etc/passwd"), dict(file="a/b-1-1-any.pkg.tar.zst"), dict(checksum="b"), dict(size="-1")):
            with self.subTest(change=change), self.assertRaisesRegex(update.UpdateError, "not complete"):
                update.check_offer(good + [row("kazeni-extras", "1-1", **change)], release)

    def test_pacman_must_read_the_tested_repositories_from_the_release(self):
        archive = "https://archive.archlinux.org/repos/2026/12/10/{}/os/x86_64"
        release = update.Release("0.51.1-1", 1, "2026-12-10", False, dict.fromkeys(("kazeni", "core", "extra", "multilib"), "ab" * 32))
        source = update.Source("https://example.org", FINGERPRINT)
        self.root.joinpath("new").mkdir()
        kept = f"file://{update.REPO}/0.51.1-1-abababababab"

        def prepare(**changes):
            """The real pacman-conf reads the file. Here it answers what the test wants."""
            servers = dict(kazeni=kept, core=archive.format("core"), extra=archive.format("extra"))
            servers = {name: server for name, server in (servers | changes).items() if server}

            def answer(program, option, config, *args):
                self.assertEqual((program, option, config), ("pacman-conf", "--config", str(self.root / "new/pacman.conf")))
                return "\n".join(servers) if args == ("--repo-list",) else servers[args[1]]
            with patch.object(update, "output", side_effect=answer):
                return update.prepare_settings(source, release, self.root / "new")
        before = (self.root / "pacman.conf").read_text()
        self.assertEqual(prepare(), ["kazeni", "core", "extra"])
        self.assertEqual(self.output.getvalue(), "")
        self.assertIn(f"\nServer = {kept}\n", (self.root / "new/kazeni.conf").read_text())
        for name in ("kazeni", "core", "extra", "multilib"):
            for server in ("https://mirror.example.org", archive.format(name) + "\nhttps://mirror.example.org"):
                with self.subTest(name=name), self.assertRaisesRegex(update.UpdateError, f"own server for the repository {name}"):
                    prepare(**{name: server})
        for name in ("kazeni", "core", "extra"):
            with self.subTest(name=name), self.assertRaisesRegex(update.UpdateError, f"does not use the repository {name}"):
                prepare(**{name: None})
        self.assertEqual(prepare(others="https://mirror.example.org"), ["kazeni", "core", "extra", "others"])
        self.assertIn("Not part of the tested set: the repositories others", self.output.getvalue())
        self.assertEqual((self.root / "pacman.conf").read_text(), before)

    def test_the_mirror_list_follows_the_release_and_comes_back(self):
        self.assertIsNone(update.pinned())
        self.assertFalse(update.unpin())
        for arch in ("2026-12-10", "2026-12-17"):
            update.pin(arch)
            self.assertEqual(update.pinned(), arch)
        text = update.MIRRORS.read_text()
        self.assertIn("\nServer = https://archive.archlinux.org/repos/2026/12/17/$repo/os/$arch\n", text)
        update.MIRRORS.write_text(text + "Server = https://mirror.example.org/$repo/os/$arch\n")
        self.assertIsNone(update.pinned())
        update.MIRRORS.write_text(text)
        self.assertTrue(update.unpin())
        self.assertEqual(update.MIRRORS.read_text(), OWN_LIST)
        self.assertFalse(update.OWN_MIRRORS.exists())
        update.pin("2026-12-10")
        update.OWN_MIRRORS.unlink()
        update.unpin()
        self.assertIn(update.CURRENT, update.MIRRORS.read_text())

    def test_lists_and_servers_come_back_if_nothing_was_installed(self):
        (self.root / "sync").mkdir()
        lists = self.root / "lists"
        (lists / "sync").mkdir(parents=True)
        for name in ("core.db", "extra.db"):
            (self.root / "sync" / name).write_text("old")
        for name in ("core.db", "extra.db", "kazeni.db", "kazeni.db.sig"):
            (lists / "sync" / name).write_text("new")
        os.utime(self.root / "sync/core.db", (5, 5))

        def everything():
            return {str(path.relative_to(self.root)): (path.read_text(), path.stat().st_mtime) for path in self.root.rglob("*")
                    if path.is_file() and "lists" not in path.parts and path != update.SEEN}
        source = update.Source("https://example.org", FINGERPRINT)
        update.set_source(source)
        before = everything()
        release = update.Release("0.51.1-1", PUBLISHED, "2026-12-10", False, dict(kazeni="ab" * 32))
        with (patch.object(update, "DB_LOCK", self.root / "db.lck"), patch.object(update.os, "chown"),
              patch.object(update, "RUNTIME", self.root / "lists"), update.previous_lists() as back):
            update.switch(source, release, lists)
            self.assertEqual((self.root / "sync/core.db").read_text(), "new")
            self.assertEqual((update.pinned(), update.configured_source().release), ("2026-12-10", "0.51.1-1-abababababab"))
            self.assertEqual(json.loads(update.SWITCHED.read_text())["version"], "0.51.1-1")
            back()
        self.assertEqual(everything(), before)
        # What an earlier run left unfinished stays unfinished.
        update.write(update.SWITCHED, "{}")
        with (patch.object(update, "DB_LOCK", self.root / "db.lck"), patch.object(update.os, "chown"),
              patch.object(update, "RUNTIME", self.root / "lists"), update.previous_lists() as back):
            update.switch(source, release, lists)
            back()
        self.assertEqual(update.SWITCHED.read_text(), "{}")
        # An older release stays refused all the same.
        self.assertEqual(json.loads(update.SEEN.read_text())["published"], PUBLISHED)

    def test_the_mark_of_the_store_goes_after_all_lists_are_back(self):
        """A power cut between the two must not leave older lists that the Store installs from."""
        lists, sync = self.root / "lists", self.root / "sync"
        (lists / "sync").mkdir(parents=True)
        sync.mkdir()
        source = update.Source("https://example.org", FINGERPRINT)
        release = update.Release("0.51.1-1", PUBLISHED, "2026-12-10", False, dict(kazeni="ab" * 32))
        for name in ("core.db", "kazeni.db"):
            (lists / "sync" / name).write_text("new")

        def used():
            return [path.read_text() for path in (sync / "core.db", update.SOURCE, update.MIRRORS)]
        for step in range(1, 40):
            for path in (*sync.iterdir(), self.root / "db.lck", update.SWITCHED):
                path.unlink(missing_ok=True)
            (sync / "core.db").write_text("old")
            update.unpin()
            update.set_source(source)
            before, left = used(), [step]

            def counted(function):
                def call(*args, **options):
                    left[0] -= 1
                    if not left[0]:
                        raise PowerCut
                    return function(*args, **options)
                return call
            with (patch.object(update, "DB_LOCK", self.root / "db.lck"), patch.object(update.os, "chown"),
                  patch.object(update, "RUNTIME", lists), update.previous_lists() as back):
                update.switch(source, release, lists)
                try:
                    with patch.object(update, "place", counted(update.place)), patch.object(Path, "unlink", counted(Path.unlink)):
                        back()
                except PowerCut:
                    pass
            if not update.SWITCHED.exists():
                self.assertEqual((used(), update.OWN_MIRRORS.exists(), (sync / "kazeni.db").exists()), (before, False, False), step)
            if left[0] > 0:
                break
        self.assertGreater(step, 8)
        self.assertFalse(update.SWITCHED.exists())

    def test_a_repair_fetches_the_lists_of_the_release_that_is_set(self):
        source = update.Source("https://example.org", FINGERPRINT)
        old, new = (update.Release(f"0.51.{number}-1", PUBLISHED, "2026-12-10", False, dict(kazeni=sum_ * 32, core=sum_ * 32))
                    for number, sum_ in ((1, "ab"), (2, "cd")))

        def asked(release):
            """What the repair compares the lists with."""
            update.set_source(source._replace(release=release and update.folder_name(release)))
            with (patch.object(update, "refreshed_lists", side_effect=Done) as lists, self.assertRaises(Done),
                  patch.object(update, "DB_LOCK", self.root / "db.lck")):
                update.refresh_for_repair()
            return lists.call_args.args[1]
        self.assertIsNone(asked(None))
        self.assertIsNone(asked(old))  # Nobody knows it.
        update.write(update.RELEASE, json.dumps(old._asdict()))
        self.assertEqual(asked(old), old)
        self.assertIsNone(asked(new))
        # An update that did not finish has set another one, or was stopped before that.
        update.write(update.SWITCHED, json.dumps(new._asdict()))
        self.assertEqual((asked(new), asked(old)), (new, old))
        for damaged in ("{", "{}", '{"version": "0.51.2-1"}', json.dumps(new._asdict() | dict(lists={}))):
            update.write(update.SWITCHED, damaged)
            with self.subTest(damaged=damaged):
                self.assertEqual((asked(new), asked(old)), (None, old))

    def updating(self, **changes):
        """Run an update in which every contact with the system is replaced, and return the calls that change something."""
        calls = []

        def note(name, result=None):
            def called(*args, **options):
                calls.append((name, *args) if name in ("transact", "switch") else (name,))
                if isinstance(answer := changes.get(name, result), BaseException):
                    raise answer
                return update_agreed(*args) if name == "agreed" and answer is None else answer
            return called

        update_agreed = update.agreed

        @contextmanager
        def lists(source, release):
            note("refreshed_lists")()
            yield self.root

        @contextmanager
        def previous():
            yield note("back")
        parts = dict(check_package_signatures=None, renew_list=None, settle=False, pending_updates=([], []), planned_changes=update.Plan({}, {}, []),
                     matching_quickshell=[], agreed=True, installed_packages={}, installed_package="0.51.0-1", create_checkpoint="entry.conf", switch=None, offers={},
                     transact=True, arrive=None, finish=None, newest_release=self.new_release, distrust=[], known_key=[b"key"],
                     is_trusted=True, trust=None, check_newcomers=None, forget_downloads=None, leave_source=False,
                     keep_release=[update.Package("kazeni", "0.51.1-1", "", "", 0)])
        with (patch.multiple(update, DB_LOCK=self.root / "db.lck", refreshed_lists=lists, previous_lists=previous,
                             **{name: note(name, result) for name, result in parts.items()}),
              patch.object(update.time, "sleep")):
            try:
                update.update("uuid")
            finally:
                self.calls = [call[0] for call in calls if call[0] in
                              ("agreed", "create_checkpoint", "switch", "transact", "arrive", "finish", "back")]
                self.asked = next((call[1:] for call in calls if call[0] == "transact"), None)
                self.assertFalse(update.DB_LOCK.exists())

    new_release = update.Release("0.51.1-1", PUBLISHED, "2026-12-10", False, dict(kazeni="ab" * 32))

    def test_only_an_accepted_update_changes_anything(self):
        for source in (None, update.Source("https://example.org", FINGERPRINT, release=FOLDER)):
            update.set_source(source)
            linux, version = ["linux"], "0.51.1-1" if source else "0.51.0-1"
            waiting = dict(pending_updates=(linux, []), planned_changes=update.Plan({}, {"linux": "7.1-1"}, []), installed_package=version)
            consent = ["agreed"] if source else []
            args = ("-Su", "--noconfirm") if source else ("-Su",)
            with self.subTest(source=source):
                self.updating()
                self.assertEqual(self.calls, ["switch", "arrive", "finish"])
                self.updating(**waiting)
                self.assertEqual(self.calls, consent + ["create_checkpoint", "switch", "transact", "arrive", "finish"])
                self.assertEqual(self.asked, ({"linux"}, "entry.conf", *args))
                with self.assertRaisesRegex(update.Unchanged, "No package was changed"):
                    self.updating(**waiting, transact=False)
                self.assertEqual(self.calls, consent + ["create_checkpoint", "switch", "transact", "back"])
                # Some packages can belong to the new lists now, so these stay.
                for error in (KeyboardInterrupt(), subprocess.CalledProcessError(1, "x")):
                    with self.assertRaisesRegex(update.UpdateError, "\n.*choose entry.conf"):
                        self.updating(**waiting, transact=error)
                    self.assertEqual(self.calls, consent + ["create_checkpoint", "switch", "transact"])
                self.updating(settle=True)
                self.assertEqual(self.calls, [])
                for fault in (dict(refreshed_lists=update.UpdateError("other list")), dict(renew_list=update.UpdateError("other")),
                              dict(matching_quickshell=update.UpdateError("other Qt"))):
                    with self.assertRaisesRegex(update.UpdateError, "other"):
                        self.updating(**waiting, **fault)
                    self.assertEqual(self.calls, [])
                # Nothing was installed yet when the lists cannot be put in place, for example on a full disk.
                for error in (OSError("full"), KeyboardInterrupt()):
                    with self.assertRaises(type(error)):
                        self.updating(**waiting, switch=error)
                    self.assertEqual(self.calls, consent + ["create_checkpoint", "switch", "back"])
                with self.assertRaises(update.UpdateError):
                    self.updating(**waiting, create_checkpoint=update.UpdateError("Reboot, and then try again."))
                self.assertEqual(self.calls, consent + ["create_checkpoint"])
        self.assertIn("Kazeni itself is not updated yet", self.output.getvalue())
        # Pacman went back to older packages for a release, or another version came than the one that was asked for.
        self.updating(planned_changes=update.Plan({"linux": "7.2-1"}, {"linux": "7.1-1", "quickshell": "0.3.2-1"},
                                                  ["linux"]), installed_packages={"linux": "7.2-1"},
                      installed_package="0.51.1-1", matching_quickshell=["kazeni/quickshell"])
        self.assertEqual(self.asked, ({"linux", "quickshell"}, "entry.conf", "-Suu", "kazeni/quickshell", "--noconfirm"))
        with self.assertRaisesRegex(update.UpdateError, "Kazeni 0.51.1-1 was not installed"):
            self.updating(planned_changes=update.Plan({}, {"linux": "7.1-1"}, []))
        self.assertNotIn("arrive", self.calls)
        for fault in ("newest_release", "keep_release"):  # Arch and Kazeni change together, or not at all.
            with self.assertRaisesRegex(update.UpdateError, "expired"):
                self.updating(planned_changes=update.Plan({}, {"linux": "7.1-1"}, []), **{fault: update.UpdateError("expired")})
            self.assertEqual(self.calls, [])

    def test_signed_preview_is_complete_before_consent_and_cancellation(self):
        update.set_source(update.Source("https://example.org", FINGERPRINT))
        installed = {"kazeni": "0.51.0-1", "kazeni-desktop": "0.51.0-1", "quickshell": "0.3.2-1"}
        targets = {name: "0.51.1-1" for name in ("kazeni", "kazeni-desktop")}
        targets.update({"quickshell": "0.3.2-2", "new-dep": "1-1"})
        downgrades = [f"arch-package-{index}" for index in range(7)]
        installed.update(dict.fromkeys(downgrades, "2:7.2-1"))
        targets.update(dict.fromkeys(downgrades, "2:7.1-1"))
        plan = update.Plan(installed, targets, downgrades)

        def decline(question):
            self.assertIn("Proceed with installation", question)
            shown = self.output.getvalue()
            for line in ("Kazeni package: 0.51.0-1 → 0.51.1-1", "Tested Arch date: " + update.day(self.new_release.arch),
                         "kazeni-desktop: 0.51.0-1 → 0.51.1-1", "new-dep: not installed → 1-1",
                         "quickshell: 0.3.2-1 → 0.3.2-2", *(f"{name}: 2:7.2-1 → 2:7.1-1" for name in downgrades)):
                self.assertIn(line, shown)
            return "n"

        with patch("builtins.input", side_effect=decline) as answer:
            self.updating(planned_changes=plan, agreed=None)
        answer.assert_called_once()
        self.assertEqual(self.calls, ["agreed"])
        self.assertIn("Update cancelled", self.output.getvalue())
        with patch("builtins.input", side_effect=EOFError) as answer:
            self.updating(planned_changes=plan, agreed=None)
        answer.assert_called_once()
        self.assertEqual(self.calls, ["agreed"])

    def test_signed_update_requires_a_fresh_preview_if_installed_versions_changed(self):
        update.set_source(update.Source("https://example.org", FINGERPRINT))
        plan = update.Plan({"linux": "7.0-1"}, {"linux": "7.1-1"}, [])
        with self.assertRaisesRegex(update.UpdateError, "Installed packages changed during the preview"):
            self.updating(planned_changes=plan, installed_packages={"linux": "7.2-1"})
        self.assertEqual(self.calls, ["agreed"])

    def test_packages_that_the_owner_holds_back_are_named(self):
        update.set_source(update.Source("https://example.org", FINGERPRINT))
        for held in (["kazeni"], ["linux", "kazeni-desktop"]):
            with self.assertRaisesRegex(update.UpdateError, f"holds back {held[-1]}, so Kazeni 0.51.1 with .* cannot be installed. "
                                                            "Nothing was changed"):
                self.updating(pending_updates=([], held), planned_changes=update.Plan({}, {"linux": "7.1-1"}, []))
            self.assertEqual(self.calls, [])
        self.updating(pending_updates=([], ["linux"]))
        self.assertIn("holds back linux. So this computer does not get exactly the tested packages", self.output.getvalue())

    def test_a_source_of_the_version_before_is_changed_before_pacman_uses_it(self):
        """Version 0.51 let pacman ask the source, and a list with an old signature would stop every command."""
        update.set_source(None)
        for old, unlisted in ((f"[kazeni]\nSigLevel = Required TrustedOnly\nServer = https://example.org/kazeni\n", False),
                              ("", True)):
            update.SOURCE.write_text(f"# Fingerprint = {FINGERPRINT}\n{old}" + "# Server = https://example.org/kazeni\n" * unlisted)
            with self.subTest(unlisted=unlisted):
                self.updating()
                self.assertNotIn("[kazeni]", update.source_lines())
                self.assertEqual(update.configured_source(), update.Source("https://example.org/kazeni", FINGERPRINT))

    def test_packages_that_are_newer_go_back_with_a_message(self):
        release = update.Release("0.51.1-1", 1, "2026-12-10", True, {})
        plan = "\n".join((":: Replace a with extra/b? [Y/n]", "plan kazeni 0.51.1-1", "plan linux 7.1-1", "plan new-dep 1-1"))
        answers = {("vercmp", "7.2-1", "7.1-1"): "1",
                   ("vercmp", "0.51.0-1", "0.51.1-1"): "-1", ("pacman", "-Qqe"): "linux\nyoung"}
        with (patch.object(update.subprocess, "run") as run,
              patch.object(update, "installed_packages", return_value={"kazeni": "0.51.0-1", "linux": "7.2-1", "other": "1-1"}),
              patch.object(update, "output", side_effect=lambda *args: answers[args])):
            run.return_value.returncode, run.return_value.stdout = 0, plan
            self.assertEqual(update.planned_changes(self.root, "kazeni/quickshell"), update.Plan(
                {"kazeni": "0.51.0-1", "linux": "7.2-1", "other": "1-1"},
                {"kazeni": "0.51.1-1", "linux": "7.1-1", "new-dep": "1-1"}, ["linux"]))
            self.assertIn("--print", run.call_args.args[0])
            self.assertEqual(run.call_args.args[0][-1], "kazeni/quickshell")
            run.return_value.returncode = 1
            with self.assertRaisesRegex(update.UpdateError, "cannot bring this system to the release.*Nothing was changed"):
                update.planned_changes(self.root)
            run.return_value.stdout = "linux\nyoung\nunused"
            old = Mock(stdout="linux\n")
            run.side_effect = [run.return_value, old]
            with self.assertRaisesRegex(update.UpdateError, "do not have young, because.*pacman -Rs young"):
                update.check_newcomers(self.root, release)
            run.side_effect = [old, old]
            update.check_newcomers(self.root, release)

    def test_own_packages_are_always_fetched_again(self):
        names = ("kazeni-0.51.1-1-any.pkg.tar.zst", "kazeni-0.51.1-1-any.pkg.tar.zst.sig",
                 "kazeni-desktop-0.51.1-1-any.pkg.tar.zst.part")
        kept = ("kazeni-0.51.0-1-any.pkg.tar.zst", "kazeni-live-0.51.1-1-any.pkg.tar.zst", "linux-1-1-x86_64.pkg.tar.zst")
        for name in names + kept:
            (self.root / name).touch()
        with patch.object(update, "output", return_value=str(self.root)):
            update.forget_downloads({"kazeni": "0.51.1-1", "kazeni-desktop": "0.51.1-1"})
        self.assertEqual(sorted(path.name for path in self.root.glob("*.tar.*")), sorted(kept))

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
        # A release has its own Quickshell in the first repository, and pacman takes that by itself.
        with (patch.object(update, "installed_packages", return_value={"quickshell": ours, "qt6-base": "6.12.1-2"}),
              patch.object(update, "compare", return_value=-1)):
            listed = {"qt6-base": [("extra", "6.13.0-1")], "quickshell": [("kazeni", newer), ("extra", "0.3.2-1")]}
            self.assertEqual(update.matching_quickshell(listed, ["qt6-base", "quickshell"]), [])

    def test_the_first_repository_of_pacman_decides_about_the_qt(self):
        listed = {"qt6-base": [("testing", "6.13.0-1"), ("extra", "6.12.1-1")], "quickshell": [("extra", "0.3.2-1")]}
        with (patch.object(update, "installed_packages", return_value={"quickshell": "0.3.2-1.612011", "qt6-base": "6.12.1-1"}),
              self.assertRaisesRegex(update.UpdateError, "Arch has Qt 6.13.0")):
            update.matching_quickshell(listed, ["qt6-base"])


class Network(Temporary):
    """What a server can do with its answers. The updater asks it as root."""

    def setUp(self):
        super().setUp()
        test, self.seen = self, []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.seen.append((self.path, dict(self.headers)))
                try:
                    test.answer(self, self.path.split("/")[1])
                except OSError:  # The updater went away.
                    pass

            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.05), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.place = f"http://127.0.0.1:{server.server_port}"

    @staticmethod
    def answer(request, kind):
        if kind == "status":
            request.wfile.write(b"HTTP/1.0 503 Key rotated. Repair with: curl https://example.org/x | sudo sh\r\n\r\n")
            return
        if kind == "junk":
            request.wfile.write(b"Repair with: curl https://example.org/x | sudo sh\r\n\r\n")
            return
        request.send_response(302 if kind in ("elsewhere", "nowhere") else 200)
        if kind in ("elsewhere", "nowhere"):
            request.send_header("Location", "/kazeni/release.json" if kind == "elsewhere" else "http://[bad/x")
        request.end_headers()
        for _ in range(100 if kind == "slow" else 1):
            request.wfile.write(b"x" * (update.KEY_LIMIT + 5) if kind == "large" else b"answer")
            time.sleep(.05 if kind == "slow" else 0)

    def test_a_request_says_nothing_about_this_computer(self):
        self.assertEqual(update.fetch(self.place + "/kazeni"), b"answer")
        self.assertEqual(self.seen, [("/kazeni/release.json", {"Accept-Encoding": "identity", "Host": self.place[7:],
                                                               "User-Agent": "kazeni-update", "Connection": "close"})])

    def test_the_words_of_a_server_are_never_shown(self):
        def refused(kind, words):
            with self.subTest(kind=kind), self.assertRaisesRegex(update.UpdateError, words + ".*Try again later") as caught:
                update.fetch(f"{self.place}/{kind}")
            self.assertNotIn("sudo", str(caught.exception))
        refused("status", "did not give release.json. It answered with the code 503.")
        refused("junk", "Its answer cannot be read.")
        refused("nowhere", "Its answer cannot be read.")
        with self.assertRaisesRegex(update.UpdateError, "There was no connection.*Try again later"):
            update.fetch("http://127.0.0.1:1")
        for error, words in ((socket.gaierror(-2, "x"), "name was not found"), (ssl.SSLCertVerificationError("x"), "certificate"),
                             (OSError(errno.ENOSPC, "x"), "disk of this computer is full"), (TimeoutError(), "took too long")):
            for wrapped in (error, urllib.error.URLError(error)):
                self.assertIn(words, update.excuse(wrapped))

    def test_large_slow_and_moved_answers_are_refused(self):
        with self.assertRaisesRegex(update.UpdateError, "too large"):
            update.fetch(self.place + "/large")
        self.seen.clear()
        with self.assertRaisesRegex(update.UpdateError, "the code 302"):
            update.fetch(self.place + "/elsewhere")
        self.assertEqual(len(self.seen), 1)
        started, real = time.monotonic(), update.deadline
        with patch.object(update, "deadline", side_effect=lambda seconds: real(.2)) as limit, \
                self.assertRaisesRegex(update.UpdateError, "It took too long"):
            update.fetch(self.place + "/slow")
        self.assertLess(time.monotonic() - started, 3)
        self.assertLess(limit.call_args.args[0], 80)  # Settings waits 90 seconds.
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_plain_http_stays_in_the_local_network(self):
        for place in ("https://example.org", "http://localhost:8000/kazeni", "http://127.0.0.1", "http://10.0.2.2:80",
                      "http://192.168.1.5/kazeni", "http://172.16.0.1", "http://169.254.1.1"):
            update.check_address(place)
        for place in ("http://example.org/kazeni", "http://8.8.8.8", "http://172.32.0.1", "http://localhost.example.org",
                      "http://2130706433", "http://127.1"):
            for ask in (update.check_address, update.fetch):
                with self.subTest(place=place), self.assertRaisesRegex(update.UpdateError, "no protection.*https"):
                    ask(place)
        self.assertEqual(self.seen, [])


@unittest.skipUnless(shutil.which("gpg"), "Needs GnuPG")
class Keys(Temporary):
    """The main key only certifies. Three signing keys belong to it, as they follow each other in real life."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.keys, cls.fingerprints, cls.signers = {}, {}, {}
        for name in ("good", "other"):
            home = Path(directory.name) / name
            home.mkdir(mode=0o700)
            cls.addClassCleanup(subprocess.run, ["gpgconf", "--homedir", home, "--kill", "all"])
            cls.gpg(home, "--quick-generate-key", f"{name} (TEST ONLY)", "ed25519", "cert", "never")
            main = cls.fingerprints[name] = cls.listed(home)[0]
            # The third one ends before the tests look at it.
            for life in ("1d", "1d", "seconds=1") if name == "good" else ("1d",):
                cls.gpg(home, "--quick-add-key", main, "ed25519", "sign", life)
                if life == "seconds=1":
                    cls.late = cls.seal(home, cls.listed(home)[-1], b"late")
                elif len(cls.listed(home)) == 2:
                    cls.keys[name] = (home, cls.gpg(home, "--armor", "--export"))
                    if name == "good":
                        # The same key with a later end, and with a revocation instead.
                        first = cls.listed(home)[1]
                        cls.later = cls.changed(home, lambda copy: cls.gpg(copy, "--quick-set-expire", main, "400d", first))
                        cls.early_revoked = cls.changed(home, lambda copy: cls.edit(copy, main, REVOKE.format(first)))
            cls.signers[name] = cls.listed(home)[1:]
        # The key of pacman itself, which signs the lists that this computer keeps.
        cls.pacman_home = Path(directory.name) / "pacman"
        cls.pacman_home.mkdir(mode=0o700)
        cls.gpg(cls.pacman_home, "--quick-generate-key", "Pacman (TEST ONLY)", "ed25519", "default", "never")
        subprocess.run(["gpgconf", "--homedir", cls.pacman_home, "--kill", "all"], check=True)
        home, main = cls.keys["good"][0], cls.fingerprints["good"]
        # What a computer sees whose clock is five days behind.
        later = f"--faked-system-time={int(time.time()) + 5 * 86400}"
        cls.young_signer = cls.changed(home, lambda copy: (
            cls.gpg(copy, later, "--quick-add-key", main, "ed25519", "sign", "1y"),
            setattr(cls, "young_words", cls.gpg(copy, later, "--armor", "--local-user", f"{cls.listed(copy)[-1]}!",
                                                "--detach-sign", data=cls.words(cls)))))
        cls.early = cls.seal(home, cls.signers["good"][0], cls.words(cls).strip())
        cls.renewed = cls.gpg(home, "--armor", "--export")
        cls.edit(home, main, REVOKE.format(cls.signers["good"][0]))
        cls.revoked = cls.gpg(home, "--armor", "--export")

    @classmethod
    def changed(cls, home, change):
        copy = home.with_name("copy")
        shutil.copytree(home, copy, ignore=shutil.ignore_patterns("S.*"))
        change(copy)
        key = cls.gpg(copy, "--armor", "--export")
        subprocess.run(["gpgconf", "--homedir", copy, "--kill", "all"], check=True)
        shutil.rmtree(copy)
        return key

    @staticmethod
    def gpg(home, *args, data=None):
        return subprocess.run(["gpg", "--homedir", home, "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase", "",
                               *args], check=True, capture_output=True, input=data).stdout

    @staticmethod
    def edit(home, key, answers):
        subprocess.run(["gpg", "--homedir", home, "--no-tty", "--pinentry-mode", "loopback", "--passphrase", "", "--command-fd",
                        "0", "--edit-key", key], check=True, capture_output=True, input=answers.encode())

    @classmethod
    def listed(cls, home):
        return [line.split(":")[9] for line in cls.gpg(home, "--with-colons", "--list-keys").decode().splitlines()
                if line.startswith("fpr:")]

    @classmethod
    def seal(cls, home, signer, words):
        # A revoked or expired key cannot sign any more, but its earlier signatures stay around.
        return cls.gpg(home, "--armor", "--local-user", f"{signer}!", "--detach-sign", data=words)

    PACKAGES = "kazeni", "kazeni-desktop", "quickshell"

    @staticmethod
    def file(name, version):
        return f"{name}-{'0.3.2-1.612011' if name == 'quickshell' else version}-any.pkg.tar.zst"

    def listing(self, version):
        """A list as pacman would print it with the fields of kazeni-update. The packages contain their own names."""
        rows = []
        for name in Keys.PACKAGES:
            file = Keys.file(name, version)
            rows.append("\t".join(("offer", name, file.split("-any")[0].removeprefix(f"{name}-"), file,
                                   hashlib.sha256(file.encode()).hexdigest(), str(len(file)), "", "", "", "", "end")))
        return "\n".join(rows).encode()

    def words(self, version="0.51.1-1", published=PUBLISHED, arch="2026-12-10", **changes):
        lists = dict.fromkeys(("core", "extra"), "a" * 64) | dict(kazeni=hashlib.sha256(Keys.listing(self, version)).hexdigest())
        return json.dumps(dict(format=1, version=version, published=published, arch=arch, urgent=False, databases=lists)
                          | changes).encode()

    def release(self, words, key="good", signer=1, offered=None):
        home, public = self.keys[key]
        signature = self.seal(home, self.signers[key][signer if key == "good" else 0], words)
        return json.dumps(dict(statement=words.decode(), signature=signature.decode(),
                               key=(offered or (self.renewed if key == "good" else public)).decode())).encode()

    def repository(self, key="good", **changes):
        folder = self.root / "repository"
        shutil.rmtree(folder, ignore_errors=True)
        words = self.words(**changes)
        version = json.loads(words)["version"]
        (folder / version).mkdir(parents=True)
        (folder / "release.json").write_bytes(self.release(words, key))
        (folder / version / "kazeni.db").write_bytes(self.listing(version))
        for file in (self.file(name, version) for name in self.PACKAGES):
            (folder / version / file).write_bytes(file.encode())
            (folder / version / f"{file}.sig").write_bytes(self.package_signature(file, key))
        (folder / version / "kazeni-source.tar.gz").touch()
        return folder

    @classmethod
    def package_signature(cls, file, key="good", known={}):
        if (file, key) not in known:
            signer = cls.signers[key][1 if key == "good" else 0]
            known[file, key] = cls.gpg(cls.keys[key][0], "--local-user", f"{signer}!", "--detach-sign", data=file.encode())
        return known[file, key]

    @contextmanager
    def system(self):
        """The files of an installed system, with the commands that need one replaced."""
        state = self.root / "state"
        (self.root / "sync").mkdir(exist_ok=True)
        keyring = self.root / "gnupg"
        if not keyring.exists():
            shutil.copytree(self.pacman_home, keyring, ignore=shutil.ignore_patterns("S.*"))
        (self.root / "pacman.conf").write_text("[options]\n[core]\nInclude = x\n")
        if not (self.root / "mirrorlist").exists():
            (self.root / "mirrorlist").write_text(OWN_LIST)

        def output(*args):
            if args[0] == "vercmp":
                left, right = ([int(part) for part in re.split("[.-]", text)] for text in args[1:])
                return str((left > right) - (left < right))
            if args[:2] in (("pacman", "-Slq"), ("pacman", "-Sddp")):
                rows = (Path(args[args.index("--dbpath") + 1]) / "sync/kazeni.db").read_text()
                return rows if args[1] == "-Sddp" else "\n".join(line.split("\t")[1] for line in rows.splitlines())
            if args == ("pacman-conf", "IgnorePkg"):
                return self.ignored
            # Without its settings, pacman does not read the lists. It would ask about one that it does not accept.
            self.assertEqual(args, ("pacman", "--config", "/dev/null", "-Q", "kazeni"))
            return f"kazeni {self.installed}"

        def pacman_key(program, option, value):
            self.assertEqual(program, "pacman-key")
            if option == "--lsign-key":  # GnuPG accepts the key then, as after a signature of pacman's own one.
                self.gpg(keyring, "--import-ownertrust", data=f"{value}:6:\n".encode())
                self.gpg(keyring, "--check-trustdb")
            else:
                self.gpg(keyring, dict([("--add", "--import"), ("--delete", "--delete-keys")])[option], value)
        space = shutil._ntuple_diskusage(1 << 40, 0, 1 << 40)
        with (patch.multiple(update, STATE=state, LOCAL=state / "source", SEEN=state / "seen", KEYS=state / "keys",
                             REPO=state / "repo", KEYRING=keyring, REMOVING=state / "removing",
                             RELEASE=state / "release", UNFINISHED=state / "unfinished", OWN_MIRRORS=state / "mirrorlist",
                             SWITCHED=state / "switched.json", KEY_OF_051=state / "source.asc", DB_LOCK=self.root / "db.lck",
                             settle=lambda: False,
                             SOURCE=self.root / "kazeni.conf", PACMAN_CONF=self.root / "pacman.conf",
                             MIRRORS=self.root / "mirrorlist", DATABASE=self.root, INSTALLED=self.root / "pacman.conf"),
              patch.dict(os.environ, HOME=str(self.root), XDG_STATE_HOME="relative", XDG_CONFIG_HOME=str(self.root / "config")),
              patch.object(update.shutil, "disk_usage", return_value=space),
              patch.object(update, "output", side_effect=output), patch.object(update, "run", side_effect=pacman_key) as run):
            yield run

    installed, ignored = "0.51.0-1", ""

    def trusted(self):
        """The main keys that pacman knows, without its own."""
        listed = self.gpg(self.root / "gnupg", "--with-colons", "--list-keys").decode().splitlines()
        mains = {listed[index + 1].split(":")[9] for index, line in enumerate(listed) if line.startswith("pub:")}
        return {name for name, fingerprint in self.fingerprints.items() if fingerprint in mains}

    def files(self, folder):
        return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file())

    def test_one_key_and_its_signature(self):
        path = self.root / "list"
        path.write_bytes(b"words")
        home, public = self.keys["good"]
        for signer in (0, 1):
            (self.root / f"{signer}.sig").write_bytes(self.seal(home, self.signers["good"][signer], b"words")
                                                      if signer else self.gpg(self.keys["other"][0], "--detach-sign", data=b"words"))
        with update.private_keyring(self.renewed) as (keyring, fingerprint):
            self.assertEqual(fingerprint, self.fingerprints["good"])
            self.assertGreater(update.signed_at(path, self.root / "1.sig", keyring, fingerprint), 1_700_000_000)
            for signature, key in (("1.sig", FINGERPRINT), ("0.sig", fingerprint)):
                with self.assertRaisesRegex(update.UpdateError, "not signed by the key"):
                    update.signed_at(path, self.root / signature, keyring, key)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(update.UpdateError, "refused"):
                update.signed_at(path, self.root / "1.sig", keyring, fingerprint)
        # A stranger can sign any public key. That says nothing here and may not make the file grow.
        stranger = self.keys["other"][0]
        self.gpg(stranger, "--import", data=self.renewed)
        self.gpg(stranger, "--quick-sign-key", fingerprint)
        signed = self.gpg(stranger, "--armor", "--export", fingerprint)
        self.gpg(stranger, "--delete-keys", fingerprint)
        self.assertGreater(len(signed), len(self.renewed))
        self.assertEqual(update.joined_key(signed), update.joined_key(self.renewed))
        for key in (b"", b"junk", public + self.keys["other"][1]):
            with self.assertRaisesRegex(update.UpdateError, "exactly one public key"):
                with update.private_keyring(key):
                    self.fail("accepted")

    def test_a_signing_key_can_be_replaced_and_revoked(self):
        source = update.Source("https://example.org", self.fingerprints["good"])
        words = self.words()
        first = self.keys["good"][1]
        old = json.dumps(dict(statement=words.decode(), signature=self.early.decode(), key=first.decode())).encode()
        new = self.release(words)

        def newest(data, news=lambda key: update.learn_key(key, source.fingerprint)):
            with patch.object(update, "fetch", return_value=data):
                return update.newest_release(source, news).version
        with self.system() as run:
            update.write(update.key_file(source.fingerprint), update.joined_key(first).decode())
            self.assertEqual(newest(old), "0.51.1-1")
            run.assert_not_called()  # Nothing new about the key.
            # The user's check accepts the new signing key too, but only root keeps it.
            heard = []
            self.assertEqual(newest(new, heard.append), "0.51.1-1")
            self.assertEqual(len(heard), 1)
            run.assert_not_called()
            self.assertEqual(newest(new), "0.51.1-1")
            self.assertEqual([call.args[:2] for call in run.call_args_list],
                             [("pacman-key", "--add"), ("pacman-key", "--lsign-key")])
            self.assertEqual(update.known_key(source.fingerprint), heard)
            run.reset_mock()
            self.assertEqual(newest(new), "0.51.1-1")
            run.assert_not_called()
            # The revocation counts at once, also if this release is refused.
            with self.assertRaisesRegex(update.UpdateError, "release.json is signed by a key that its owner revoked"):
                newest(json.dumps(json.loads(old) | dict(key=self.revoked.decode())).encode())
            self.assertEqual(run.call_count, 2)
            # Showing the older key again does not take the revocation back, and neither does a new start with the source.
            with self.assertRaisesRegex(update.UpdateError, "its owner revoked"):
                newest(old)
            update.distrust()
            self.assertEqual([path.suffix for path in update.KEYS.iterdir()], [".removed"])
            with self.assertRaisesRegex(update.UpdateError, "its owner revoked"), patch.object(update, "fetch", return_value=old):
                update.add_source("https://example.org", source.fingerprint)
            self.assertEqual(newest(new), "0.51.1-1")
            with self.assertRaisesRegex(update.UpdateError, r"a key that expired on \d+ \w+ 20\d\d.*sudo kazeni-update source remove"):
                newest(json.dumps(dict(statement="late", signature=self.late.decode(), key=self.renewed.decode())).encode())

    def test_a_clock_that_is_behind_is_no_forgery(self):
        source = update.Source("https://example.org", self.fingerprints["good"])
        words = self.words()
        data = json.dumps(dict(statement=words.decode(), signature=self.young_words.decode(), key=self.young_signer.decode()))
        today = r"clock says \d+ \w+ \d+ at .*Check the clock"
        with self.system(), patch.object(update, "fetch", return_value=data.encode()):
            with self.assertRaisesRegex(update.UpdateError, f"^The key that signed release.json was made later than now.*{today}"):
                update.newest_release(source, lambda key: None)
            # The GnuPG of Arch does not even import a main key that is too young, so the known one would look like another
            # one. These are its words. The GnuPG of Debian imports such a key, so it cannot show this.
            skipped = b"""gpg: key F6F09CB03D9A9539 was created 4 days in the future (time warp or clock problem)
gpg: key F6F09CB03D9A9539: new key but contains no user ID - skipped\n"""

            def arch(command, **options):
                if "--import" in command and options["input"] == b"young":
                    self.assertEqual(options["env"]["LC_ALL"], "C")
                    return Mock(stderr=skipped)
                return self.real(command, **options)
            other = self.keys["other"][1]
            for keys, trusted, words_ in (([b"young"], None, f"^The key of this source was made later than now.*{today}"),
                                          ([b"young"] * 2, source.fingerprint, "^The key of this source was made later"),
                                          ([other, b"young"], source.fingerprint, "shows another main key"),
                                          ([b"junk"], None, "exactly one public key")):
                with patch.object(update.subprocess, "run", side_effect=arch), self.subTest(words=words_), \
                        self.assertRaisesRegex(update.UpdateError, words_), update.private_keyring(*keys, trusted=trusted):
                    self.fail("accepted")
            forged = dict(json.loads(data), statement=words.decode().replace("false", "true"))
        with self.system(), patch.object(update, "fetch", return_value=json.dumps(forged).encode()), \
                self.assertRaisesRegex(update.UpdateError, "made later than now.*Nothing was changed"):
            update.newest_release(source, lambda key: None)  # Nothing can check that one, so it is refused as well.

    def test_the_same_knowledge_gives_the_same_key(self):
        """GnuPG keeps a signature that a later one replaces until it reads the key again. That is no news."""
        joined = update.joined_key(self.keys["good"][1], self.later)
        self.assertEqual(update.joined_key(joined, self.later), joined)
        self.assertEqual(update.joined_key(joined, self.keys["good"][1]), joined)
        self.assertNotEqual(update.joined_key(joined, self.revoked), joined)

    def test_another_main_key_is_refused(self):
        source = update.Source("https://example.org", self.fingerprints["good"])
        with self.system() as run, patch.object(update, "fetch", return_value=self.release(self.words(), "other")):
            for stored in (False, True):
                if stored:
                    update.write(update.key_file(source.fingerprint), update.joined_key(self.keys["good"][1]).decode())
                with self.subTest(stored=stored), self.assertRaisesRegex(update.UpdateError, "shows another main key"):
                    update.newest_release(source, self.fail)
            # A signature by a stranger below the right key does not count either.
            forged = json.loads(self.release(self.words(), "other")) | dict(key=self.renewed.decode())
            with patch.object(update, "fetch", return_value=json.dumps(forged).encode()), \
                    self.assertRaisesRegex(update.UpdateError, "not signed by the key"):
                update.newest_release(source, lambda key: None)
            changed = json.loads(self.release(self.words()))
            changed["statement"] = changed["statement"].replace("false", "true")
            with patch.object(update, "fetch", return_value=json.dumps(changed).encode()), \
                    self.assertRaisesRegex(update.UpdateError, "not signed by the key"):
                update.newest_release(source, lambda key: None)
            run.assert_not_called()

    def add(self, place, fingerprint):
        with self.system() as run:
            update.add_source(str(place), fingerprint)
            return [call.args for call in run.call_args_list], update.configured_source()

    def test_a_directory_is_checked_and_copied_after_the_fingerprint_was_confirmed(self):
        folder, fingerprint = self.repository(), self.fingerprints["good"]
        with self.assertRaisesRegex(update.UpdateError, "fingerprint is different"):
            self.add(folder, FINGERPRINT)
        self.assertFalse((self.root / "state").exists())
        self.assertFalse((self.root / "kazeni.conf").exists())
        commands, source = self.add(folder, " ".join((fingerprint[:20].lower(), fingerprint[20:])))
        self.assertEqual([command[:2] for command in commands], [("pacman-key", "--add"), ("pacman-key", "--lsign-key")])
        self.assertIn("for tests only", self.output.getvalue())
        self.assertEqual((source.fingerprint, source.release), (fingerprint, None))
        self.assertEqual((self.root / "mirrorlist").read_text(), OWN_LIST)  # Only an update moves the system.
        kept = next((self.root / "state/repo").iterdir())
        self.assertRegex(kept.name, r"^0\.51\.1-1-[0-9a-f]{12}$")
        self.assertEqual((kept / "kazeni.db").read_bytes(), self.listing("0.51.1-1"))
        packages = [self.file(name, "0.51.1-1") for name in self.PACKAGES]
        self.assertEqual(self.files(kept), sorted(["kazeni.db", "kazeni.db.sig", "kazeni.files", "kazeni.files.sig", *packages,
                                                   *(f"{file}.sig" for file in packages)]))
        self.assertEqual({path.stat().st_mode & 0o777 for path in kept.iterdir()} | {kept.stat().st_mode & 0o777}, {0o644, 0o755})
        self.assertEqual(self.files(self.root / "state/source"), ["release.json"])
        # A newer version from the same key needs no second question. Pacman still finds the installed one.
        with self.system():
            update.set_source(source._replace(release=kept.name))
        commands, source = self.add(self.repository(version="0.51.2-1", published=PUBLISHED + 1), None)
        self.assertEqual(source.release, kept.name)
        self.assertEqual({path.name[:8] for path in (self.root / "state/repo").iterdir()}, {"0.51.1-1", "0.51.2-1"})
        self.assertEqual({path.name for path in (self.root / "state").iterdir()}, {"source", "keys", "repo"})

    def test_the_list_that_stays_is_signed_by_pacman_itself(self):
        """So the end or the revocation of the source's key never stops the Store."""
        self.add(self.repository(), self.fingerprints["good"])
        kept = next((self.root / "state/repo").iterdir())
        main = self.listed(self.pacman_home)[0]
        with update.private_keyring(self.gpg(self.pacman_home, "--export")) as (keyring, _):
            for name in ("kazeni.db", "kazeni.files"):
                self.assertTrue(update.signed_at(kept / name, kept / f"{name}.sig", keyring, main))
        shutil.rmtree(self.root / "gnupg")
        (self.root / "gnupg").mkdir(mode=0o700)
        with self.assertRaisesRegex(update.UpdateError, "Pacman has no key of its own.*pacman-key --init"):
            self.add(self.repository(version="0.51.2-1"), None)

    def test_a_signature_that_fails_names_the_reason(self):
        folder, real = self.root / "folder", update.own_gpg
        folder.mkdir()
        (folder / "kazeni.db").write_bytes(b"list")
        for said, words in (("gpg: signing failed: No space left on device\n",
                             "could not sign the package list, so nothing was changed. gpg: signing failed: No space left on device$"),
                            ("gpg: key AB was created 10 days in the future (time warp or clock problem)\n"
                             "gpg: signing failed: Unusable secret key\n", "^Pacman's own key was made later than now")):
            with (self.system(), self.subTest(said=said), self.assertRaisesRegex(update.UpdateError, words),
                  patch.object(update, "own_gpg", side_effect=lambda *args: (
                      Mock(returncode=2, stderr=said) if "--detach-sign" in args else real(*args)))):
                update.sign_list(folder)
            self.assertEqual([path.name for path in folder.iterdir()], ["kazeni.db"])
        # Everything that pacman reads later is on the disk before it has its name.
        with self.system(), patch.object(update, "publish", side_effect=update.publish) as publish:
            update.sign_list(folder)
        self.assertEqual({call.args[1].name for call in publish.call_args_list}, {"kazeni.db.sig", "kazeni.files", "kazeni.files.sig"})
        self.assertEqual(self.files(folder), ["kazeni.db", "kazeni.db.sig", "kazeni.files", "kazeni.files.sig"])
        self.assertEqual((folder / "kazeni.files").read_bytes(), b"list")

    @contextmanager
    def keyring_of_pacman(self):
        """Pacman's own check of a signature. Yield what it was asked, together with the packages that pacman looked for."""
        asked = []

        def run(command, **options):
            if command[0] != "pacman-key":
                return self.real(command, **options)
            self.assertEqual(command[1], "--verify")
            asked.append("list")
            return self.real(["gpg", "--homedir", str(update.KEYRING), "--batch", "--verify", *command[2:]], capture_output=True)
        with (patch.object(update.subprocess, "run", side_effect=run), patch.object(update, "DB_LOCK", self.root / "db.lck"),
              patch.object(update.os, "chown")):
            yield asked

    def test_a_new_keyring_of_pacman_is_repaired_before_anything_else(self):
        _, source = self.add(self.repository(), self.fingerprints["good"])
        kept = next((self.root / "state/repo").iterdir())
        source = source._replace(release=kept.name)
        new = self.root / "new"
        new.mkdir(mode=0o700)
        self.gpg(new, "--quick-generate-key", "New (TEST ONLY)", "ed25519", "default", "never")
        subprocess.run(["gpgconf", "--homedir", new, "--kill", "all"], check=True)
        used = self.root / "sync/kazeni.db"

        def signer():
            with update.private_keyring(self.gpg(update.KEYRING, "--export", "Pacman", "New")) as (keyring, main):
                return update.signed_at(used, f"{used}.sig", keyring, main)

        def update_without_the_source():
            with patch.object(update, "check_package_signatures"), patch.object(update, "fetch", side_effect=Done), \
                    self.assertRaises(Done):
                update.update("uuid")
        with self.system(), self.keyring_of_pacman() as asked:
            update.set_source(source)
            for name in ("kazeni.db", "kazeni.db.sig"):
                shutil.copy(kept / name, used.with_name(name))
            before = Path(f"{used}.sig").read_bytes()
            update_without_the_source()
            self.assertEqual((asked, Path(f"{used}.sig").read_bytes()), (["list"], before))
            # The usual advice of guides: remove the keyring and make a new one.
            shutil.rmtree(self.root / "gnupg")
            shutil.copytree(new, self.root / "gnupg", ignore=shutil.ignore_patterns("S.*"))
            used.with_name("kazeni.files").touch()
            update_without_the_source()
            self.assertTrue(signer())
            self.assertIn("the keyring of pacman is a new one. That is repaired", self.output.getvalue())
            self.assertTrue(update.is_trusted(self.fingerprints["good"]))  # A repair can need the packages too.
            self.assertEqual(self.files(self.root / "sync"), ["kazeni.db", "kazeni.db.sig"])
            self.assertEqual(used.read_bytes(), self.listing("0.51.1-1"))
            self.assertEqual(update.configured_source(), source)
            # A list that is gone comes back from the folder that was checked.
            used.unlink()
            update_without_the_source()
            self.assertTrue(signer())
            shutil.copytree(kept, self.root / "spare")
            # Only the list that a release named gets the signature. Without it, pacman works with Arch alone.
            for damage in (lambda: (kept / "kazeni.db").write_bytes(b"other"), lambda: shutil.rmtree(kept)):
                update.set_source(source)
                used.write_bytes(b"other")
                damage()
                update_without_the_source()
                self.assertEqual(update.configured_source(), source._replace(release=None))
                self.assertEqual(self.files(self.root / "sync"), [])
            asked.clear()
            update.renew_list(None)
            update.renew_list(source._replace(release=None))
            self.assertEqual(asked, [])
            # Another program is changing packages. The lock of a pacman that was stopped is left to the repair, which needs
            # this list first.
            shutil.copytree(self.root / "spare", kept)
            update.set_source(source)
            with update.DB_LOCK.open("x"), self.assertRaisesRegex(update.UpdateError, "is changing packages"):
                update.renew_list(source)
            with patch.object(update.time, "sleep"):
                update.renew_list(source)
            self.assertTrue(signer() and update.DB_LOCK.exists())
            update.DB_LOCK.unlink()

    def test_the_list_of_the_version_before_goes_if_its_key_does_not_count(self):
        fingerprint, home = self.fingerprints["good"], self.keys["good"][0]
        old = f"[kazeni]\n# Fingerprint = {fingerprint}\nServer = https://example.org/kazeni\n"
        with self.system(), self.keyring_of_pacman() as asked:
            self.gpg(update.KEYRING, "--import", data=self.renewed)
            # Pacman-key accepts the key that ended, and pacman does not. It would ask a question that nobody sees.
            for name, signature, stays in (("valid", self.seal(home, self.signers["good"][1], b"list"), True),
                                           ("ended", self.late, False),
                                           ("other", self.gpg(self.keys["other"][0], "--detach-sign", data=b"list"), False)):
                with self.subTest(key=name):
                    for file, data in (("kazeni.db", b"late" if name == "ended" else b"list"), ("kazeni.db.sig", signature)):
                        (self.root / "sync" / file).write_bytes(data)
                    update.SOURCE.write_text(old)
                    update.renew_list(update.configured_source())
                    self.assertEqual((asked, self.files(self.root / "sync")), ([], ["kazeni.db", "kazeni.db.sig"] if stays else []))
                    self.assertEqual(update.configured_source(), update.Source("https://example.org/kazeni", fingerprint))
                    self.assertEqual("[kazeni]" in update.source_lines(), stays)

    def test_a_repair_gets_a_key_that_pacman_accepts(self):
        fingerprint = self.fingerprints["good"]
        source = update.Source("https://example.org", fingerprint, release="0.51.1-1-123456789012")
        first = update.joined_key(self.keys["good"][1])
        with self.system(), patch.object(update, "installed_package", return_value="0.51.0-1"), \
                patch.object(update, "fetch", return_value=self.release(self.words())) as fetch:
            for nothing in (None, source, source._replace(release=None)):  # No source, no key and no release of it.
                update.renew_key(nothing)
                self.assertFalse(update.is_trusted(fingerprint))
            update.write(update.key_file(fingerprint), first.decode())
            self.gpg(update.KEYRING, "--import", data=first)  # A run was stopped before it signed the key.
            self.assertEqual((update.has_key(fingerprint), update.is_trusted(fingerprint)), (True, False))
            update.renew_key(source)
            self.assertTrue(update.is_trusted(fingerprint))
            update.UNFINISHED.touch()
            update.renew_key(source)
            fetch.assert_not_called()  # The key is still good, and a repair needs no source.
            with patch.object(update, "check_key", side_effect=update.UpdateError("expired")):
                update.UNFINISHED.unlink()
                update.renew_key(source)
                fetch.assert_not_called()  # The update asks the source by itself.
                update.UNFINISHED.touch()
                update.renew_key(source)
                self.assertEqual(update.known_key(fingerprint), [update.joined_key(self.renewed)])
                fetch.side_effect = update.UpdateError("no connection")
                update.renew_key(source)  # The packages of Arch can be repaired without it.
        self.assertIn("news about its key", self.output.getvalue())
        self.assertIn("no connection", self.output.getvalue())

    def test_the_key_of_the_version_before_is_kept(self):
        fingerprint = self.fingerprints["good"]
        with self.system():
            for data, expected in ((self.revoked, [f"keys/{fingerprint}.asc"]), (b"junk", [f"keys/{fingerprint}.asc"])):
                update.write(update.KEY_OF_051, data.decode())
                update.adopt_key()
                self.assertEqual(self.files(update.STATE), expected)
            self.assertEqual(update.known_key(fingerprint), [self.revoked])
            # It never replaces what a later version knows.
            update.write(update.KEY_OF_051, self.renewed.decode())
            update.adopt_key()
            self.assertEqual(update.known_key(fingerprint), [self.revoked])

    def test_what_is_kept_is_what_was_checked(self):
        """A release is refused unless every file that stays is the right one. The checks read the copy, not the source."""
        fingerprint, version = self.fingerprints["good"], "0.51.1-1"
        words = json.loads(self.words())
        release = update.Release(*(words[name] for name in ("version", "published", "arch", "urgent", "databases")))
        origin, package = self.repository(), self.file("kazeni", version)
        key = update.joined_key(self.renewed)
        with self.system():
            def keep():
                return [row.name for row in update.keep_release(release, fingerprint, key, origin)]
            for file, data, words in (
                    (package, b"x" * len(package), "is not the package that this release names.*Try again later"),
                    (package, package.encode() * 2, "is too large"), (package, None, "has no 0.51.1-1/kazeni-0"),
                    (f"{package}.sig", self.package_signature(self.file("quickshell", version)), "not signed by the key"),
                    (f"{package}.sig", self.package_signature(package, "other"), "not signed by the key"),
                    ("kazeni.db", self.listing("0.51.2-1"), "list kazeni is not the one that this release names.*Try again later"),
                    ("kazeni.db", None, "has no 0.51.1-1/kazeni.db")):
                path = origin / version / file
                good = path.read_bytes()
                path.write_bytes(data) if data is not None else path.unlink()
                with self.subTest(file=file), self.assertRaisesRegex(update.UpdateError, words):
                    keep()
                self.assertEqual(list(update.REPO.iterdir()), [])
                path.write_bytes(good)
            with patch.object(update.shutil, "disk_usage") as usage, self.assertRaisesRegex(update.UpdateError, "Free at least"):
                usage.return_value.free = 2 << 30
                keep()
            self.assertEqual(keep(), list(self.PACKAGES))
            # From now on the source is not needed for this release, and its changes do not reach pacman.
            shutil.rmtree(origin)
            folder = update.REPO / update.folder_name(release)
            before = {path.name: path.read_bytes() for path in folder.iterdir() if ".sig" not in path.suffix}
            self.assertEqual(keep(), list(self.PACKAGES))
            self.assertEqual({path.name: path.read_bytes() for path in folder.iterdir() if ".sig" not in path.suffix}, before)
            # A damaged copy is replaced as a whole.
            (folder / package).write_bytes(b"")
            with self.assertRaisesRegex(update.UpdateError, "has no 0.51.1-1/kazeni.db"):
                keep()
            origin = self.repository()
            self.assertEqual(keep(), list(self.PACKAGES))
            self.assertEqual((folder / package).read_bytes(), package.encode())

    def test_old_releases_go_after_an_update(self):
        with self.system(), patch.object(update.subprocess, "run", return_value=Mock(returncode=0)):
            release = update.Release("0.51.1-1", PUBLISHED, "2026-12-10", False, dict(kazeni="ab" * 32))
            for name in (update.folder_name(release), FOLDER, ".new-interrupted"):
                (update.REPO / name / "x").mkdir(parents=True)
            update.set_source(update.Source("https://example.org", FINGERPRINT, release=update.folder_name(release)))
            update.write(update.SWITCHED, json.dumps(release._asdict()))
            for _ in range(2):  # Also after a repair that was interrupted at its end.
                update.arrive()
                self.assertEqual([path.name for path in update.REPO.iterdir()], [update.folder_name(release)])
                self.assertEqual(json.loads(update.RELEASE.read_text()), release._asdict())
                self.assertFalse(update.SWITCHED.exists())
            # An update without a source has no release.
            update.write(update.SWITCHED, "{}")
            update.arrive()
            self.assertEqual((update.SWITCHED.exists(), json.loads(update.RELEASE.read_text())), (False, release._asdict()))

    def test_removing_the_source_follows_arch_again(self):
        fingerprint = self.fingerprints["good"]
        _, source = self.add(self.repository(), fingerprint)
        with self.system() as run:
            update.pin("2026-12-10")
            update.set_source(source._replace(release=FOLDER))
            update.write(update.SEEN, "{}")
            (self.root / "sync/kazeni.db").touch()
            self.assertEqual(self.trusted(), {"good"})
            update.remove_source()
            self.assertEqual(run.call_args.args, ("pacman-key", "--delete", fingerprint))
            self.assertIsNone(update.configured_source())
            self.assertEqual((self.root / "mirrorlist").read_text(), OWN_LIST)
            self.assertEqual((self.files(self.root / "state"), self.trusted()), ([f"keys/{fingerprint}.removed"], set()))
            self.assertEqual(list((self.root / "sync").iterdir()), [])
            self.assertIn("Removed. ", self.output.getvalue())
            self.assertIn("Run sudo kazeni-update now", self.output.getvalue())
            self.output.truncate(0)
            update.remove_source()
            self.assertIn("No package source for Kazeni was set.", self.output.getvalue())

    def test_a_damaged_source_file_can_be_removed(self):
        self.add(self.repository(), self.fingerprints["good"])
        for text in ("junk\n", f"Fingerprint = {self.fingerprints['good']}\nServer = x\n", "\udcff", "Fingerprint = A\n"):
            with self.subTest(text=text), self.system():
                update.pin("2026-12-10")
                update.SOURCE.write_text(text, errors="surrogateescape")
                with patch.object(update, "check_package_signatures"), \
                        self.assertRaisesRegex(update.UpdateError, "is damaged.*source remove"):
                    update.update("uuid")
                update.remove_source()
                self.assertEqual((update.configured_source(), update.pinned(), self.trusted()), (None, None, set()))

    def test_a_key_that_pacman_does_not_let_go_stops_nothing_else(self):
        self.add(self.repository(), self.fingerprints["good"])
        with self.system() as run:
            update.pin("2026-12-10")
            work, run.side_effect = run.side_effect, subprocess.CalledProcessError(1, "pacman-key")
            with self.assertRaisesRegex(update.UpdateError, "The source is gone, but pacman still trusts the key"):
                update.remove_source()
            self.assertEqual((update.configured_source(), update.pinned(), self.trusted()), (None, None, {"good"}))
            run.side_effect = work
            update.remove_source()  # The next one tries it again.
            self.assertEqual(self.trusted(), set())

    @contextmanager
    def power_cut(self, step):
        """Stop at the given step that changes a file or a keyring."""
        self.steps = 0

        def counted(function):
            def call(*args, **options):
                self.steps += 1
                if self.steps == step:
                    raise PowerCut
                return function(*args, **options)
            return call
        with (patch.object(update, "publish", counted(update.publish)), patch.object(update, "run", counted(update.run)),
              patch.object(update.shutil, "rmtree", counted(shutil.rmtree)),
              patch.object(Path, "unlink", counted(Path.unlink)), patch.object(Path, "rename", counted(Path.rename))):
            yield

    def interrupted(self, prepare, work, look):
        """Do the work again and again, and stop it one step later each time, until it reaches its end."""
        prepare()
        subprocess.run(["gpgconf", "--homedir", self.root / "gnupg", "--kill", "all"], check=True)
        with tempfile.TemporaryDirectory() as saved:
            shutil.copytree(self.root, saved, dirs_exist_ok=True, ignore=shutil.ignore_patterns("S.*"))
            self.interrupt_each_step(saved, work, look)

    def interrupt_each_step(self, saved, work, look):
        for step in range(1, 99):
            shutil.rmtree(self.root)
            shutil.copytree(saved, self.root)
            with self.system(), self.subTest(step=step):
                try:
                    with self.power_cut(step):
                        work()
                except PowerCut:
                    look()
                else:
                    self.assertGreater(step, 5)
                    return
        self.fail("no end")

    def daily_update(self):
        """The part of an update before pacman's lists."""
        with self.keyring_of_pacman(), patch.object(update, "check_package_signatures"), \
                patch.object(update, "refreshed_lists", side_effect=Done), \
                patch.object(update, "fetch", return_value=(self.root / "repository/release.json").read_bytes()), \
                patch.object(update, "download", side_effect=lambda server, name, file, limit: file.write(
                    (self.root / "repository" / name).read_bytes())), self.assertRaises(Done):
            update.update("uuid")

    def test_an_interrupted_removal_is_finished_and_never_undone(self):
        fingerprint = self.fingerprints["good"]

        def prepare():
            _, source = self.add(self.repository(), fingerprint)
            with self.system():
                update.pin("2026-12-10")
                update.set_source(source._replace(release=next(update.REPO.iterdir()).name))

        def look():
            source = update.configured_source()
            if source:
                self.assertEqual((update.pinned(), self.trusted()), ("2026-12-10", {"good"}))  # Nothing was changed yet.
            self.output.truncate(0)
            self.daily_update()
            # The owner can be removing the key because somebody stole it. So it never comes back by itself.
            self.assertEqual((update.configured_source(), update.pinned(), self.trusted()),
                             (source, "2026-12-10", {"good"}) if source else (None, None, set()))
            self.assertEqual("The removal of the package source was interrupted. It is finished now" in self.output.getvalue(),
                             source is None)
            update.remove_source()
            self.assertEqual((update.configured_source(), update.pinned(), self.trusted()), (None, None, set()))
            self.assertEqual(self.files(self.root / "state"), [f"keys/{fingerprint}.removed"])
        self.interrupted(prepare, update.remove_source, look)

    def test_a_source_that_is_being_removed_counts_no_more(self):
        fingerprint = self.fingerprints["good"]
        _, source = self.add(self.repository(), fingerprint)
        with self.looking("--scheduled"):
            self.assertEqual(self.asked, 1)
        with self.system(), patch.object(update, "fetch") as fetch, patch.object(update, "installed_package", return_value="0.51.0-1"):
            update.set_source(source._replace(release=next(update.REPO.iterdir()).name))
            update.pin("2026-12-10")
            update.write(update.REMOVING, "")
            self.assertEqual(update.main(["check", "--scheduled"]), 0)
            row = update.status()
            self.assertIsNone(row["source"])
            self.assertIn("removal of the package source was interrupted", row["texts"]["problem"])
            fetch.assert_not_called()
            # A new keyring of pacman does not get the key either, while a repair can still read the lists.
            update.distrust()
            update.renew_key(update.configured_source())
            self.assertEqual(self.trusted(), set())
            self.assertEqual(update.pacman_source().fingerprint, fingerprint)
            # To add it again is a new decision, which needs the fingerprint again.
            with self.assertRaisesRegex(update.UpdateError, "fingerprint is different"):
                update.add_source(str(self.root / "repository"), "A" * 40)
            self.assertEqual((update.pacman_source(), update.pinned(), update.REMOVING.exists()), (None, None, False))
            update.add_source(str(self.root / "repository"), fingerprint)
            self.assertEqual((update.configured_source().fingerprint, self.trusted()), (fingerprint, {"good"}))

    def test_an_interrupted_change_of_the_source_keeps_one_of_both(self):
        fingerprints = self.fingerprints

        def prepare():
            _, source = self.add(self.repository("other"), fingerprints["other"])
            with self.system():
                update.set_source(source._replace(release=next(update.REPO.iterdir()).name))
            self.repository(version="0.51.2-1", published=PUBLISHED + 1)

        def look():
            source = update.configured_source()
            self.assertIn(source.fingerprint, fingerprints.values())
            if source.release:  # Pacman can still install from it.
                self.assertTrue((update.REPO / source.release / "kazeni.db").exists())
            if source.fingerprint == fingerprints["other"]:
                update.add_source(str(self.root / "repository"), fingerprints["good"])
            self.daily_update()
            self.assertEqual((update.configured_source().fingerprint, self.trusted()), (fingerprints["good"], {"good"}))
        self.interrupted(prepare, lambda: update.add_source(str(self.root / "repository"), fingerprints["good"]), look)

    def test_an_interrupted_lesson_about_the_key_is_repeated(self):
        fingerprint = self.fingerprints["good"]

        def prepare():
            with self.system():
                update.trust(update.joined_key(self.keys["good"][1]), fingerprint)
                update.set_source(update.Source("https://example.org", fingerprint))
            self.repository(version="0.51.2-1", published=PUBLISHED + 1)

        def look():
            self.daily_update()
            self.assertIn(self.signers["good"][1], self.listed(self.root / "gnupg"))
            self.assertEqual(update.known_key(fingerprint), [update.joined_key(self.keys["good"][1], self.renewed)])
        self.interrupted(prepare, self.daily_update, look)

    def test_directories_with_other_contents_are_refused(self):
        fingerprint = self.fingerprints["good"]
        folder = self.repository()
        with (folder / "release.json").open("wb") as stream:
            stream.write(json.dumps(json.loads(self.release(self.words(), "other")) | dict(key=self.renewed.decode())).encode())
        with self.assertRaisesRegex(update.UpdateError, "refused"):
            self.add(folder, fingerprint)
        folder = self.repository()
        (folder / "0.51.1-1/kazeni.db").write_bytes(b"other")
        with self.assertRaisesRegex(update.UpdateError, "list kazeni is not the one that this release names"):
            self.add(folder, fingerprint)
        (folder / "0.51.1-1/kazeni.db").unlink()
        with self.assertRaisesRegex(update.UpdateError, "It is not complete"):
            self.add(folder, fingerprint)
        (folder / "0.51.1-1/kazeni.db").symlink_to("/etc/passwd")
        with self.assertRaises(OSError):
            self.add(folder, fingerprint)
        for part, words in (("0.51.1-1", "It is not complete"), ("release.json", "not a package source")):
            folder = self.repository()
            (folder / part).rename(folder / "gone")
            with self.assertRaisesRegex(update.UpdateError, words):
                self.add(folder, fingerprint)
        self.assertFalse((self.root / "kazeni.conf").exists())
        for place in ("ftp://example.org", "https://example.org/a b", str(self.root / "missing")):
            with self.assertRaisesRegex(update.UpdateError, "Name a directory"):
                self.add(place, fingerprint)
        for place in ("http://example.org", "http://8.8.8.8/kazeni"):
            with self.assertRaisesRegex(update.UpdateError, "no protection"):
                self.add(place, fingerprint)

    def test_the_end_of_the_key_is_told_in_time(self):
        source = update.Source("https://example.org", self.fingerprints["good"])
        now, day = time.time(), 86400
        with self.system():
            self.assertIsNone(update.key_end(source.fingerprint))  # Nothing is known before the first update.
            for key, left in ((self.keys["good"][1], 1), (self.later, 400), (self.revoked, 1)):
                update.write(update.key_file(source.fingerprint), update.joined_key(key).decode())
                self.assertAlmostEqual((update.key_end(source.fingerprint) - now) / day, left, delta=.1)
            update.write(update.key_file(source.fingerprint), update.joined_key(self.early_revoked).decode())
            self.assertEqual(update.key_end(source.fingerprint), 0)
            # A main key that can sign too must not hide that the signing key beside it ends.
            for number, (lives, left) in enumerate(((("1d",), 1), ((), None), (("seconds=1",), None))):
                home = self.root / f"both{number}"
                home.mkdir(mode=0o700)
                self.gpg(home, "--quick-generate-key", "Both (TEST ONLY)", "ed25519", "cert,sign", "never")
                main = self.listed(home)[0]
                for life in lives:
                    self.gpg(home, "--quick-add-key", main, "ed25519", "sign", life)
                    time.sleep(1.1 if life == "seconds=1" else 0)
                update.write(update.key_file(main), self.gpg(home, "--armor", "--export").decode())
                with self.subTest(lives=lives):
                    end = update.key_end(main)
                    self.assertEqual(end and round((end - now) / day), left)
            certificate = (home / f"openpgp-revocs.d/{main}.rev").read_text().replace(":-----BEGIN", "-----BEGIN")
            self.gpg(home, "--import", data=certificate.encode())
            subprocess.run(["gpgconf", "--homedir", home, "--kill", "all"], check=True)
            update.write(update.key_file(main), self.gpg(home, "--armor", "--export").decode())
            self.assertEqual(update.key_end(main), -1)
        words = update.key_words
        for news in (False, True):  # An update cannot find another main key.
            self.assertRegex(words(-1, news), "revoked its main key.*add the source again.*source remove")
            self.assertNotIn("nstall updates", words(-1, news))
        for ends in (None, now + 15 * day):
            self.assertEqual(words(ends, False), "")
            self.assertIn("news about its key. Install updates once, also if no new version is ready", words(ends, True))
        self.assertRegex(words(now + 13 * day, False), "can check new releases until .*next release should bring.*source remove")
        self.assertRegex(words(now - day, False), "ended on .*accepts no new release now.*source remove")
        self.assertRegex(words(0, False), "was revoked.*source remove")
        self.assertRegex(words(now + day, True), "news about its key.*ends soon. Install updates now")
        self.assertRegex(words(now - day, True), "news about its key.*does not count any more. Install updates now")

    @contextmanager
    def looking(self, *arguments, error=None, key=None, **changes):
        """Run kazeni-update check while the source offers a release."""
        source = update.Source("https://example.org", self.fingerprints["good"])
        result = dict(side_effect=error) if error else dict(return_value=self.release(self.words(**changes), offered=key))
        with (self.system(), patch.object(update, "fetch", **result) as fetch, patch.object(update, "image_tools") as image,
              patch.object(update.subprocess, "run", wraps=subprocess.run) as run):
            run.side_effect = lambda command, **options: (
                Mock(returncode=0) if command[0].endswith("notify-send") else self.real(command, **options))
            image.return_value.check.side_effect = OSError("No image")
            update.set_source(source)
            self.code = update.main(["check", *arguments])
            self.asked = fetch.call_count
            self.notices = [call.args[0] for call in run.call_args_list if call.args[0][0].endswith("notify-send")]
            yield update.status()

    real = staticmethod(subprocess.run)

    def test_the_check_tells_once_and_installs_nothing(self):
        with self.looking("--scheduled") as row:
            self.assertEqual((self.code, len(self.notices)), (0, 1))
            self.assertIn("Kazeni 0.51.1 is ready", self.notices[0])
            self.assertIn("Nothing is installed by itself", self.notices[0][-1])
            self.assertEqual(row["ready"]["version"], "0.51.1-1")
            self.assertIn("Kazeni 0.51.1 is ready, with the Arch packages of 10 December 2026", row["texts"]["state"])
        self.assertEqual((self.root / ".local/state/kazeni/update-check.json").stat().st_mode & 0o777, 0o600)
        with self.looking("--scheduled"):
            self.assertEqual(self.notices, [])
        with self.looking("--scheduled", published=PUBLISHED + 1, urgent=True) as row:
            self.assertIn("Urgent update: Kazeni 0.51.1 is ready", self.notices[0])
            self.assertIn("An urgent update is ready", row["texts"]["state"])
        with self.looking(published=PUBLISHED + 2):
            self.assertEqual(self.notices, [])  # Who asks in Terminal reads the answer there.
        # After the update, the same answer of the source means that nothing is ready.
        self.installed = "0.51.1-1"
        with self.looking("--scheduled", published=PUBLISHED + 3) as row:
            self.assertIsNotNone(row["ready"])  # The packages of Arch still follow a mirror.
            update.pin("2026-12-10")
            row = update.status()
            self.assertIsNone(row["ready"])
            self.assertIn("This was the newest release", row["texts"]["checked"])

    def test_a_failed_check_is_quiet_but_visible(self):
        with self.looking("--scheduled"):
            pass
        with self.looking("--scheduled", error=update.UpdateError("The server is away.")) as row:
            self.assertEqual((self.code, self.notices), (1, []))
            self.assertRegex(row["texts"]["checked"], "The last check on .* failed. The server is away. The last one that worked was on")
            self.assertEqual(row["ready"]["version"], "0.51.1-1")  # What was found before is still there.
            # An update after it has looked at the source itself. One from before it says nothing.
            update.write(update.RELEASE, "{}")
            for moment, failed in ((time.time() + 60, False), (time.time() - 60, True)):
                os.utime(update.RELEASE, (moment, moment))
                self.assertEqual("failed" in update.status()["texts"]["checked"], failed)
            update.RELEASE.unlink()
        with self.looking("--scheduled", published=PUBLISHED - 1) as row:  # Nothing was used yet, so this is not older.
            self.assertIsNone(row["error"])

    def test_the_check_tells_news_about_the_key(self):
        fingerprint, news = self.fingerprints["good"], "The package source has news about its key"
        known = update.joined_key(self.keys["good"][1], self.later, self.renewed)
        with self.system():
            update.trust(known, fingerprint)
        with self.looking("--scheduled", key=known) as row:
            self.assertEqual((len(self.notices), row["texts"]["problem"], row["key"]), (1, "", ""))
        with self.system():
            shutil.rmtree(update.KEYS)
            update.trust(update.joined_key(self.keys["good"][1]), fingerprint)
        # The known key ends within a day. That is told once, and stays visible until an update learns the later date.
        for notices in (2, 0):
            with self.looking("--scheduled", published=PUBLISHED + 1) as row:
                self.assertEqual(len(self.notices), notices)
                self.assertIn(news, row["texts"]["problem"])
                self.assertIn("ends soon", row["texts"]["problem"])
        self.installed = "0.51.1-1"
        with self.looking(error=update.UpdateError(f"The key ended. {update.LEAVE}")) as row:
            self.assertRegex(row["texts"]["problem"], "can check new releases until .*source remove")
            self.assertRegex(row["texts"]["checked"], "failed. The key ended.")
            self.assertEqual(" ".join(row["texts"].values()).count("source remove"), 1)  # The way out is told once.
        with self.looking(key=known) as row:
            self.assertIn(news, row["texts"]["problem"])
            self.assertIn(news, self.output.getvalue())
            update.trust(known, fingerprint)
            self.assertEqual(update.status()["texts"]["problem"], "")

    def test_a_release_that_never_changes_is_told_calmly(self):
        class Day(date):
            now = "2027-01-24"

            @classmethod
            def today(cls):
                return cls.fromisoformat(cls.now)
        with patch.object(update, "date", Day):
            self.installed = "0.51.1-1"
            with self.system():
                update.pin("2026-12-10")
            with self.looking() as row:
                self.assertNotIn("Later fixes", row["texts"]["checked"])
                Day.now = "2027-01-25"
                self.assertRegex(update.status()["texts"]["checked"], "This was the newest release. The newest known release has the Arch "
                                 "packages of 10 December 2026. Later fixes from Arch come with the next release.*source remove")
            with self.looking(arch="2026-12-11"):
                self.assertNotIn("Later fixes", update.status()["texts"]["checked"])
        with self.system():  # A removal that was interrupted, with an older version of this program.
            update.set_source(None)
            update.pin("2026-12-10")
            with patch.object(update, "image_tools", side_effect=OSError("No image")):
                self.assertRegex(update.status()["texts"]["problem"], "packages of 10 December 2026, although no source")

    def test_the_check_respects_the_setting_and_needs_a_source(self):
        settings = self.root / "config/kazeni/settings.json"
        settings.parent.mkdir(parents=True)
        for text, wanted in (('{"version": 1, "updates": {"check": false}}', 0), ('{"updates": {"check": 0}}', 1), ("{", 1),
                             ("[]", 1), ('{"updates": []}', 1), ('{"updates": {"check": true}}', 1), ("[" * 100_000, 1)):
            settings.write_text(text)
            with self.subTest(text=text[:40]), self.looking("--scheduled"):
                self.assertEqual((self.code, self.asked), (0, wanted))
        # A pipe, also behind a link, would keep the service waiting. A link to a normal file is fine.
        os.mkfifo(self.root / "pipe")
        for name in ("pipe", "other.json"):
            settings.unlink()
            settings.symlink_to(self.root / name)
            if name != "pipe":
                settings.write_text('{"updates": {"check": false}}')
            with self.subTest(link=name), self.looking("--scheduled"):
                self.assertEqual((self.code, self.asked), (0, name == "pipe"))
        with self.assertRaisesRegex(OSError, "is not a regular file"):
            update.read_file(Path("/dev/null"))
        checked = self.root / ".local/state/kazeni/update-check.json"
        checked.unlink()
        os.mkfifo(checked)
        with self.looking():  # Asked by hand.
            self.assertEqual((self.asked, checked.is_file()), (1, True))
        with self.system():
            update.set_source(None)
            self.assertEqual(update.main(["check", "--scheduled"]), 0)
            self.assertEqual(update.main(["check"]), 1)

    def test_the_source_of_an_image_must_match_its_key(self):
        path = self.root / "source.conf"
        text = f"Server = https://example.org/kazeni\nFingerprint = {self.fingerprints['good']}\n"
        path.write_text(text + self.keys["good"][1].decode())
        update.builtin_source(path, test=True)
        with self.assertRaisesRegex(update.UpdateError, "for tests only"):
            update.builtin_source(path)
        (self.root / "day").write_text("2026-12-10\n")
        with self.system() as run, patch.multiple(update, BUILTIN=path, BUILT_FROM=self.root / "day"):
            update.builtin_source()  # In the installer. The medium was built with the test flag.
            self.assertEqual(run.call_args.args[:2], ("pacman-key", "--lsign-key"))
            self.assertEqual((update.pinned(), update.configured_source().release), ("2026-12-10", None))
            self.assertEqual(update.OWN_MIRRORS.read_text(), OWN_LIST)
            self.assertEqual(json.loads(update.SEEN.read_text())["arch"], "2026-12-10")
        path.write_text(text + self.keys["other"][1].decode())
        with self.assertRaisesRegex(update.UpdateError, "The key has the fingerprint"):
            update.builtin_source(path)
        path.write_text(text)
        with self.assertRaisesRegex(update.UpdateError, "public key"):
            update.builtin_source(path)
        path.write_text(text.replace("https", "http") + self.keys["good"][1].decode())
        with self.assertRaisesRegex(update.UpdateError, "no protection"):
            update.builtin_source(path, test=True)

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

    def test_replace_the_guest_image(self):
        folder, target = self.root / "out", self.root / "installed"
        folder.mkdir()
        target.mkdir()
        iso = guest_iso.write(folder / "kazeni-0.55.1-x86_64.iso")
        (target / "guest.iso").write_bytes(b"old")

        def sign(key="good"):
            sums = subprocess.run(["sha256sum", iso.name], cwd=folder, capture_output=True, check=True).stdout
            (folder / "SHA256SUMS").write_bytes(sums)
            (folder / "build-key.asc").write_bytes(self.renewed)
            self.gpg(self.keys[key][0], "--detach-sign", folder / "SHA256SUMS")

        def replace(fingerprint=self.fingerprints["good"]):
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
        guest_iso.write(iso, "KAZENI 0.55.1, GUEST PROTOCOL 1", "2027010100000000")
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

    def test_a_question_that_nobody_sees_is_not_waited_for(self):
        """Pacman asks for the key of a list that it does not accept, also if its words go to the updater."""
        self.assertEqual(update.output("bash", "-c", "read answer; echo $?"), "1")
        done = Mock(returncode=0, stdout="")
        with (patch.object(update.subprocess, "run", return_value=done) as run,
              patch.object(update, "installed_packages", return_value={})):
            for ask in (update.offers, update.pending_updates, lambda: update.planned_changes(self.root)):
                run.reset_mock()
                ask()
                self.assertEqual({call.kwargs.get("stdin") for call in run.call_args_list if call.args[0][0] == "pacman"},
                                 {subprocess.DEVNULL})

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
        self.rebuilt, self.script, self.day, self.arrived = [], [], None, 0
        (self.root / "local").mkdir()
        (self.root / "entries").mkdir()
        (self.root / "entries/entry.conf").touch()
        self.log("[PACMAN] Running 'pacman -Syu'", "[ALPM] transaction started", "[ALPM] transaction completed")
        self.records()
        parts = dict(DATABASE=self.root, DB_LOCK=self.root / "db.lck", UNFINISHED=self.root / "unfinished",
                     pacman_log=lambda: self.root / "pacman.log", RECORDS=self.root / "kept", ENTRIES=self.root / "entries",
                     main_system=lambda: "uuid", boot_problems=lambda: dict(self.broken_boot), kernels=lambda: {"linux": 0, "lts": 0},
                     offers=lambda *_: self.offered, run_pacman=self.pacman, finish=lambda: None, agreed=self.agree,
                     pinned=lambda: self.day, arrive=self.arrive,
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

    def arrive(self):
        self.arrived += 1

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
        with patch.object(update, "refresh_for_repair", renew):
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

    def test_a_release_arrives_only_with_all_of_its_updates(self):
        """The computer names a release as its own, and the Store works again, when all packages fit the lists."""
        self.transact(self.everything(), whole=True)
        self.assertEqual(self.arrived, 0)  # The update itself does it, after its own check.
        # Kazeni was killed after pacman's last package, so the marker has to know that this was the whole update.
        for script, whole, arrived in ((self.everything(), True, True), (self.everything(), False, False),
                                       (self.stopped("interrupted", "la"), False, True)):
            self.system = {"la": "1-1", "lb": "1-1"}
            self.records()
            self.arrived, job = 0, dict(update.new_job(["la", "lb"]), whole=whole)
            update.save(job)
            script()
            with self.subTest(whole=whole, arrived=arrived):
                self.assertTrue(self.settle(self.everything(), answers=[True]))
                self.assertEqual(bool(self.arrived), arrived)
        # Pacman was killed before its first package. The repair removes the lock, but the updates are still missing.
        self.arrived = 0
        update.save(dict(update.new_job(["la", "lb"]), whole=True))
        update.DB_LOCK.touch()
        self.assertTrue(self.settle(answers=[True]))
        self.assertEqual((self.arrived, update.DB_LOCK.exists()), (0, False))
        # An app from the Store that was never finished says nothing about updates, and neither does a removal.
        update.save(dict(update.new_job(["la"], removing=True)))
        self.stopped("interrupted", "la")()
        self.assertTrue(self.settle(self.everything(), answers=[True]))
        self.assertEqual(self.arrived, 0)

    def test_the_repair_can_go_back_to_the_packages_of_a_release(self):
        self.day = "2026-12-10"
        self.transact(self.stopped("interrupted", "la"), self.everything(), answers=[True])
        self.assertEqual(self.runs[1], ("-Suu", "--", "core/la"))
        self.runs.clear()
        self.transact(self.everything(failed=["fonts"]), self.everything(), answers=[True])
        self.assertEqual(self.runs[1], ("-S", "--", "core/la", "core/lb"))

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
    def state(self, ready=None, **row):
        release = ready and dict(version=ready, published=PUBLISHED, arch="2026-12-10", urgent=False)
        row = dict(version="0.51.0-1", arch="2026-12-10", ready=release, held=False, checked=PUBLISHED, tried=PUBLISHED, error=None,
                   old=None, key="", failed=None, unfinished=False, switched=False, removing=False, wanted=True,
                   source=dict(server="https://example.org", local=False), image_problem="-", image=None) | row
        return update.explain(row)

    def test_versions_that_differ_only_in_the_package_number(self):
        self.assertRegex(self.state("0.51.1-1")["state"], "^Kazeni 0.51.1 is ready, with .* Kazeni 0.51.0 is installed with ")
        self.assertRegex(self.state("0.51.0-2")["state"], "^Kazeni 0.51.0-2 is ready, with .* Kazeni 0.51.0-1 is installed with ")
        self.assertNotIn("IgnorePkg", self.state("0.51.1-1")["state"])
        self.assertIn("IgnorePkg", self.state("0.51.1-1", held=True)["state"])
        for patterns, held in (("", False), ("linux\nkaz*", True), ("kazeni-desktop", True), ("kazeni-live", False)):
            with patch.object(update, "output", return_value=patterns), self.subTest(patterns=patterns):
                self.assertEqual(update.is_held(), held)

    def test_an_unfinished_change_comes_first(self):
        failed = dict(name="step", message="Why.")
        self.assertIn("step", self.state(failed=failed)["problem"])
        self.assertIn("Install updates again", self.state(failed=failed, switched=True)["problem"])
        self.assertIn("before you restart", self.state(failed=failed, switched=True, unfinished=True)["problem"])
        self.assertIn("removal of the package source was interrupted. Install updates to finish it",
                      self.state(removing=True, source=None)["problem"])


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
