"""Test the Kazeni Store without touching the host package database."""

import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.qt_cleanup import close_window

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "desktop" / "kazeni-store-action"


def load_helper():
    loader = importlib.machinery.SourceFileLoader("kazeni_store_action", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


action = load_helper()

try:
    from desktop import store_ui
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    store_ui = None


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


SI = {
    "firefox": "Repository      : extra\nName            : firefox\nConflicts With  : None\nInstalled Size  : 250.50 MiB\n",
    "nss": "Repository      : core\nName            : nss\nConflicts With  : None\nInstalled Size  : 900.00 KiB\n",
    "mpv": "Repository      : extra\nName            : mpv\nConflicts With  : None\n",
    "jack2": "Repository      : extra\nName            : jack2\nConflicts With  : pipewire>=1\n",
    "mystery": "Repository      : thirdparty\nName            : mystery\n",
}


class FakePacman:
    """Answer the read-only pacman queries used by the helper."""

    def __init__(self, upgrades="", installed="firefox\nmpv\nlibmpv\npipewire\n", sp=None, rsp=None):
        self.upgrades = upgrades
        self.installed = installed.split()
        self.sp = sp or "extra\tfirefox\t133.0-1\t70000000\ncore\tnss\t3.1-1\t2000000\n"
        self.rsp = rsp or "mpv\t0.39-1\t5000000\nlibmpv\t0.39-1\t3000000\n"
        self.calls = []
        self.provides = {}

    def __call__(self, *args):
        self.calls.append(args)
        if args == ("-Qu",):
            return done(self.upgrades, 0 if self.upgrades else 1)
        if args == ("-Qq",):
            return done("\n".join(self.installed))
        if args == ("-Qi",):
            return done("\n".join(f"Name            : {name}\nVersion         : 1.1-1\n"
                                  f"Provides        : {self.provides.get(name, 'None')}\n" for name in self.installed))
        if args[:2] == ("-Qq", "--"):
            missing = [name for name in args[2:] if name not in self.installed]
            return done(code=1, stderr=f"error: package '{missing[0]}' was not found") if missing else done()
        if args[0] == "-Si":
            names = args[2:]
            text = "\n".join(SI[name] for name in names if name in SI)
            return done(text, 0 if text else 1, "" if text else f"error: package '{names[0]}' was not found")
        if args[0] == "-Sp":
            return done(self.sp)
        if args[0] == "-Rsp":
            return done(self.rsp)
        raise AssertionError(args)


class Refused(Exception):
    pass


# What pacman 7.1 says after its keyring was made again, to root without a terminal and to other users.
NEW_KEYRING = ('error: kazeni: key "A7FE8EC89B897BDF9622979B0FCAA3A05AC8E553" is unknown\n'
               ":: Import PGP key A7FE8EC89B897BDF9622979B0FCAA3A05AC8E553? [Y/n] error: database 'kazeni' is not valid "
               "(invalid or corrupted database (PGP signature))\n",
               'error: kazeni: key "A7FE8EC89B897BDF9622979B0FCAA3A05AC8E553" is unknown\nerror: keyring is not writable\n'
               "error: database 'kazeni' is not valid (invalid or corrupted database (PGP signature))\n")


def updater(**parts):
    """The parts of the updater that the Store uses. tests/test_update.py has the tests of what they do."""
    parts = dict(UpdateError=Refused, NOT_FINISHED="not finished", main_system=Mock(), private_lock=lambda _: open(os.devnull, "w"),
                 UPDATE_LOCK="", recover_lock=Mock(), abandoned_lock=Mock(return_value=False), transact=Mock(return_value=True),
                 installed_packages=Mock(return_value={}), pacman_source=Mock(return_value="source"),
                 renew_list=Mock()) | parts
    return SimpleNamespace(**parts)


class HelperTests(unittest.TestCase):
    def plan(self, kind, names, fake, refused=None):
        with (patch.object(action, "pacman", fake),
              patch.object(action, "load_updater", return_value=updater(main_system=Mock(side_effect=refused))),
              patch.object(action, "installed_session", return_value=True)):
            return action.plan(kind, names)

    def test_names_are_validated_before_pacman_runs(self):
        for names in ([], ["-Syu"], ["Firefox"], ["ok", "../x"], [f"p{i}" for i in range(33)]):
            with self.assertRaises(action.StoreError):
                action.validate(names)
        self.assertEqual(action.validate(["mpv", "mpv", "c++utilities"]), ["mpv", "c++utilities"])

    def test_install_refuses_partial_upgrades(self):
        fake = FakePacman(upgrades="glibc 2.40-1 -> 2.41-1\nfoo 1-1 -> 2-1 [ignored]\n")
        with self.assertRaisesRegex(action.StoreError, "1 system update is waiting"):
            self.plan("install", ["firefox"], fake)
        self.assertFalse([call for call in fake.calls if call[0] == "-Sp"])
        self.assertEqual(self.plan("install", ["firefox"],
                                   FakePacman(upgrades="foo 1-1 -> 2-1 [ignored]\n"))[0]["name"], "firefox")

    def test_install_plan_is_limited_to_official_packages(self):
        packages = self.plan("install", ["firefox"], FakePacman())
        self.assertEqual([(p["name"], p["repository"], p["requested"]) for p in packages],
                         [("firefox", "extra", True), ("nss", "core", False)])
        # The page Add your apps shows the disk space that a choice needs.
        self.assertEqual([(p["size"], p["installed"]) for p in packages],
                         [(70000000, int(250.5 * 2**20)), (2000000, 900 * 1024)])
        self.assertEqual(len(action.validate([f"p{i}" for i in range(32)])), 32)
        self.assertEqual([action.byte_size(text) for text in ("12 B", "1.50 GiB", "None", "", "5 parsecs")],
                         [12, 3 * 2**29, 0, 0, 0])
        with self.assertRaisesRegex(action.StoreError, "only core and extra"):
            self.plan("install", ["mystery"], FakePacman())
        with self.assertRaisesRegex(action.StoreError, "would come from kazeni"):
            self.plan("install", ["firefox"], FakePacman(sp="kazeni\tfirefox\t1-1\t1\n"))
        with self.assertRaisesRegex(action.StoreError, "Not available"):
            self.plan("install", ["gnome"], FakePacman())

    def test_install_refuses_conflicts_with_protected_packages(self):
        fake = FakePacman(sp="extra\tjack2\t1.9-1\t400000\n")
        with patch.object(action, "version_order", side_effect=lambda a, b: (a > b) - (a < b)), \
                self.assertRaisesRegex(action.StoreError, "conflicts with pipewire"):
            self.plan("install", ["jack2"], fake)

    def test_install_accepts_a_conflict_with_an_older_version(self):
        # mdadm, which some offered apps pull in, conflicts with mkinitcpio<38. Kazeni has a newer one.
        fake = FakePacman(sp="extra\tmdadm\t4.4-1\t500000\n", installed="mkinitcpio\npipewire\n")
        with patch.dict(SI, {"mdadm": "Repository      : extra\nName            : mdadm\nConflicts With  : mkinitcpio<38\n"}), \
                patch.object(action, "PROTECTED", action.PROTECTED | {"mkinitcpio"}), \
                patch.object(action, "version_order", return_value=1) as order:
            self.assertEqual([p["name"] for p in self.plan("install", ["mdadm"], fake)], ["mdadm"])
        order.assert_called_with("1.1-1", "38")

    def test_conflicting_reads_versions(self):
        with patch.object(action, "version_order", side_effect=lambda a, b: (a > b) - (a < b)):
            installed = {"mkinitcpio": [("42", "mkinitcpio")], "pipewire": [("1.1", "pipewire")]}
            self.assertEqual(action.conflicting("mkinitcpio<38 pipewire>=1 other", installed), ["pipewire"])
            self.assertEqual(action.conflicting("mkinitcpio=42", installed), ["mkinitcpio"])
            self.assertEqual(action.conflicting("mkinitcpio=41", installed), [])
            self.assertEqual(action.conflicting("None", installed), [])

    def test_a_conflict_with_a_provided_name_counts(self):
        # Pacman would ask to remove dbus-broker-units for dbus-daemon-units, because both have dbus-units.
        text = ("Name            : dbus-broker-units\nVersion         : 37-1\nProvides        : dbus-units  sh=5.3\n\n"
                "Name            : bash\nVersion         : 5.3-1\nProvides        : None\n")
        offered = action.names_offered(text)
        self.assertEqual(offered["dbus-units"], [(None, "dbus-broker-units")])
        with patch.object(action, "version_order", side_effect=lambda a, b: (a > b) - (a < b)):
            self.assertEqual(action.conflicting("dbus-units", offered), ["dbus-broker-units"])
            self.assertEqual(action.conflicting("dbus-units>=1 sh<5.0", offered), [])
            self.assertEqual(action.conflicting("sh>=5.0", offered), ["dbus-broker-units"])
        fake = FakePacman(sp="extra\tother-sound\t1-1\t1\n")
        fake.provides["pipewire"] = "sound-server"
        with patch.dict(SI, {"other-sound": "Repository      : extra\nName            : other-sound\n"
                                            "Conflicts With  : sound-server\n"}), \
                self.assertRaisesRegex(action.StoreError, "other-sound conflicts with pipewire, which Kazeni needs"):
            self.plan("install", ["other-sound"], fake)

    def test_versions_that_cannot_be_compared_stop_the_plan(self):
        with patch.object(action.subprocess, "run", return_value=done("", 1)), \
                self.assertRaisesRegex(action.StoreError, "Could not compare the versions 1 and 2"):
            action.version_order("1", "2")

    def test_remove_guards_kazeni_and_dependencies(self):
        packages = self.plan("remove", ["mpv"], FakePacman())
        self.assertEqual([p["name"] for p in packages], ["mpv", "libmpv"])
        with self.assertRaisesRegex(action.StoreError, "Kazeni needs pipewire"):
            self.plan("remove", ["pipewire"], FakePacman())
        with self.assertRaisesRegex(action.StoreError, "also remove kazeni-desktop"):
            self.plan("remove", ["mpv"], FakePacman(rsp="mpv\t1-1\t1\nkazeni-desktop\t0.11-1\t1\n"))
        with self.assertRaisesRegex(action.StoreError, "Not installed"):
            self.plan("remove", ["gimp"], FakePacman())
        self.assertTrue(action.protected("kazeni-anything"))
        self.assertTrue(action.protected("linux-firmware-intel"))

    def test_pacman_cannot_wait_for_an_answer_that_nobody_can_give(self):
        with patch.object(action.subprocess, "run", return_value=done("PackageRequired PackageTrustedOnly")) as run:
            action.pacman("-Qu")
            action.check_signatures()
        self.assertEqual({call.kwargs["stdin"] for call in run.call_args_list}, {subprocess.DEVNULL})

    def test_a_refused_package_list_names_the_way_out(self):
        for text in NEW_KEYRING:
            for command in (action.pending_upgrades, lambda: action.plan_install(["firefox"]),
                            lambda: action.plan_remove(["mpv"])):
                with (patch.object(action.subprocess, "run", return_value=done(code=1, stderr=text)),
                      self.assertRaisesRegex(action.StoreError, "refuses the package list kazeni.*sudo kazeni-update")):
                    command()
        # Any other error with the number that also says that nothing is waiting.
        with (patch.object(action.subprocess, "run", return_value=done(code=1, stderr="error: could not open file\n")),
              self.assertRaisesRegex(action.StoreError, "Could not check pending updates: could not open file")):
            action.pending_upgrades()
        for text in ("", "warning: database file for 'kazeni' does not exist (use '-Sy' to download)\n"):
            with patch.object(action.subprocess, "run", return_value=done(code=1, stderr=text)):
                self.assertEqual(action.pending_upgrades(), [])

    def test_as_root_the_store_repairs_a_refused_list_itself(self):
        for kind, name, left in (("install", "firefox", {"firefox": "1"}), ("remove", "mpv", {})):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                lock = Path(tmp, "lock")
                good, parts = FakePacman(), updater(private_lock=lambda _: lock.open("a"),
                                                    installed_packages=Mock(return_value=left))

                def fake(*args):
                    if not parts.renew_list.called:
                        raise action.ListRefused("refused")
                    return good(*args)

                def renew(source):
                    with lock.open("a") as other, self.assertRaises(BlockingIOError):  # No update can run beside it.
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                parts.renew_list.side_effect = renew
                with self.assertRaises(action.ListRefused):
                    self.plan(kind, [name], fake)  # Another user can only be told.
                self.assertEqual(self.execute(kind, name, parts, pacman=fake), 0)
                parts.renew_list.assert_called_once_with("source")
                parts.transact.assert_called_once()

                # If that is not possible, its reason is what the owner needs to know.
                parts.renew_list = Mock(side_effect=Refused("Pacman has no key of its own."))
                with self.assertRaisesRegex(action.StoreError, "no key of its own"):
                    self.execute(kind, name, parts, pacman=Mock(side_effect=action.ListRefused("refused")))
                parts.renew_list, parts.abandoned_lock.return_value = Mock(), True
                with self.assertRaisesRegex(action.StoreError, "not finished"):
                    self.execute(kind, name, parts, pacman=Mock(side_effect=action.ListRefused("refused")))
                parts.renew_list.assert_not_called()
                parts.transact.assert_called_once()

    def execute(self, kind, name, parts, checkpoint=False, pacman=None):
        with (patch.object(action.os, "geteuid", return_value=0), patch.object(action, "check_signatures"),
              patch.object(action.os, "umask"), patch.object(action, "installed_session", return_value=True),
              patch.object(action, "pacman", pacman or FakePacman()),
              patch.object(action, "load_updater", return_value=parts), redirect_stdout(io.StringIO()),
              patch.object(action.subprocess, "run", return_value=done("Recovery entry: entry.conf\n")) as self.run_):
            return action.execute(kind, [name], checkpoint)

    def test_execution_never_refreshes_package_lists(self):
        for kind, name, names, left, expected in (
                ("install", "firefox", ["firefox", "nss"], {"firefox": "1"}, ("-S", "--needed", "--", "firefox")),
                ("remove", "mpv", ["mpv", "libmpv"], {}, ("-Rs", "--", "mpv"))):
            with self.subTest(kind=kind):
                parts = updater(installed_packages=Mock(return_value=left))
                self.assertEqual(self.execute(kind, name, parts, checkpoint=True), 0)
                self.run_.assert_called_once()
                self.assertEqual(self.run_.call_args.args[0], [action.UPDATE, "--checkpoint-only"])
                self.assertEqual(self.run_.call_args.kwargs["stdin"], subprocess.DEVNULL)
                parts.renew_list.assert_not_called()
                parts.transact.assert_called_once_with(names, "entry.conf", *expected, removing=kind == "remove")
                self.execute(kind, name, parts)
                self.run_.assert_not_called()
                self.assertIsNone(parts.transact.call_args.args[1])

    def test_only_what_was_asked_for_is_a_success(self):
        for kind, name, wrong in (("install", "firefox", {}), ("remove", "mpv", {"mpv": "1"})):
            with self.subTest(kind=kind):
                parts = updater(installed_packages=Mock(return_value=wrong))
                # The transaction was interrupted, and its repair only made the system complete.
                with self.assertRaisesRegex(action.StoreError, f"{name} was not {kind}(e)?d. The system is complete"):
                    self.execute(kind, name, parts)
                parts.transact.return_value = False  # The owner declined.
                self.assertEqual(self.execute(kind, name, parts), 1)
                parts.transact.side_effect = Refused("The repair did not finish")
                with self.assertRaisesRegex(action.StoreError, "The repair did not finish"):
                    self.execute(kind, name, parts)
                parts.transact.reset_mock()
                parts.abandoned_lock.return_value = True
                with self.assertRaisesRegex(action.StoreError, "not finished"):
                    self.execute(kind, name, parts)
                parts.transact.assert_not_called()

    def test_a_recovery_system_is_refused_before_anything_happens(self):
        for kind, name in (("install", "firefox"), ("remove", "mpv")):
            fake = FakePacman()
            with self.assertRaisesRegex(action.StoreError, "This is a recovery system"):
                self.plan(kind, [name], fake, Refused("This is a recovery system"))
            self.assertEqual(fake.calls, [])
            parts = updater(main_system=Mock(side_effect=Refused("This is a recovery system")))
            with self.assertRaisesRegex(action.StoreError, "This is a recovery system"):
                self.execute(kind, name, parts, checkpoint=True)
            self.run_.assert_not_called()
            parts.transact.assert_not_called()

    def test_nothing_is_installed_into_an_unfinished_system(self):
        # Pacman stopped, or an update stopped after it changed the lists and before pacman began.
        for name in ("UNFINISHED", "SWITCHED"):
            with (self.subTest(marker=name), tempfile.NamedTemporaryFile() as marker,
                  patch.object(action, name, Path(marker.name))):
                with self.assertRaisesRegex(action.StoreError, "did not finish. Install updates first"):
                    self.plan("install", ["firefox"], FakePacman())
                # The lists do not matter for a removal.
                self.assertEqual(self.plan("remove", ["mpv"], FakePacman())[0]["name"], "mpv")

    def test_recovery_between_the_plan_and_the_lock_stops_install_and_removal(self):
        for kind, name in (("install", "firefox"), ("remove", "mpv")):
            with self.subTest(kind=kind):
                parts = updater(main_system=Mock(side_effect=[None, Refused("Finish the recovery action")]))
                with self.assertRaisesRegex(action.StoreError, "Finish the recovery action"):
                    self.execute(kind, name, parts)
                parts.recover_lock.assert_not_called()
                parts.transact.assert_not_called()

    def test_an_update_between_the_plan_and_the_lock_stops_the_store(self):
        for name in ("UNFINISHED", "SWITCHED"):
            with tempfile.TemporaryDirectory() as tmp, patch.object(action, name, Path(tmp) / "marker"):
                parts = updater(recover_lock=Mock(side_effect=getattr(action, name).touch))
                with (patch.object(action, "plan", return_value=[{"name": "firefox"}]),
                      self.assertRaisesRegex(action.StoreError, "not finished|did not finish")):
                    self.execute("install", "firefox", parts)
                parts.transact.assert_not_called()

    def test_a_lock_that_an_update_left_behind_does_not_stop_the_store(self):
        with patch.object(action, "UPDATE", str(ROOT / "desktop/kazeni-update")):
            real = action.load_updater()
        for text, stays in (("kazeni-update 1c92f8e9-e64b-4980-a8a8-88d87b794083 1 1\n", False), ("", True)):
            with (self.subTest(stays=stays), tempfile.TemporaryDirectory() as tmp,
                  patch.object(real, "DB_LOCK", Path(tmp) / "db.lck"), patch.object(real.time, "sleep"),
                  patch.object(action, "plan", return_value=[{"name": "firefox"}])):
                real.DB_LOCK.write_text(text)
                parts = updater(recover_lock=real.recover_lock, abandoned_lock=real.abandoned_lock,
                                installed_packages=Mock(return_value={"firefox": "1"}))
                if stays:
                    # Pacman was killed. Packages can be half installed.
                    with self.assertRaisesRegex(action.StoreError, "not finished"):
                        self.execute("install", "firefox", parts)
                else:
                    self.assertEqual(self.execute("install", "firefox", parts), 0)
                self.assertEqual((real.DB_LOCK.exists(), parts.transact.called), (stays, not stays))

    def test_execution_requires_root_and_plan_errors_are_json(self):
        with patch.object(action.os, "geteuid", return_value=1000):
            with self.assertRaisesRegex(action.StoreError, "sudo"):
                action.execute("install", ["firefox"], False)
        output = io.StringIO()
        with patch.object(action, "installed_session", return_value=False), redirect_stdout(output):
            self.assertEqual(action.main(["plan", "install", "--", "firefox"]), 2)
        self.assertIn("installed Kazeni", json.loads(output.getvalue())["error"])


@unittest.skipIf(store_ui is None, "Install PySide6 to run the store tests")
class StoreTests(unittest.TestCase):
    SYNC = ("core glibc 2.41-1 [installed]\nextra firefox 133.0-1\nextra mpv 0.39-1 [installed]\n"
            "extra pipewire 1.2-1 [installed: 1.1-1]\nextra gimp 3.0-1\nextra libmpv 0.39-1 [installed]\n"
            "core python 3.14-1 [installed]\nextra python-pip 26-1\nextra rust 1.100-1\n"
            "extra nodejs 26-1\nextra npm 12-1\n")
    EXPLICIT = ("Name            : mpv\nVersion         : 0.39-1\nDescription     : Media player\n\n"
                "Name            : pipewire\nVersion         : 1.1-1\nDescription     : Audio\n\n"
                "Name            : kazeni-desktop\nVersion         : 0.11.0-1\nDescription     : Shell\n\n"
                "Name            : yay\nVersion         : 12-1\nDescription     : AUR helper\n")

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = store_ui.QApplication.instance() or store_ui.QApplication([])
        cls.app.setStyleSheet(store_ui.STYLE)

    def make_store(self, upgrades="", lists="", refused=""):
        self.calls = []

        def query(store, args, callback, timeout=20000):
            self.calls.append((args, callback))
            answers = {
                "-Sl": (1, "", refused) if refused else (0, self.SYNC, ""), "-Qei": (0, self.EXPLICIT, refused),
                "-Qmq": (0, "yay\n", refused), "-Qu": (0 if upgrades else 1, upgrades, refused),
            }
            if args == [store_ui.UPDATE, "status", "--json"]:
                callback(0, json.dumps({"texts": {"state": "Kazeni 0.52.0 is waiting.", "problem": "",
                                                  "origin": "From a copy.", "lists": lists}}), "")
            elif args[0] == "/usr/bin/findmnt":
                callback(0, "btrfs /@\n", "")
            elif args[0] == store_ui.PACMAN and args[1] in answers:
                callback(*answers[args[1]])

        patcher = patch.object(store_ui.Store, "query", query)
        patcher.start()
        self.addCleanup(patcher.stop)
        store = store_ui.Store(helper=(HELPER, action))
        self.addCleanup(close_window, store)
        return store

    def packages(self, widget):
        return {widget.item(i).data(store_ui.ROLE)["name"]: widget.item(i).data(store_ui.ROLE)
                for i in range(widget.count())}

    def test_the_page_add_your_apps_opens_from_discover(self):
        store = self.make_store()
        with patch.object(store_ui.QProcess, "startDetached", return_value=(True, 1)) as start:
            store.add_apps.click()
        start.assert_called_once_with("/usr/local/bin/kazeni-setup", ["--apps"])
        self.assertIn("own window", store.feedback.text())
        store.set_busy(True)
        self.assertFalse(store.add_apps.isEnabled())
        store.set_busy(False)
        names = {entry[0]: entry for entry in store_ui.CATALOG}
        for name in ("chromium", "mpv", "papers", "xournalpp", "gnome-text-editor", "gnome-calculator", "file-roller",
                     "btop", "noto-fonts", "noto-fonts-cjk", "noto-fonts-emoji", "libreoffice-fresh", "thunderbird",
                     "gimp", "kdenlive", "obs-studio", "signal-desktop", "keepassxc", "neovim", "lazygit", "obsidian"):
            self.assertIn(name, names)
        self.assertIn("Not open source", names["obsidian"][3])
        self.assertEqual(len(store_ui.CATALOG), len(names))

    def test_discover_opens_with_visible_package_details(self):
        store = self.make_store()
        self.assertEqual(store.discover.currentRow(), 0)
        self.assertEqual(store.selected["name"], store_ui.CATALOG[0][0])
        store.choose_category("Utilities")
        self.assertEqual(store.selected["category"], "Utilities")

    def test_the_window_names_the_way_out_if_pacman_refuses_its_lists(self):
        self.assertIn("run sudo kazeni-update to repair that", self.make_store(refused=NEW_KEYRING[1]).feedback.text())
        text = self.make_store(refused="error: failed to initialize alpm library").feedback.text()
        self.assertEqual(text, "Could not read the package lists: error: failed to initialize alpm library")

    def test_parsers_and_commands(self):
        self.assertEqual(store_ui.parse_sync_list(self.SYNC)["pipewire"], ("extra", "1.2-1", "1.1-1"))
        self.assertEqual(store_ui.parse_sync_list(self.SYNC)["firefox"], ("extra", "133.0-1", None))
        self.assertEqual(store_ui.parse_search(
            "extra/gimp 3.0-1 [installed]\n    GNU Image\n    Manipulation\nkazeni/x 1-1\n    no\n"),
            [{"repo": "extra", "name": "gimp", "version": "3.0-1", "summary": "GNU Image Manipulation"}])
        self.assertEqual(store_ui.search_terms("c++ pdf.view"), [r"c\+\+", r"pdf\.view"])
        for text in ("", "a|b", "$(rm)", "x " * 7):
            with self.assertRaises(ValueError):
                store_ui.search_terms(text)
        self.assertEqual(store_ui.action_command("remove", ["mpv"], True, HELPER),
                         ["/usr/bin/foot", "--title", "Kazeni Store", "--hold", "--", "/usr/bin/sudo",
                          str(HELPER), "remove", "--checkpoint", "--", "mpv"])
        with self.assertRaises(ValueError):
            store_ui.action_command("install", ["-Sy"], False, HELPER)
        self.assertEqual(store_ui.human_size(73400320), "70.0 MiB")
        self.assertEqual({entry[2] for entry in store_ui.CATALOG} | {"All"}, set(store_ui.CATEGORIES))
        self.assertTrue(all(store_ui.NAME.fullmatch(entry[0]) for entry in store_ui.CATALOG))

    def test_list_age_and_installed_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync = Path(tmp)
            self.assertIsNone(store_ui.list_age_days(sync))
            for repo in ("core", "extra"):
                (sync / f"{repo}.db").touch()
            os.utime(sync / "core.db", (0, 0))
            self.assertEqual(store_ui.list_age_days(sync, now=86400 * 20), 20)
            self.assertFalse(store_ui.installed_session(sync))

    def test_the_lists_of_a_release_are_not_called_old(self):
        with patch.object(store_ui, "list_age_days", return_value=30):
            store = self.make_store()
            self.assertIn("may be out of date", store.list_state.text())
            store = self.make_store(lists="Tested with the packages of 10 December 2026.")
            self.assertEqual((store.list_state.text(), store.list_state.objectName()),
                             ("Tested with the packages of 10 December 2026.", "muted"))

    def test_statuses_and_guardrails(self):
        store = self.make_store()
        discover = self.packages(store.discover)
        self.assertEqual(discover["firefox"]["status"], ("Available", "available"))
        self.assertEqual(discover["firefox"]["action"], "install")
        self.assertEqual(discover["mpv"]["action"], "remove")
        self.assertEqual(discover["chromium"]["status"][0], "Unavailable")
        installed = self.packages(store.installed)
        self.assertEqual(installed["kazeni-desktop"]["status"][0], "Kazeni core")
        self.assertEqual(installed["pipewire"]["status"][0], "Kazeni core")
        self.assertIsNone(installed["yay"]["action"])
        self.assertEqual(installed["yay"]["status"][0], "External")
        self.assertIn("4 explicitly installed · 1 removable here", store.installed_state.text())

        pending = self.make_store(upgrades="pipewire 1.1-1 -> 1.2-1\n")
        discover = self.packages(pending.discover)
        self.assertIsNone(discover["firefox"]["action"])
        self.assertIn("partial upgrade", discover["firefox"]["reason"])
        self.assertEqual(self.packages(pending.installed)["pipewire"]["status"][0], "Update waiting")
        self.assertIn("1 update is waiting", pending.update_state.text())

    def test_install_requires_plan_confirmation_and_terminal(self):
        store = self.make_store()
        rows = [store.discover.item(i).data(store_ui.ROLE)["name"] for i in range(store.discover.count())]
        store.discover.setCurrentRow(rows.index("firefox"))
        self.assertTrue(store.action.isEnabled())
        self.assertEqual(store.action.text(), "Install…")
        plan = {"packages": [{"name": "firefox", "version": "133.0-1", "repository": "extra",
                              "size": 70000000, "requested": True}]}
        seen = []
        with (patch.object(store_ui.ConfirmDialog, "exec",
                           side_effect=lambda: seen.append(True) or store_ui.QDialog.DialogCode.Rejected),
              patch.object(store, "run_terminal") as terminal):
            store.action.click()
            args, callback = self.calls[-1]
            self.assertEqual(args, [str(HELPER), "plan", "install", "--", "firefox"])
            self.assertFalse(store.action.isEnabled())
            callback(0, json.dumps(plan), "")
            self.assertEqual(seen, [True])
            terminal.assert_not_called()

        with (patch.object(store_ui.ConfirmDialog, "exec", return_value=store_ui.QDialog.DialogCode.Accepted),
              patch.object(store_ui, "installed_session", return_value=True),
              patch.object(store, "run_terminal") as terminal):
            store.primary_action()
            self.calls[-1][1](0, json.dumps(plan), "")
            terminal.assert_called_once()
            self.assertEqual(terminal.call_args.args[0][-5:],
                             ["/usr/bin/sudo", str(HELPER), "install", "--", "firefox"])

        store.primary_action()
        self.calls[-1][1](2, json.dumps({"error": "2 system updates are waiting."}), "")
        self.assertIn("system updates are waiting", store.feedback.text())

    def test_remove_dialog_defaults_to_cancel_and_checkpoint(self):
        store = self.make_store()
        packages = [{"name": "mpv", "version": "0.39-1", "repository": "local", "size": 5000000,
                     "requested": True},
                    {"name": "libmpv", "version": "0.39-1", "repository": "local", "size": 3000000,
                     "requested": False}]
        dialog = store_ui.ConfirmDialog(store, "remove", packages, True)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.checkpoint.isChecked())
        self.assertFalse(dialog.go.isDefault())
        self.assertEqual(dialog.go.text(), "Remove in Terminal…")
        self.assertEqual(dialog.plan.count(), 2)
        install = store_ui.ConfirmDialog(store, "install", packages[:1], False)
        self.addCleanup(install.deleteLater)
        self.assertFalse(install.checkpoint.isEnabled())
        self.assertTrue(install.go.isDefault())

    def test_development_presets_review_offline_and_can_be_cancelled(self):
        store = self.make_store()
        store.nav.setCurrentRow(store.nav.count() - 1)
        self.assertIs(store.pages.currentWidget(), store.development_page)
        self.assertTrue(store.detail_panel.isHidden())
        self.assertEqual(store.preset_controls["Python"][1].text(), "Available to install · python-pip")

        seen = []

        def decline(dialog):
            seen.append(title)
            self.assertFalse(dialog.go.isDefault())
            self.assertFalse(dialog.checkpoint.isChecked())
            labels = [item.text() for item in dialog.findChildren(store_ui.QLabel)]
            self.assertIn(f"Install {title} tools?", labels)
            self.assertTrue(dialog.plan.item(0).text().startswith(f"●  {missing}  "))
            self.assertTrue(dialog.plan.item(1).text().startswith(f"○  {dependency}  "))
            self.assertTrue(any("Download about 3.0 MiB" in text for text in labels))
            return store_ui.QDialog.DialogCode.Rejected

        for title, names, missing, dependency in (("Python", ["python", "python-pip"], "python-pip", "python-wheel"),
                                                 ("Rust", ["rust"], "rust", "llvm"),
                                                 ("JavaScript", ["nodejs", "npm"], "npm", "node-gyp")):
            with self.subTest(preset=title):
                plan = {"packages": [
                    {"name": missing, "version": "1-1", "repository": "extra", "size": 2 << 20, "requested": True},
                    {"name": dependency, "version": "1-1", "repository": "extra", "size": 1 << 20, "requested": False},
                ]}
                review, _ = store.preset_controls[title]
                with patch.object(store_ui.ConfirmDialog, "exec", decline):
                    before = len(self.calls)
                    review.click()
                    self.assertFalse(review.isEnabled())
                    args, finished = self.calls[-1]
                    self.assertEqual(args, [str(HELPER), "plan", "install", "--", *names])
                    finished(0, json.dumps(plan), "")
                    self.assertEqual(len(self.calls), before + 1)
                self.assertIn("installation cancelled", store.feedback.text())
                self.assertTrue(review.isEnabled())
        self.assertEqual(seen, ["Python", "Rust", "JavaScript"])
        store.nav.setCurrentRow(0)
        self.assertFalse(store.detail_panel.isHidden())

    def test_preset_approval_uses_the_terminal_and_refreshes_installed_status(self):
        store = self.make_store()
        review, status = store.preset_controls["JavaScript"]
        plan = {"packages": [
            {"name": name, "version": "1-1", "repository": "extra", "size": 0, "requested": True}
            for name in ("nodejs", "npm")
        ]}
        with (patch.object(store_ui.ConfirmDialog, "exec", return_value=store_ui.QDialog.DialogCode.Accepted),
              patch.object(store_ui, "installed_session", return_value=True)):
            for terminal_code, sync, message in (
                    (1, self.SYNC, "Available to install · nodejs, npm"),
                    (0, self.SYNC.replace("nodejs 26-1\n", "nodejs 26-1 [installed]\n")
                                 .replace("npm 12-1\n", "npm 12-1 [installed]\n"), "Installed.")):
                with self.subTest(terminal_code=terminal_code):
                    review.click()
                    self.calls[-1][1](0, json.dumps(plan), "")
                    args, finished = self.calls[-1]
                    self.assertEqual(args, [store_ui.FOOT, "--title", "Kazeni Store", "--hold", "--", store_ui.SUDO,
                                            str(HELPER), "install", "--", "nodejs", "npm"])
                    self.assertTrue(store.busy)
                    self.assertTrue(all(not button.isEnabled() for button, _ in store.preset_controls.values()))
                    with patch.object(self, "SYNC", sync):
                        finished(terminal_code, "", "")
                    self.assertFalse(store.busy)
                    self.assertEqual(status.text(), message)
                    self.assertEqual(review.isEnabled(), terminal_code != 0)

    def test_preset_requires_local_lists_and_a_successful_plan(self):
        store = self.make_store(refused="package lists unavailable")
        review, status = store.preset_controls["Rust"]
        self.assertFalse(review.isEnabled())
        self.assertIn("The local lists are missing rust", status.text())
        store = self.make_store(upgrades="pipewire 1.1-1 -> 1.2-1\n")
        review, status = store.preset_controls["Rust"]
        self.assertFalse(review.isEnabled())
        self.assertIn("waiting system updates", status.text())
        store = self.make_store()
        review, _ = store.preset_controls["Rust"]
        with patch.object(store_ui.ConfirmDialog, "exec") as dialog:
            review.click()
            message = "The last change of packages did not finish. Install updates first."
            self.calls[-1][1](2, json.dumps({"error": message}), "")
            dialog.assert_not_called()
        self.assertEqual(store.feedback.text(), message)
        self.assertTrue(review.isEnabled())

    def test_terminal_blocks_actions_until_closed_then_refreshes(self):
        store = self.make_store()
        store.installed.setCurrentRow(0)
        with patch.object(store_ui, "installed_session", return_value=True):
            store.install_updates()
        args, callback = self.calls[-1]
        self.assertEqual(args, ["/usr/bin/foot", "--title", "Kazeni updates", "--hold", "--",
                                "/usr/bin/sudo", "/usr/local/bin/kazeni-update"])
        self.assertTrue(store.busy)
        self.assertFalse(store.close())
        self.assertFalse(store.update_button.isEnabled())
        self.assertFalse(store.action.isEnabled())
        before = len(self.calls)
        callback(0, "", "")
        self.assertFalse(store.busy)
        self.assertGreater(len(self.calls), before)

    def test_search_runs_offline_with_escaped_terms(self):
        store = self.make_store()
        store.focus_search()
        self.assertEqual(store.pages.currentIndex(), 1)
        store.search.setText("gimp")
        store.run_search()
        args, callback = self.calls[-1]
        self.assertEqual(args, [store_ui.PACMAN, "-Ss", "--", "gimp"])
        callback(0, "extra/gimp-help 3-1\n    Help\nextra/gimp 3.0-1\n    GNU Image Manipulation\n", "")
        self.assertEqual(store.results.item(0).data(store_ui.ROLE)["name"], "gimp")
        self.assertIn("2 packages found", store.search_state.text())


