"""One command makes a signed package source. The container build itself is tried by scripts/update-test.py."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import package_source as source  # noqa: E402
import stage_repository as staging  # noqa: E402

COPIED = ("packaging/portal/PKGBUILD", "packaging/portal/window-capture.patch", "scripts/build-portal",
          "packaging/PKGBUILD", "packaging/arch-date", "scripts/release-check.py",
          "scripts/release_image.py", "scripts/release_inventory.py", "scripts/release-allowlist.json")


@unittest.skipUnless(shutil.which("gpg") and shutil.which("git"), "Needs GnuPG and Git")
class PackageSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.homes = Path(directory.name)
        cls.main = {}
        for name, life in (("real", "90d"), ("TEST ONLY", "90d"), ("late", "seconds=1"), ("soon", "9d")):
            home = cls.homes / name
            home.mkdir(mode=0o700)
            cls.addClassCleanup(subprocess.run, ["gpgconf", "--homedir", home, "--kill", "all"])
            cls.gpg(home, "--quick-generate-key", f"{name} key", "ed25519", "cert", "never")
            cls.main[name] = cls.fingerprints(home)[0]
            cls.gpg(home, "--quick-add-key", cls.main[name], "ed25519", "sign", life)
        # A build computer has only the signing key of the first one.
        build = cls.homes / "build"
        build.mkdir(mode=0o700)
        cls.addClassCleanup(subprocess.run, ["gpgconf", "--homedir", build, "--kill", "all"])
        cls.signer = cls.fingerprints(cls.homes / "real")[1]
        cls.gpg(build, "--import", data=cls.gpg(cls.homes / "real", "--export-secret-subkeys", f"{cls.signer}!"))

    @staticmethod
    def gpg(home, *args, data=None):
        return subprocess.run(["gpg", "--homedir", home, "--batch", "--pinentry-mode", "loopback", "--passphrase", "", *args],
                              check=True, capture_output=True, input=data).stdout

    @classmethod
    def fingerprints(cls, home):
        return [line.split(":")[9] for line in cls.gpg(home, "--with-colons", "--list-keys").decode().splitlines()
                if line.startswith("fpr:")]

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo, self.target = self.root / "repo", self.root / "target"
        self.target.mkdir()
        for name in COPIED:
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.repo / name)
        self.git("init", "-q")
        self.commit("0.60.0", "2026-12-10")
        patcher = patch.object(source, "ROOT", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.errors = io.StringIO()

    def git(self, *args):
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=x", "-c", "user.email=x@localhost", *args], check=True,
                       capture_output=True)

    def commit(self, version, day):
        recipe = self.repo / "packaging/PKGBUILD"
        recipe.write_text(source.re.sub(r"(?m)^pkgver=.*$", f"pkgver={version}", recipe.read_text()))
        (self.repo / "packaging/arch-date").write_text(day + "\n")
        self.git("add", "-A")
        self.git("commit", "-qm", version, "--allow-empty")

    def prepare(self, home="build", key=None, **options):
        work = Path(tempfile.mkdtemp(dir=self.target, prefix=".build."))
        self.addCleanup(shutil.rmtree, work, True)
        args = argparse.Namespace(**dict(dict(key=key or self.main.get(home, self.main["real"]), test=False, urgent=False,
                                              target=self.target, work=work), **options))
        with patch.dict(os.environ, GNUPGHOME=str(self.homes / home)), redirect_stderr(self.errors):
            source.prepare(args)
        return args

    def build(self, args):
        """What the container would leave behind."""
        output = args.work / "out"
        (output / "lists").mkdir()
        for name in ("core", "extra", "multilib"):
            (output / "lists" / f"{name}.db").write_text(name)
        version = json.loads((args.work / "plan.json").read_text())["version"]
        for name in (f"kazeni-{version}-any.pkg.tar.zst", f"kazeni-desktop-{version}-x86_64.pkg.tar.zst",
                     "kazeni-portal-hyprland-1.5.0-1-x86_64.pkg.tar.zst", "quickshell-0.3.2-1.612011-x86_64.pkg.tar.zst",
                     "quickshell-0.3.2.tar.gz", "xdph-1.5.0.tar.gz", "hyprland-protocols-" + "0"*40 + ".tar.gz",
                     "kazeni.db", "kazeni.files"):
            (output / name).write_text(name + version)

    def finish(self, args, home="build"):
        with patch.dict(os.environ, GNUPGHOME=str(self.homes / home)), redirect_stdout(io.StringIO()) as printed:
            source.finish(args)
        return printed.getvalue()

    def test_a_complete_release_with_only_the_signing_key(self):
        args = self.prepare(urgent=True)
        self.assertEqual(self.errors.getvalue(), "")
        self.build(args)
        self.assertEqual({path.name for path in self.target.iterdir()}, {args.work.name})  # Nothing before the end.
        self.assertIn(self.main["real"], self.finish(args))
        shutil.rmtree(args.work)
        self.assertEqual({path.name for path in self.target.iterdir()}, {"0.60.0-1", "kazeni.asc", "release.json"})
        folder = self.target / "0.60.0-1"
        files = {path.name for path in folder.iterdir() if path.suffix != ".sig"}
        self.assertEqual(files, {"kazeni-0.60.0-1-any.pkg.tar.zst", "kazeni-desktop-0.60.0-1-x86_64.pkg.tar.zst", "kazeni.asc",
                                 "kazeni-portal-hyprland-1.5.0-1-x86_64.pkg.tar.zst", "quickshell-0.3.2-1.612011-x86_64.pkg.tar.zst",
                                 "quickshell-0.3.2.tar.gz", "xdph-1.5.0.tar.gz", "hyprland-protocols-" + "0"*40 + ".tar.gz",
                                 "kazeni.db", "kazeni.files", "kazeni-0.60.0-1-source.tar.gz"})
        self.assertEqual({path.stat().st_mode & 0o777 for path in folder.iterdir()}, {0o644})
        updater = source.updater
        words, signature, key = updater.envelope((self.target / "release.json").read_bytes())
        with updater.private_keyring(key, trusted=self.main["real"]) as (keyring, main):
            release = updater.verified_release(words, signature, keyring, main)
            for name in files - {"kazeni.asc"}:
                updater.signed_at(folder / name, folder / f"{name}.sig", keyring, main)
        self.assertEqual((release.version, release.arch, release.urgent), ("0.60.0-1", "2026-12-10", True))
        self.assertAlmostEqual(release.published, time.time(), delta=60)
        self.assertEqual(release.lists, {
            "kazeni": updater.digest(folder / "kazeni.db"),
            **{name: hashlib.sha256(name.encode()).hexdigest() for name in ("core", "extra", "multilib")}})
        self.assertEqual(json.loads(words)["artifacts"],
                         {name: updater.digest(folder / name) for name in files - {"kazeni.asc"}})

    def test_stage_rejects_bad_uploads_and_keeps_old_downloads(self):
        destination = self.root / "stage"
        fingerprint = self.main["real"]
        args = self.prepare()
        self.build(args)
        with patch.object(time, "time", return_value=time.time() - 2):
            self.finish(args)
        with self.assertRaises(source.updater.UpdateError):
            staging.stage(self.target, destination, self.main["soon"])
        with self.assertRaisesRegex(source.Refused, "stale"), patch.object(time, "time", return_value=time.time() + 46*86400):
            staging.stage(self.target, destination, fingerprint)
        self.assertFalse((destination / "release.json").exists())
        first = staging.stage(self.target, destination, fingerprint)
        old = (destination / "release.json").read_bytes()
        self.commit("0.60.1", "2026-12-11")
        args = self.prepare(urgent=True)
        self.build(args)
        self.finish(args)
        folder = self.target / "0.60.1-1"
        for name in ("kazeni.db", "kazeni.files.sig", "quickshell-0.3.2.tar.gz", "xdph-1.5.0.tar.gz",
                     "kazeni-0.60.1-1-source.tar.gz", "kazeni-0.60.1-1-any.pkg.tar.zst"):
            path = folder / name
            data = path.read_bytes()
            path.unlink()
            with self.subTest(missing=name), self.assertRaises(OSError):
                staging.stage(self.target, destination, fingerprint)
            path.write_bytes(b"bad")
            with self.subTest(corrupt=name), self.assertRaises((source.Refused, source.updater.UpdateError)):
                staging.stage(self.target, destination, fingerprint)
            path.write_bytes(data)
            self.assertEqual((destination / "release.json").read_bytes(), old)
            self.assertFalse((destination / folder.name).exists())
        # A valid package and signature from a different release are still wrong.
        path = folder / "quickshell-0.3.2.tar.gz"
        for item in (path, path.with_name(path.name + ".sig")):
            item.rename(item.with_suffix(".saved"))
            shutil.copyfile(self.target / first.version / item.name, item)
        with self.assertRaisesRegex(source.Refused, "differs"):
            staging.stage(self.target, destination, fingerprint)
        for item in (path, path.with_name(path.name + ".sig")):
            item.with_suffix(".saved").replace(item)
        (folder / "unpublished.txt").write_text("private build log")
        replace = Path.replace
        def interrupted(path, target):
            if target == destination / "release.json":
                raise OSError("interrupted upload")
            return replace(path, target)
        with patch.object(Path, "replace", interrupted), self.assertRaisesRegex(OSError, "interrupted upload"):
            staging.stage(self.target, destination, fingerprint)
        self.assertEqual((destination / "release.json").read_bytes(), old)
        next_release = staging.stage(self.target, destination, fingerprint)
        self.assertTrue(next_release.urgent)
        self.assertFalse((destination / folder.name / "unpublished.txt").exists())
        self.assertTrue((destination / first.version / "kazeni.db").is_file())
        self.assertEqual(source.previous_release(destination), next_release)
        (self.target / "release.json").write_bytes(old)
        with self.assertRaisesRegex(source.Refused, "later release"):
            staging.stage(self.target, destination, fingerprint)

    def test_staging_requires_explicit_test_mode_and_checks_public_files(self):
        args = self.prepare(home="TEST ONLY", test=True)
        self.build(args)
        self.finish(args, home="TEST ONLY")
        destination = self.root / "stage"
        fingerprint = self.main["TEST ONLY"]
        with self.assertRaisesRegex(source.Refused, "TEST ONLY"):
            staging.stage(self.target, destination, fingerprint)
        path = self.target / "0.60.0-1" / "kazeni.db"
        renamed = path.rename(self.root / "saved")
        path.symlink_to(renamed)
        with self.assertRaisesRegex(source.Refused, "regular file"):
            staging.stage(self.target, destination, fingerprint, test=True)
        renamed.replace(path)
        self.assertEqual(staging.stage(self.target, destination, fingerprint, test=True).version, "0.60.0-1")

    def test_the_source_archive_has_only_committed_files(self):
        (self.repo / "notes.txt").write_text("not committed")
        args = self.prepare()
        with tarfile.open(args.work / "out/kazeni-0.60.0-1-source.tar.gz") as archive:
            names = {item.name for item in archive if item.isfile()}
        self.assertLessEqual({f"kazeni-0.60.0-1/{name}" for name in COPIED}, names)
        self.assertFalse([name for name in names if "/.git" in name or "notes" in name])
        (self.repo / "packaging/arch-date").write_text("2026-12-11\n")
        with self.assertRaisesRegex(source.Refused, "Commit your changes first"):
            self.prepare()
        self.commit("0.60.0", "2026-12-10")  # The other file is in the archive from now on.
        (self.repo / "setup.txt").write_bytes(b"MSCF" + bytes(60))
        self.commit("0.60.0", "2026-12-10")
        with self.assertRaisesRegex(source.Refused, "setup.txt is a cabinet archive"):
            self.prepare()

    def test_private_notes_and_test_keys_need_the_test_flag(self):
        with self.assertRaisesRegex(source.Refused, "for tests only"):
            self.prepare("TEST ONLY")
        (self.repo / "scripts/public-example").touch()
        self.commit("0.60.0", "2026-12-10")
        with self.assertRaisesRegex(source.Refused, "private notes"):
            self.prepare()
        self.prepare("TEST ONLY", test=True)
        self.assertIn("Never publish", self.errors.getvalue())

    def test_keys_that_cannot_sign_are_named(self):
        time.sleep(1.1)
        with self.assertRaisesRegex(source.Refused, "no signing key"):
            self.prepare("late")
        with self.assertRaisesRegex(source.Refused, "0 match"):
            self.prepare("build", key="nobody")
        self.prepare("soon")
        self.assertRegex(self.errors.getvalue(), "ends in 9 days.*\n.*main key is on this computer")

    def test_a_release_never_goes_back(self):
        args = self.prepare()
        self.build(args)
        self.finish(args)
        shutil.rmtree(args.work)
        with self.assertRaisesRegex(source.Refused, "already there"):
            self.prepare()
        self.commit("0.59.9", "2026-12-10")
        with self.assertRaisesRegex(source.Refused, "not newer than 0.60.0-1"):
            self.prepare()
        self.commit("0.60.1", "2026-12-09")
        with self.assertRaisesRegex(source.Refused, "older than those of 2026-12-10"):
            self.prepare()
        for day in ("soon", time.strftime("%Y-%m-%d", time.gmtime())):
            self.commit("0.60.1", day)
            with self.assertRaisesRegex(source.Refused, "must hold one day|not complete yet"):
                self.prepare()
        self.commit("0.60.10", "2026-12-10")  # Numbers, not letters: 10 is more than 9.
        args = self.prepare()
        self.build(args)
        self.finish(args)
        self.assertTrue((self.target / "0.60.0-1/kazeni.db").exists())  # A computer may still be downloading it.

    def test_a_damaged_source_is_not_continued(self):
        (self.target / "release.json").write_text("{")
        with self.assertRaisesRegex(source.updater.UpdateError, "no readable release.json"):
            self.prepare()

    def test_an_incomplete_build_changes_nothing(self):
        for missing in ("quickshell-0.3.2-1.612011-x86_64.pkg.tar.zst",
                        "kazeni-portal-hyprland-1.5.0-1-x86_64.pkg.tar.zst", "lists/core.db"):
            args = self.prepare()
            self.build(args)
            (args.work / "out" / missing).unlink()
            with self.subTest(missing=missing), self.assertRaises(source.Refused):
                self.finish(args)
            self.assertEqual([path for path in self.target.iterdir() if path.name[0] != "."], [])


if __name__ == "__main__":
    unittest.main()
