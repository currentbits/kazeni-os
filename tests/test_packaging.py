"""The packages, the image and the installed system must agree about who owns what."""
from configparser import ConfigParser
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECIPE = (ROOT / "packaging/PKGBUILD").read_text()
# The base system, drivers and tools of the image. An update of Kazeni does not need to add these.
IMAGE_ONLY = {"base", "linux", "linux-firmware", "mkinitcpio", "dbus-broker-units", "vulkan-intel", "vulkan-radeon",
              "vulkan-nouveau"}
# The basic apps of the image. They are not dependencies, so that a user can remove each of them in the Store, and an
# update neither forces them onto an older system nor brings back one that its user removed.
APPS = {"chromium", "mpv", "papers", "xournalpp", "gnome-text-editor", "gnome-calculator", "file-roller", "btop",
        "noto-fonts", "noto-fonts-cjk", "noto-fonts-emoji"}


def depends(name):
    body = RECIPE[RECIPE.index(f"package_{name}() {{"):]
    names = re.search(r"depends=\(([^)]+)\)", body)[1].split()
    return {re.split("[<>=]", item.strip('"'))[0] for item in names}


class Packages(unittest.TestCase):
    def test_an_update_can_add_every_program_that_the_image_has(self):
        ours = {"kazeni", "kazeni-desktop", "kazeni-live"}
        named = set().union(*map(depends, ours))
        wanted = set((ROOT / "iso/packages.x86_64").read_text().split())
        self.assertLessEqual(ours, wanted)
        self.assertEqual(wanted - named - ours - IMAGE_ONLY - APPS, set(),
                         "Add these to depends in packaging/PKGBUILD, so that an installed system gets them too")
        self.assertLessEqual(APPS, wanted)
        self.assertEqual(named & APPS, set(), "An app that Kazeni depends on could not be removed in the Store")
        self.assertIn('depends=("kazeni=$pkgver-$pkgrel"', RECIPE)

    def test_installed_portal_uses_the_pinned_private_build(self):
        portal = ROOT / "packaging/portal"
        recipe = (portal / "PKGBUILD").read_text()
        service = (ROOT / "desktop/sharing/service.conf").read_text().splitlines()
        binary = "/usr/lib/kazeni/xdg-desktop-portal-hyprland"
        self.assertIn(f'"$pkgdir{binary}"', recipe)
        self.assertIn("ExecStart=", service)
        self.assertIn(f"ExecStart={binary}", service)
        self.assertEqual([line for line in service if line.startswith("ConditionPathExists=")], [
            "ConditionPathExists=/etc/kazeni-installed",
            "ConditionPathExists=!/run/archiso",
            "ConditionPathExists=!/dev/kazeni-task",
            "ConditionPathExists=!/dev/virtio-ports/org.kazeni.agent",
        ])
        self.assertIn("allow_restore = 0", (ROOT / "desktop/sharing/hypr/xdph.conf").read_text())
        self.assertIn("license=(BSD-3-Clause)", recipe)
        version = re.search(r"^pkgver=(.+)$", recipe, re.M)[1]
        release = re.search(r"^pkgrel=(.+)$", recipe, re.M)[1]
        manifest = dict(line.split() for line in (ROOT / "iso/manifest.x86_64").read_text().splitlines())
        self.assertEqual(manifest["kazeni-portal-hyprland"], f"{version}-{release}")
        runtime, build = subprocess.check_output(
            ["bash", "-ec", 'source "$1"; printf "%s\n" "${depends[*]}" "${makedepends[*]}"',
             "bash", portal / "PKGBUILD"], text=True).splitlines()
        self.assertIn("hyprutils", runtime.split())
        self.assertIn("hyprwayland-scanner", build.split())
        self.assertNotIn("cmake", runtime.split())
        self.assertNotRegex(runtime, r"\.so\b|[=<>]")
        patch = (portal / "window-capture.patch").read_bytes()
        self.assertIn(hashlib.sha256(patch).hexdigest(), recipe)
        self.assertIn("kazeni-portal-hyprland", depends("kazeni-desktop"))
        self.assertIn("xdg-desktop-portal-hyprland", depends("kazeni-desktop"))
        for builder in ("build-in-container", "build-repository"):
            self.assertIn("/src/scripts/build-portal", (ROOT / "scripts" / builder).read_text())

    def test_files_deadline_is_scoped_to_the_launcher_and_dbus_service(self):
        files = ROOT / "desktop/files"
        launcher = (files / "thunar").read_text()
        self.assertIn('exec /usr/bin/thunar "$@"', launcher)
        self.assertIn('LD_PRELOAD=/usr/lib/kazeni/libkazeni-files.so', launcher)
        self.assertIn('"/usr/lib/kazeni/libkazeni-files.so"', (files / "fallback.c").read_text())
        self.assertEqual((files / "service.conf").read_text().splitlines(), [
            "[Service]", "ExecStart=", "ExecStart=/usr/local/bin/thunar --daemon",
        ])
        self.assertIn('"$pkgdir/usr/lib/systemd/user/thunar.service.d/kazeni.conf"', RECIPE)
        self.assertIn('"$pkgdir/usr/local/bin/Thunar"', RECIPE)
        self.assertIn('"$pkgdir/usr/local/bin/thunar"', RECIPE)
        self.assertIn('"$pkgdir/usr/lib/kazeni/libkazeni-files.so"', RECIPE)
        self.assertLessEqual({"glycin", "glib2", "glibc", "gdk-pixbuf2"}, depends("kazeni-desktop"))

    def test_svg_decoder_keeps_the_packaged_sandbox_configuration(self):
        wrapper = (ROOT / "desktop/files/glycin-svg").read_text().splitlines()
        # The sandbox mounts /usr but has no /bin.
        self.assertEqual(wrapper[0], "#!/usr/bin/sh")
        self.assertEqual(wrapper[-2:], [
            "export MALLOC_ARENA_MAX=1",
            'exec /usr/lib/glycin-loaders/2+/glycin-svg "$@"',
        ])
        self.assertIn('install -Dm644 "/usr/share/$svg" "$share/files/$svg"', RECIPE)
        self.assertIn('"/usr/share/kazeni/files:"', (ROOT / "desktop/files/fallback.c").read_text())
        self.assertIn('"$pkgdir/usr/lib/kazeni/glycin-svg"', RECIPE)

    def test_gtk_fallback_theme_is_packaged_and_selected_by_default(self):
        gtk = ROOT / "desktop/gtk"
        theme = ConfigParser()
        theme.read(gtk / "icon-theme.index")
        self.assertEqual(theme["Icon Theme"]["Inherits"], "Adwaita")
        self.assertEqual(theme["Icon Theme"]["Directories"], "48x48/status")
        self.assertEqual(theme["48x48/status"].getint("Size"), 48)
        self.assertEqual(theme["48x48/status"]["Type"], "Scalable")
        self.assertLessEqual(theme["48x48/status"].getint("MinSize"), 16)
        self.assertGreaterEqual(theme["48x48/status"].getint("MaxSize"), 96)
        settings = ConfigParser()
        settings.read([gtk / "settings.ini", gtk / "90-kazeni.gschema.override"])
        self.assertEqual(settings["Settings"]["gtk-icon-theme-name"], "Kazeni")
        self.assertEqual(settings["org.gnome.desktop.interface"]["icon-theme"], "'Kazeni'")

        desktop = RECIPE.split("package_kazeni-desktop() {", 1)[1].split("package_kazeni-live() {", 1)[0]
        self.assertIn('local icons="$pkgdir/usr/share/icons/Kazeni"', desktop)
        self.assertIn('icon-theme.index" "$icons/index.theme"', desktop)
        self.assertIn('ln -s /usr/share/icons/AdwaitaLegacy/48x48/status/image-missing.png '
                      '"$icons/48x48/status/image-missing.png"', desktop)
        self.assertIn('ln -s image-missing.png "$icons/48x48/status/image-missing-symbolic.png"', desktop)
        self.assertIn('"$pkgdir/usr/share/libalpm/hooks/zz-kazeni-icon-cache.hook"', desktop)
        self.assertLessEqual({"adwaita-icon-theme", "adwaita-icon-theme-legacy", "gtk-update-icon-cache",
                              "gsettings-desktop-schemas"}, depends("kazeni-desktop"))

        hook = (gtk / "kazeni-icon-cache.hook").read_text().splitlines()
        self.assertIn("Type = Package", hook)
        self.assertIn("When = PostTransaction", hook)
        self.assertEqual({line for line in hook if line.startswith("Operation = ")},
                         {"Operation = Install", "Operation = Upgrade"})
        self.assertEqual({line.removeprefix("Target = ") for line in hook if line.startswith("Target = ")},
                         {"kazeni-desktop", "adwaita-icon-theme", "adwaita-icon-theme-legacy", "gtk-update-icon-cache"})
        self.assertIn("Exec = /usr/bin/gtk-update-icon-cache -f --include-image-data /usr/share/icons/Kazeni", hook)

    @unittest.skipUnless(shutil.which("gtk-update-icon-cache"), "GTK icon cache generator unavailable")
    def test_gtk_fallback_cache_embeds_pixels_from_a_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            theme = Path(folder) / "Kazeni"
            status = theme / "48x48/status"
            status.mkdir(parents=True)
            shutil.copyfile(ROOT / "desktop/gtk/icon-theme.index", theme / "index.theme")
            (status / "image-missing.png").symlink_to(ROOT / "site/root/icon-512.png")
            cache = theme / "icon-theme.cache"
            command = ["gtk-update-icon-cache", "-q", "-f"]
            subprocess.run([*command, "--index-only", theme], check=True)
            self.assertNotIn(b"GdkP", cache.read_bytes())
            subprocess.run([*command, "--include-image-data", theme], check=True)
            self.assertIn(b"GdkP", cache.read_bytes())
            subprocess.run(["gtk-update-icon-cache", "-q", "--validate", theme], check=True)

    def test_qlogic_firmware_is_in_the_image_and_desktop_package(self):
        packages = (ROOT / "iso/packages.x86_64").read_text().splitlines()
        manifest = dict(line.split() for line in (ROOT / "iso/manifest.x86_64").read_text().splitlines())
        self.assertIn("linux-firmware-qlogic", packages)
        self.assertIn("linux-firmware-qlogic", depends("kazeni-desktop"))
        self.assertEqual(manifest["linux-firmware-qlogic"], manifest["linux-firmware"])

    def test_the_live_overlay_has_only_files_for_the_live_image(self):
        # Everything here is removed from an installed system. Other files belong in packaging/system.
        files = {str(path.relative_to(ROOT / "iso/airootfs")) for path in (ROOT / "iso/airootfs/usr").rglob("*")
                 if path.is_file() and "__pycache__" not in path.parts}
        self.assertEqual(files, {"usr/lib/initcpio/install/kazeni_local_firmware",
                                 "usr/local/bin/kazeni-install", "usr/local/lib/kazeni/packages.py",
                                 "usr/local/lib/kazeni/scratch"})
        self.assertEqual({path.name for path in (ROOT / "iso/airootfs/etc").iterdir()},
                         {"group", "hostname", "locale.conf", "passwd", "shadow", "subgid", "subuid",
                          "mkinitcpio.conf.d", "profile.d", "sudoers.d", "systemd", "udev"})

    def test_one_version_everywhere(self):
        version = re.search(r"^pkgver=(.+)$", RECIPE, re.M)[1]
        self.assertIn(f"iso_version={version}\n", (ROOT / "iso/profiledef.sh").read_text())
        for name in ("kazeni/controller.py", "kazeni/mcp.py", "kazeni/studio_api.py", "kazeni/ci_api.py",
                     "kazeni/clients.py", "Makefile"):
            self.assertIn(version, (ROOT / name).read_text(), name)
        installer = (ROOT / "iso/airootfs/usr/local/bin/kazeni-install").read_text()
        self.assertIn(f'write("etc/kazeni-installed", "{version}\\n")', installer)
        for path in (ROOT / "packaging/migrations").glob("*/[!.]*"):
            match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)-\d{2}-[a-z0-9-]+", path.name)
            self.assertIsNotNone(match, path)
            self.assertLessEqual(tuple(map(int, match.groups())), tuple(map(int, version.split("."))), path)
            self.assertTrue(os.access(path, os.X_OK), path)

    def test_identity(self):
        text = (ROOT / "packaging/system/etc/os-release").read_text()
        fields = dict(line.split("=", 1) for line in text.splitlines())
        self.assertEqual((fields["ID"], fields["ID_LIKE"], fields["NAME"]), ("kazeni", "arch", '"Kazeni OS"'))
        self.assertEqual(fields["HOME_URL"], '"https://kazenios.org"')
        self.assertNotIn("archlinux", text)
        shell = subprocess.run(["sh", "-c", '. "$1"; echo "$PRETTY_NAME $VERSION_ID"', "sh",
                                ROOT / "packaging/system/etc/os-release"], capture_output=True, text=True, check=True)
        self.assertEqual(shell.stdout, "Kazeni OS @VERSION@\n")
        config = (ROOT / "packaging/system/etc/xdg/fastfetch/config.jsonc").read_text()
        config = json.loads("\n".join(line for line in config.splitlines() if not line.lstrip().startswith("//")))
        self.assertTrue((ROOT / "packaging/system" / config["logo"]["source"].lstrip("/")).is_file())
        self.assertIn("os", config["modules"])  # Fastfetch shows only the lines that a configuration names.
        self.assertNotIn("localip", config["modules"])

    def test_a_failed_migration_does_not_hold_up_the_desktop(self):
        units = ROOT / "packaging/system/usr/lib/systemd/user"
        # With its default dependencies, the notice would start basic.target and so the failed step, in a loop.
        self.assertIn("DefaultDependencies=no", (units / "kazeni-migrate-notice.service").read_text())
        migrate = (units / "kazeni-migrate.service").read_text()
        for line in ("DefaultDependencies=no", "StartLimitBurst=1", "TimeoutStartSec=30"):
            self.assertIn(line, migrate.splitlines())
        self.assertRegex(migrate, "(?m)^Before=basic.target")

    def test_the_private_key_stays_outside_the_container(self):
        script = (ROOT / "scripts/build-repository").read_text()
        container = script[script.index('"$engine" run'):script.index("package_source.py finish")]
        for word in ("GNUPGHOME", "gpg ", "--privileged", "$key", "$name"):
            self.assertNotIn(word, container)
        self.assertNotIn("--export-secret", script)

    @unittest.skipUnless(shutil.which("gpg"), "Needs GnuPG")
    def test_build_repository_needs_one_named_key(self):
        with tempfile.TemporaryDirectory() as home:
            for arguments in ((), ("x",), ("--key", "", "x"), ("--key", "-a", "x"), ("--key", "nobody", home + "/x")):
                with self.subTest(arguments=arguments):
                    result = subprocess.run([ROOT / "scripts/build-repository", *arguments], capture_output=True, text=True,
                                            env=dict(os.environ, GNUPGHOME=home, PATH="/usr/bin:/bin"))
                    self.assertNotEqual(result.returncode, 0)

    @unittest.skipUnless(shutil.which("gpg"), "Needs GnuPG")
    def test_an_earlier_quickshell_needs_the_signature_of_the_chosen_key(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            home, source, output = (folder / name for name in ("home", "source", "output"))
            for path in (home, source, output):
                path.mkdir(mode=0o700)
            env = dict(os.environ, GNUPGHOME=str(home))
            self.addCleanup(subprocess.run, ["gpgconf", "--homedir", home, "--kill", "all"], capture_output=True)

            def gpg(*args):
                return subprocess.run(["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", "", *args],
                                      env=env, check=True, capture_output=True, text=True).stdout
            for name in ("owner", "stranger"):
                gpg("--quick-generate-key", f"{name}@test.invalid", "ed25519", "sign", "1d")

            def package(name, *signers, late=""):
                path = source / f"quickshell-{name}-1-x86_64.pkg.tar.zst"
                path.write_text(name)
                if signers:
                    gpg(*(word for signer in signers for word in ("--local-user", f"{signer}@test.invalid")), "--detach-sign", str(path))
                path.write_text(name + late)
                return path.name
            good = package("good", "owner")
            # A source has a directory for each release. A copy that is not signed never takes the place of a good one.
            for number, name in (("0.52.0-1", good), ("0.51.0-1", good), ("0.52.0-1", package("inside", "owner"))):
                (source / number).mkdir(exist_ok=True)
                for ending in ("", ".sig"):
                    shutil.copy(source / f"{name}{ending}", source / number)
            (source / "0.51.0-1" / f"{good}.sig").write_text("junk")
            inside = "quickshell-inside-1-x86_64.pkg.tar.zst"
            for ending in ("", ".sig"):
                (source / f"{inside}{ending}").unlink()
            package("changed", "owner", late="x")
            package("foreign", "stranger")
            package("both", "stranger", "owner")
            package("unsigned")
            (source / "quickshell-link-1-x86_64.pkg.tar.zst").symlink_to(source / good)
            shutil.copy(source / f"{good}.sig", source / "quickshell-link-1-x86_64.pkg.tar.zst.sig")

            def copy(key):
                return subprocess.run([ROOT / "scripts/signed-quickshell", key, source, output], env=env, capture_output=True, text=True)
            result = copy("owner@test.invalid")
            self.assertEqual((result.returncode, sorted(path.name for path in output.iterdir())), (0, [good, f"{good}.sig", inside, f"{inside}.sig"]))
            for name in ("changed", "foreign", "both", "unsigned"):
                self.assertIn(f"quickshell-{name}-1-x86_64.pkg.tar.zst is not used again", result.stderr)
            self.assertNotEqual(copy("test.invalid").returncode, 0)  # Two keys match.
            # An expired key is not good any more.
            gpg("--quick-set-expire", gpg("--with-colons", "--list-keys", "owner@test.invalid").split("fpr:")[1].strip(":\n").split(":")[0],
                "seconds=1")
            time.sleep(2)
            copy("owner@test.invalid")
            self.assertEqual(list(output.iterdir()), [])

    def test_every_use_of_an_earlier_quickshell_is_checked(self):
        repository, image = ((ROOT / "scripts" / name).read_text() for name in ("build-repository", "build-iso"))
        self.assertIn("src=$previous,dst=/previous", repository)
        self.assertIn("src=$checked,dst=/previous", image)
        for script in (repository, image):
            self.assertLess(script.index("scripts/signed-quickshell "), script.index("dst=/previous"))
        for arguments in (("--source", "/"), ("--key", "x"), ("--source", "/nowhere", "--key", "x"), ("--source", "/", "--key", "-x")):
            result = subprocess.run([ROOT / "scripts/build-iso", *arguments], capture_output=True, env={"PATH": "/usr/bin:/bin"})
            self.assertEqual(result.returncode, 2, arguments)


if __name__ == "__main__":
    unittest.main()