def write_png(path, width=64, height=40, color="#336655"):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = store_ui.QImage(width, height, store_ui.QImage.Format.Format_ARGB32)
    image.fill(store_ui.QColor(color))
    assert image.save(str(path), "PNG")
    return path


@unittest.skipIf(store_ui is None, "Install PySide6 to run the store tests")
class ArtworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = store_ui.QApplication.instance() or store_ui.QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "store"
        self.outside = Path(tmp.name) / "outside"

    def test_no_artwork_is_shipped_and_every_entry_has_a_lettered_tile(self):
        self.assertFalse((ROOT / "design" / "store").exists())
        art = store_ui.Artwork(self.root)
        for package, title, category, summary in store_ui.CATALOG:
            self.assertIsNone(art.icon_image(package), package)
            self.assertEqual(list(art.screenshots(package)), [], package)
            tile = store_ui.badge_pixmap({"name": package, "title": title}, art, 44).toImage()
            colours = {tile.pixel(x, y) for x in range(tile.width()) for y in range(tile.height())}
            self.assertGreater(len(colours), 2, package)

    def test_local_artwork_is_shown(self):
        icon = write_png(self.root / "mpv" / "icon.png")
        shot = write_png(self.root / "mpv" / "1.png")
        art = store_ui.Artwork(self.root)
        self.assertIsNotNone(art.icon_image("mpv"))
        self.assertEqual([path.resolve() for path in art.screenshots("mpv")], [shot.resolve()])
        self.assertIsNotNone(art.image(shot))
        self.assertTrue(icon.is_file())

    def test_only_regular_files_inside_the_root_are_used(self):
        icon = write_png(self.root / "mpv" / "icon.png")
        self.assertEqual(store_ui.art_file("mpv", "icon", self.root), icon.resolve())
        for name, leaf in (("../outside", "icon"), ("Mpv", "icon"), ("mpv", "0"), ("mpv", "01"),
                           ("mpv", "9"), ("mpv", "../icon"), (None, "icon")):
            self.assertIsNone(store_ui.art_file(name, leaf, self.root), (name, leaf))
        secret = write_png(self.outside / "secret.png")
        (self.root / "leak").mkdir()
        (self.root / "leak" / "icon.png").symlink_to(secret)
        (self.root / "escape").symlink_to(self.outside, target_is_directory=True)
        self.assertIsNone(store_ui.art_file("leak", "icon", self.root))
        self.assertIsNone(store_ui.art_file("escape", "secret", self.root))
        (self.root / "shared").mkdir()
        (self.root / "shared" / "icon.png").symlink_to(icon)
        self.assertEqual(store_ui.art_file("shared", "icon", self.root), icon.resolve())
        (self.root / "folder" / "icon.png").mkdir(parents=True)
        self.assertIsNone(store_ui.art_file("folder", "icon", self.root))
        self.assertIsNone(store_ui.art_file("mpv", "icon", self.root / "missing"))

    def test_png_reading_is_bounded_and_checked(self):
        good = write_png(self.root / "a" / "icon.png")
        self.assertTrue(store_ui.read_png(good, 1 << 20).startswith(store_ui.PNG_MAGIC))
        self.assertIsNone(store_ui.read_png(good, 16))
        fake = self.root / "b" / "icon.png"
        fake.parent.mkdir(parents=True)
        fake.write_bytes(b"GIF89a" + b"\0" * 64)
        self.assertIsNone(store_ui.read_png(fake, 1 << 20))
        fifo = self.root / "c" / "icon.png"
        fifo.parent.mkdir(parents=True)
        os.mkfifo(fifo)
        self.assertIsNone(store_ui.read_png(fifo, 1 << 20))
        data = store_ui.read_png(write_png(self.root / "d" / "1.png", 300, 20), 1 << 20)
        self.assertTrue(store_ui.decode_png(data, max_side=200).isNull())
        self.assertEqual(store_ui.decode_png(data).width(), 300)
        self.assertTrue(store_ui.decode_png(store_ui.PNG_MAGIC + b"broken").isNull())
        self.assertIsNone(store_ui.load_art(fake, 1 << 20))

    def test_screenshots_stop_at_the_first_gap_and_cache_is_cleared(self):
        for number in (1, 2, 4):
            write_png(self.root / "gimp" / f"{number}.png")
        self.assertEqual([path.name for path in store_ui.screenshot_files("gimp", self.root)],
                         ["1.png", "2.png"])
        self.assertEqual(store_ui.screenshot_files("mpv", self.root), [])
        art = store_ui.Artwork(self.root)
        self.assertIsNone(art.icon_image("gimp"))
        self.assertIsNone(art.icon("gimp", 48))
        write_png(self.root / "gimp" / "icon.png", 512, 512)
        self.assertIsNone(art.icon_image("gimp"))
        art.clear()
        self.assertEqual(art.icon_image("gimp").width(), 256)
        self.assertEqual(art.icon("gimp", 48, 2.0).deviceIndependentSize().width(), 48)
        picture = art.picture(art.screenshots("gimp")[0], 120, 120)
        self.assertEqual((picture.width(), picture.height()), (120, 75))
        cover = art.picture(art.screenshots("gimp")[0], 120, 120, cover=True)
        self.assertEqual((cover.width(), cover.height()), (120, 120))
        self.assertEqual(store_ui.initials("Code - OSS"), "CO")
        self.assertEqual(store_ui.initials("mpv"), "M")
        lines = store_ui.wrap_lines("one two three four five six seven", store_ui.QFontMetrics(
            store_ui.QFont()), 60)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[-1].endswith("…"))


