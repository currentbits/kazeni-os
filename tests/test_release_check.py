"""The release check finds Windows files in a Git history and in a small hand-made ISO."""
import base64
import bz2
import lzma
import os
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_image  # noqa: E402
import release_inventory  # noqa: E402

spec = importlib.util.spec_from_file_location("release_check", ROOT / "scripts/release-check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

PE = b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0" + b"made for a test"
KERNEL = "/usr/lib/modules/7.0-arch1-1/vmlinuz"


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


def tarred(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for name, content in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
    return data.getvalue()


def squashfs(files):
    """Write an uncompressed squashfs 4.0 with whole blocks and no fragments."""
    block = 1 << 17
    tree, data, inodes, directories = {}, bytearray(bytes(96)), bytearray(), bytearray()
    for path, content in files.items():
        *parents, name = path.strip("/").split("/")
        place = tree
        for parent in parents:
            place = place.setdefault(parent, {})
        place[name] = content

    def stored(raw):
        return b"".join(struct.pack("<H", 0x8000 | len(part)) + part for part in
                        (raw[start:start + 8192] for start in range(0, len(raw), 8192)))

    def reference(offset):
        return offset // 8192 * 8194, offset % 8192

    def node(item):
        head = struct.pack("<HHHHII", 2 if isinstance(item, bytes) else 1, 0o755, 0, 0, 0, 1)
        if isinstance(item, bytes):
            start = len(data)
            data.extend(item)
            sizes = [min(block, len(item) - at) | 1 << 24 for at in range(0, len(item), block)]
            body = struct.pack(f"<IIII{len(sizes)}I", start, 0xFFFFFFFF, 0, len(item), *sizes)
        else:
            children = [(name.encode(), node(child), 2 if isinstance(child, bytes) else 1)
                        for name, child in sorted(item.items())]
            listing = b"".join(struct.pack("<IIIHhHH", 0, reference(at)[0], 0, reference(at)[1], 0, kind, len(name) - 1)
                               + name for name, at, kind in children)
            where = reference(len(directories))
            directories.extend(listing)
            body = struct.pack("<IIHHI", where[0], 2, len(listing) + 3, where[1], 0)
        offset = len(inodes)
        inodes.extend(head + body)
        return offset

    root = reference(node(tree))
    table = stored(bytes(inodes))
    head = struct.pack("<5I6H8Q", 0x73717368, len(files) * 8, 0, block, 0, 1, 17, 0, 0, 4, 0, root[0] << 16 | root[1],
                       0, 0, 0, len(data), len(data) + len(table), 0, 0)
    return head + bytes(data[96:]) + table + stored(bytes(directories))


def fat(files):
    """Write a FAT12 image with short names in its root directory."""
    table, entries, clusters = [0xFF8, 0xFFF], b"", b""
    for name, content in files.items():
        stem, _, suffix = name.partition(".")
        first, count = len(table), -(-len(content) // 512)
        table += [*range(first + 1, first + count), 0xFFF]
        clusters += content.ljust(count * 512, b"\0")
        entries += (stem.ljust(8) + suffix.ljust(3)).encode() + b"\x20" + bytes(14) + struct.pack("<HI", first, len(content))
    table += [0] * (len(table) % 2)
    packed = b"".join((a | b << 12).to_bytes(3, "little") for a, b in zip(table[::2], table[1::2])).ljust(512, b"\0")
    boot = bytearray(512)
    struct.pack_into("<HBHBHHBH", boot, 11, 512, 1, 1, 1, 16, 64, 0xF8, 1)
    boot[510:] = b"\x55\xaa"
    return (bytes(boot) + packed + entries.ljust(512, b"\0") + clusters).ljust(64 * 512, b"\0")


def cpio(files):
    data = b""
    for name, content in {**files, "TRAILER!!!": b""}.items():
        fields = [0, 0o100644, 0, 0, 1, 0, len(content), 0, 0, 0, 0, len(name) + 1, 0]
        data += b"070701" + b"".join(b"%08X" % field for field in fields) + name.encode() + b"\0"
        data += bytes(-len(data) % 4) + content
        data += bytes(-len(data) % 4)
    return data


def package(name, files, licence="MIT", version="7.0-1", **fields):
    """Return the pacman database entries for an installed package."""
    fields = dict(dict(NAME=name, VERSION=version, BASE=name, URL="https://example.invalid", LICENSE=licence), **fields)
    text = "".join(f"%{key}%\n{value}\n\n" for key, value in fields.items() if value is not None)
    mtree = "#mtree\n" + "".join(f".{path} time=1.0 size={len(data)} sha256digest={hashlib.sha256(data).hexdigest()}\n"
                                 for path, data in files.items())
    place = f"/var/lib/pacman/local/{name}-{version}/"
    listing = "%FILES%\n" + "".join(path[1:] + "\n" for path in files)
    return {**files, place + "desc": text.encode(), place + "files": listing.encode(),
            place + "mtree": gzip.compress(mtree.encode())}


def database(*names):
    return tarred({f"{name}-7.0-1/desc": f"%NAME%\n{name}\n\n%VERSION%\n7.0-1\n\n".encode() for name in names})


def root_files(**changes):
    offline = "/usr/local/share/kazeni/offline/"
    return {**package("linux", {KERNEL: PE}, "GPL-2.0-only WITH Linux-syscall-note"),
            offline + "core.db": database("linux"), offline + "extra.db": database("tree"),
            offline + "tree.pkg.tar.zst": tarred({
                ".PKGINFO": b"# made for a test\npkgname = tree\npkgbase = tree\npkgver = 7.0-1\nlicense = GPL-2.0-or-later\n",
                "usr/bin/tree": b"tree"}), **changes}


class Classify(unittest.TestCase):
    def test_contents_decide_whatever_the_name_is(self):
        disc = bytes(0x8001) + b"CD001"
        for head in (PE, b"QFI\xfb" + bytes(9), b"MSCF" + bytes(9), b"MSWIM\0\0\0", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
                     b"vhdxfile", b"KDMV", bytes(512) + b"EFI PART", b"\xeb\x52\x90NTFS    ", disc):
            with self.subTest(head=head[:12]):
                self.assertTrue(check.classify("docs/notes.txt", head))

    def test_names_decide_when_the_contents_do_not(self):
        for name in ("a.iso", "a.WIM", "b/setup.exe", "x.dll", "driver.sys", "disk.qcow2", "netkvm.inf", "viostor.cat",
                     "virtio-win-0.1.302", "vs_BuildTools.config", "vc_redist.x64", "update.msu"):
            with self.subTest(name=name):
                self.assertIn("named like", check.classify(name, b"text"))

    def test_ordinary_files_pass(self):
        for name, head in (("systemd/user/default.target", b"[Unit]"), ("boot/initramfs.img", b"070701"),
                           ("README.md", b"MZ is how a DOS program begins" + bytes(80)), ("man/qemu-ga-ref.7", b".TH"),
                           ("scripts/windows-image.py", b"#!/usr/bin/env python3"), ("sys", b""), ("firmware.bin", b"\0\1")):
            with self.subTest(name=name):
                self.assertIsNone(check.classify(name, head))

    def test_archives_are_opened(self):
        large = PE + os.urandom(300_000)  # More than one read of the beginning, and more than bzip2 can start with.
        tar = tarred({"x/notes": large})
        plain = gzip.decompress(tar) if tar[:2] == b"\x1f\x8b" else release_image.unpack(tar, 2 ** 24) or tar
        for name, data in (("tools.whl", zipped({"pip/t64.dat": PE})), ("a.tgz", tarred({"x/notes": PE})),
                           ("blob.gz", gzip.compress(PE)), ("blob.bz2", bz2.compress(large)),
                           ("a.tar.bz2", bz2.compress(plain)), ("blob.xz", lzma.compress(large)),
                           ("two.tgz", gzip.compress(plain[:100]) + gzip.compress(plain[100:])),
                           ("two.gz", gzip.compress(PE[:10]) + gzip.compress(PE[10:] + bytes(100)))):
            with self.subTest(name=name):
                found = list(check.inspect(release_image.File(name, len(data), lambda limit, data=data: data[:limit])))
                self.assertEqual(len(found), 1)
                self.assertTrue(found[0][0].startswith(name + "!"))


    def test_closed_archives_and_secrets_are_named(self):
        key = b"-----BEGIN OPENSSH PRIVATE " + b"KEY-----\n"
        answer = "<AdministratorPassword>" + "<Value>hunter2</Value>"
        for head, reason in ((b"7z\xbc\xaf\x27\x1c" + bytes(9), "7z"), (b"Rar!\x1a\x07\1\0", "RAR"),
                             (key + b"b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAA\n", "private key"),
                             (answer.encode(), "password"), (answer.encode("utf-16"), "password")):
            with self.subTest(reason=reason):
                self.assertIn(reason, check.classify("notes.txt", head))
        long = b"b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAA"
        self.assertIn("private key", check.classify("a.json", b'{"private_key": "' + key[:-1] + b"\\n" + long))
        self.assertIn("private key", check.classify("a.pem", key + b"Proc-Type: 4,ENCRYPTED\nDEK-Info: AES\n\n" + long))
        for value in ("P@$$w0rd", "a{b"):
            self.assertIn("password", check.classify("a.txt", (
                '<Password wcm:action="add"><PlainText>true</PlainText>' + f"<Value>{value}</Value>").encode()))
        began = time.monotonic()
        self.assertIsNone(check.classify("a.txt", key[:-1] + b"\n" + b"x: " * 20_000))
        many = gzip.compress(b"") * 30_000 + gzip.compress(PE)
        self.assertEqual(release_image.unpack(many, 2 ** 20), PE)
        self.assertLess(time.monotonic() - began, 10)
        for name, reason in (("Kazeni trial (TEST ONLY)", check.TEST_KEY), ("Kazeni OS", None)):
            packet = b"\x98\x33" + bytes(51) + b"\xb4" + bytes([len(name)]) + name.encode() + bytes(80)
            data = base64.encodebytes(packet).decode()
            for block in (data, "Comment: x\n\n" + data, "\n" + data + "=abcd\n"):
                text = f"Server =\n-----BEGIN PGP PUBLIC KEY BLOCK-----\n{block}-----END PGP PUBLIC KEY BLOCK-----\n"
                self.assertEqual(check.classify("source.conf", text.encode()), reason)
        for head in (key + b"...\n", b"<AdministratorPassword>" + b"<Value>{password}</Value>", b"\x7fELF" + key + b"A" * 60):
            self.assertIsNone(check.classify("notes.txt", head))


class History(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q", "-b", "main")
        self.commit("notes.txt", b"hello")

    def git(self, *args):
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=T", "-c", "user.email=t@localhost", *args],
                       check=True, capture_output=True)

    def commit(self, name, data):
        (self.repo / name).write_bytes(data)
        self.git("add", "-A")
        self.git("commit", "-qm", name)

    def test_clean_tree_and_history(self):
        self.assertEqual(check.check_tree(self.repo), (1, []))
        self.assertEqual(check.check_history(self.repo), (1, []))

    def test_a_deleted_file_is_still_in_the_history(self):
        self.commit("picture.png", PE)
        self.commit("old.wim", b"")
        self.git("rm", "-q", "picture.png", "old.wim")
        self.git("commit", "-qm", "remove")
        self.assertEqual(check.check_tree(self.repo), (1, []))
        count, found = check.check_history(self.repo)
        self.assertEqual(count, 3)
        self.assertEqual([path.split(" ")[0] for path, _ in found], ["old.wim", "picture.png"])

    def test_every_name_of_one_blob_counts(self):
        self.commit("tool.exe", b"hello")
        self.assertIn(("tool.exe", "named like a Windows program"), check.check_history(self.repo)[1])

    def test_a_test_key_needs_the_flag(self):
        key = base64.encodebytes(b"Kazeni trial (TEST ONLY)").decode()
        self.commit("source.conf", ("-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n" + key
                                    + "-----END PGP PUBLIC KEY BLOCK-----\n").encode())
        for flags, code in ((), 1), (("--allow-test-key",), 0):
            result = subprocess.run([sys.executable, ROOT / "scripts/release-check.py", "--repo", self.repo, *flags],
                                    capture_output=True, text=True)
            self.assertEqual((result.returncode, check.TEST_KEY in result.stdout), (code, bool(code)))

    @unittest.skipUnless(shutil.which("xorriso"), "xorriso is not installed")
    def test_an_image_that_is_too_large_for_github_is_not_a_pass(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "large.iso"
        for size, words in ((check.LIMIT, "GitHub accepts only files below"), (check.LIMIT - 2**20, "1 MiB below the limit")):
            with self.subTest(size=size), open(path, "wb") as image:
                image.truncate(size)
                result = subprocess.run([sys.executable, ROOT / "scripts/release-check.py", "--repo", self.repo, "--iso", path],
                                        capture_output=True, text=True)
                self.assertIn(words, result.stdout)
                self.assertNotEqual(result.returncode, 0)

    def test_other_branches_only_on_request(self):
        self.git("switch", "-qc", "other")
        self.commit("driver.bin", PE)
        self.git("switch", "-q", "main")
        self.assertEqual(check.check_history(self.repo)[1], [])
        self.assertEqual(len(check.check_history(self.repo, every=True)[1]), 1)

    def test_new_files_count_and_ignored_files_do_not(self):
        (self.repo / ".gitignore").write_text("out/\n")
        (self.repo / "out").mkdir()
        (self.repo / "out/a.exe").write_bytes(PE)
        self.assertEqual(check.check_tree(self.repo)[1], [])
        (self.repo / "b.bin").write_bytes(PE)
        self.assertEqual([path for path, _ in check.check_tree(self.repo)[1]], ["b.bin"])

    def test_a_shallow_clone_is_not_a_pass(self):
        self.commit("more.txt", b"more")
        clone = self.repo / "clone"
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{self.repo}", clone], check=True, capture_output=True)
        result = subprocess.run([sys.executable, ROOT / "scripts/release-check.py", "--repo", clone],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("incomplete", result.stderr)


@unittest.skipUnless(shutil.which("xorriso"), "xorriso is not installed")
class Iso(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def build(self, root, *, efi=None, initramfs=None, **extra):
        tree = Path(tempfile.mkdtemp(dir=self.root))
        files = {"kazeni/x86_64/airootfs.sfs": squashfs(root), "EFI/efi.img": fat({"BOOTX64.EFI": PE, **(efi or {})}),
                 "kazeni/boot/initramfs-linux.img": cpio(initramfs or {"init": b"#!/bin/sh"}), **extra}
        for name, data in files.items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_bytes(data)
        path = tree.with_suffix(".iso")
        subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-r", "-o", path, "-eltorito-alt-boot", "-e", "EFI/efi.img",
                        "-no-emul-boot", tree], check=True, capture_output=True)
        return path

    def check(self, path):
        entries = json.loads(check.ALLOWLIST.read_text())
        with release_image.Image(path) as image:
            _, found, accepted = check.check_iso(image, release_inventory.packages(image.root), entries)
        return [place for place, _ in found], [place for place, _ in accepted]

    def test_a_kernel_from_its_package_and_its_copies_are_accepted(self):
        found, accepted = self.check(self.build(root_files(), **{"boot/vmlinuz-linux": PE}))
        self.assertEqual(found, [])
        self.assertEqual(sorted(accepted), ["/usr/lib/modules/7.0-arch1-1/vmlinuz", "efi1:/BOOTX64.EFI", "iso:/boot/vmlinuz-linux"])

    def test_windows_files_are_found_in_every_part(self):
        other = PE + b"!"
        found, _ = self.check(self.build(
            root_files(**{"/opt/kazeni/a.bin": other, "/opt/b.zip": zipped({"c": other}), "/opt/disk": b"QFI\xfb" + bytes(200_000)}),
            efi={"TOOL.BIN": other}, initramfs={"init": b"", "usr/d": other}, **{"extra/setup.msi": b"text"}))
        self.assertEqual(sorted(found), ["/opt/b.zip!c", "/opt/disk", "/opt/kazeni/a.bin", "efi1:/TOOL.BIN",
                                         "iso:/extra/setup.msi", "iso:/kazeni/boot/initramfs-linux.img!/usr/d"])

    def test_a_changed_or_unowned_file_is_not_accepted(self):
        changed = root_files()
        changed[KERNEL] = PE + b"changed"
        unowned = root_files()
        unowned["/usr/lib/modules/8.0-arch1-1/vmlinuz"] = PE + b"!"
        self.assertIn(KERNEL, self.check(self.build(changed))[0])
        self.assertEqual(self.check(self.build(unowned))[0], ["/usr/lib/modules/8.0-arch1-1/vmlinuz"])

    def test_the_command_reports_and_writes_the_inventory(self):
        repo = self.root / "repo"
        repo.mkdir()
        for command in (["init", "-q"], ["-c", "user.name=T", "-c", "user.email=t@localhost", "commit", "-q",
                                        "--allow-empty", "-m", "start"]):
            subprocess.run(["git", "-C", repo, *command], check=True)
        root = root_files(**package("kazeni-desktop", {"/usr/share/kazeni/store/x/icon.png": b"png"},
                                    "LicenseRef-Kazeni-Development", URL=""),
                          **package("kazeni-portal-hyprland", {
                              "/usr/lib/kazeni/xdg-desktop-portal-hyprland": b"portal",
                              "/usr/share/licenses/kazeni-portal-hyprland/LICENSE": b"license",
                          }, "BSD-3-Clause"),
                          **package("wifi", {"/usr/lib/firmware/wifi.bin": b"1"}, "custom"), **{"/opt/kazeni/F.ttf": b"font"})
        command = [sys.executable, ROOT / "scripts/release-check.py", "--repo", repo, "--inventory", self.root / "out", "--iso"]
        result = subprocess.run([*command, self.build(root)], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("Accepted " + KERNEL, result.stdout)
        value = json.loads((self.root / "out/licences.json").read_text())
        rows = {row["name"]: row for row in value["packages"]}
        self.assertEqual({name: (row["origin"], row["attention"], row["installed"]) for name, row in rows.items()}, {
            "kazeni-desktop": ("Kazeni", ["custom"], True), "linux": ("Arch (core)", ["copyleft"], True),
            "kazeni-portal-hyprland": ("Kazeni", [], True),
            "tree": ("Arch (extra)", ["copyleft"], False), "wifi": ("Kazeni", ["custom", "firmware"], True)})
        self.assertEqual(rows["kazeni-portal-hyprland"]["licence_files"],
                         ["/usr/share/licenses/kazeni-portal-hyprland/LICENSE"])
        self.assertEqual({asset["path"]: asset["kind"] for asset in value["assets"]}, {
            "/opt/kazeni/F.ttf": "font", "/usr/share/kazeni/store/x/icon.png": "image",
            "/usr/local/share/kazeni/offline/tree.pkg.tar.zst": "package"})
        self.assertIn("| linux | 7.0-1 |", (self.root / "out/licences.md").read_text())
        bad = self.build({**root, "/opt/kazeni/x.dll": b""})
        result = subprocess.run([*command, bad], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("/opt/kazeni/x.dll", result.stdout)

    def test_a_damaged_image_is_not_a_pass(self):
        path = self.build(root_files())
        data = path.read_bytes()
        place = data.index(b"hsqs")
        path.write_bytes(data[:place + 64] + b"\xff" * 32 + data[place + 96:])
        result = subprocess.run([sys.executable, ROOT / "scripts/release-check.py", "--iso", path], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("could not finish", result.stderr)


class Inventory(unittest.TestCase):
    def test_marks_follow_the_stated_licence(self):
        for licences, marks in (([], ["missing"]), (["custom:none"], ["missing", "custom"]), (["MIT"], []),
                                (["GPL"], ["not SPDX", "copyleft"]), (["LGPL-2.1-or-later OR MIT"], ["copyleft"]),
                                (["LicenseRef-Qt-Commercial"], ["custom", "limited"]), (["proprietary"], ["limited"]),
                                (["BSD-3-Clause"], []), (["Apache-2.0 WITH LLVM-exception"], [])):
            with self.subTest(licences=licences):
                self.assertEqual(release_inventory.attention(licences, []), marks)

    def test_recipes_use_the_names_of_the_arch_projects(self):
        self.assertTrue(release_inventory.recipe("tree", "1:2-1").endswith("/packages/unix-tree/-/tree/1-2-1"))
        self.assertIn("/packages/libsigcplusplus/", release_inventory.recipe("libsigc++", "1-1"))

    def test_the_allowlist_names_exact_files_and_says_why(self):
        for entry in json.loads(check.ALLOWLIST.read_text()):
            with self.subTest(path=entry["path"]):
                self.assertEqual(set(entry), {"package", "path", "why"})
                self.assertNotRegex(entry["path"].replace("{version}", ""), r"[*?{}\[\]]")
                self.assertGreater(len(entry["why"]), 30)

    def test_the_iso_build_includes_the_windows_builder(self):
        script = (ROOT / "scripts/build-packages").read_text()
        self.assertIn("scripts/{kazeni-mcp,windows-image.py,windows-tools.json,windows-js}", script)
        self.assertIn("scripts/windows-{image.py,tools.json}", (ROOT / "packaging/PKGBUILD").read_text())
        self.assertIn("libisoburn", (ROOT / "iso/packages.x86_64").read_text().split())


if __name__ == "__main__":
    unittest.main()