@unittest.skipIf(store_ui is None, "Install PySide6 to run the store tests")
class StoreArtTests(StoreTests):
    """Run the layout with packaged art, and without it, at the target window sizes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patcher = patch.object(store_ui, "ART_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def shown(self, width, height):
        store = self.make_store()
        store.resize(width, height)
        store.show()
        for _ in range(3):
            self.app.processEvents()
        return store

    def select(self, store, name):
        rows = [store.discover.item(i).data(store_ui.ROLE)["name"] for i in range(store.discover.count())]
        store.discover.setCurrentRow(rows.index(name))
        self.app.processEvents()

    def test_feature_gallery_and_enlarged_screenshots(self):
        from PySide6.QtTest import QTest
        write_png(self.root / "firefox" / "icon.png", 128, 128)
        write_png(self.root / "mpv" / "icon.png", 128, 128)
        for number in (1, 2, 3):
            write_png(self.root / "mpv" / f"{number}.png", 800, 500, f"#3{number}5566")
        store = self.shown(1280, 740)
        self.assertGreaterEqual(store.discover.columns(), 3)
        self.assertTrue(store.feature.isVisible())
        self.assertEqual(store.feature.package["name"], "mpv")
        store.feature.click()
        self.assertEqual(store.selected["name"], "mpv")
        self.assertTrue(store.gallery.isVisible())
        self.assertEqual(len(store.gallery.paths), 3)
        self.assertEqual(store.gallery.counter.text(), "1 of 3")
        store.gallery.view.setFocus()
        QTest.keyClick(store.gallery.view, store_ui.Qt.Key.Key_Right)
        self.assertEqual(store.gallery.index, 1)
        QTest.keyClick(store.gallery.view, store_ui.Qt.Key.Key_Return)
        viewer = store.viewer
        self.assertIsNotNone(viewer)
        self.assertTrue(viewer.isVisible())
        self.assertEqual(viewer.counter.text(), "2 of 3")
        QTest.keyClick(viewer, store_ui.Qt.Key.Key_End)
        QTest.keyClick(viewer, store_ui.Qt.Key.Key_Right)
        self.assertEqual(viewer.index, 0)
        QTest.keyClick(viewer, store_ui.Qt.Key.Key_Left)
        QTest.keyClick(viewer, store_ui.Qt.Key.Key_Escape)
        self.assertFalse(viewer.isVisible())
        self.assertIsNone(store.viewer)
        self.assertEqual(store.gallery.index, 2)
        while store.gallery.pending:
            store.gallery.load_next_thumb()
        self.assertFalse(store.gallery.buttons[2].icon().isNull())
        self.assertFalse(store.grab().isNull())

        self.select(store, "firefox")
        self.assertFalse(store.gallery.isVisible())
        self.assertTrue(store.detail_icon.isVisible())
        self.assertEqual(store.action.text(), "Install…")

    def test_missing_art_falls_back_and_fits_small_windows(self):
        for width, height in ((1280, 740), (1024, 600), (800, 520)):
            store = self.shown(width, height)
            self.select(store, "firefox")
            self.assertIsNotNone(store.feature.package)
            self.assertEqual(store.feature.isVisible(), height >= 640)
            self.assertFalse(store.gallery.isVisible())
            self.assertFalse(store.detail_icon.pixmap().isNull())
            self.assertFalse(store.grab().isNull())
            bottom_right = store.action.mapTo(store, store.action.rect().bottomRight())
            self.assertTrue(store.action.isVisible())
            self.assertTrue(store.rect().contains(bottom_right), (width, height))
            self.assertGreaterEqual(store.discover.columns(), 1)
            store.close()

    def test_feature_prefers_screenshots_then_icons(self):
        store = self.make_store()
        packages = [store.describe(name, title, summary) for name, title, _category, summary in
                    store_ui.CATALOG]
        self.assertNotEqual(store.pick_feature(packages)["status"][0], "Unavailable")
        write_png(self.root / "gimp" / "icon.png")
        store.artwork.clear()
        self.assertEqual(store.pick_feature(packages)["name"], "gimp")
        write_png(self.root / "firefox" / "1.png")
        store.artwork.clear()
        self.assertEqual(store.pick_feature(packages)["name"], "firefox")
        self.assertIsNone(store.pick_feature([]))


if __name__ == "__main__":
    unittest.main()
