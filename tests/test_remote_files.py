import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from kazeni import remote_files
from kazeni.studio_store import Conflict, digest


class RemoteFilesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "work"
        self.repo.mkdir()
        self.mission = SimpleNamespace(repo=self.repo)
        self.git("init", "-q")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args])

    def put(self, path, data):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def test_list_filters_and_pages(self):
        for number in range(101):
            self.put(f"src/File-{number:03}.txt", b"")
        self.put(".env.production", b"secret")
        self.put("certs/service.PEM", b"secret")
        self.put("deleted.txt", b"")
        self.put("src/replaced.txt", b"")
        (self.repo / "link").symlink_to("src/File-000.txt")
        self.git("add", "--", ".")
        self.put("ignored.txt", b"")
        (self.repo / "deleted.txt").unlink()
        (self.repo / "src/replaced.txt").unlink()
        (self.repo / "src/replaced.txt").symlink_to("File-000.txt")
        first = remote_files.files(self.mission)
        self.assertEqual(first["total"], 101)
        self.assertEqual(len(first["items"]), 100)
        self.assertEqual(remote_files.files(self.mission, "FILE-", 100), {
            "items": ["src/File-100.txt"], "total": 101, "offset": 100,
        })
        self.assertEqual(remote_files.files(self.mission, "missing")["items"], [])

    def test_save_uses_contents_and_preserves_index(self):
        path = "source [1].txt"
        file = self.put(path, b"before\r\n")
        file.chmod(0o755)
        self.git("add", "--", path)
        index = (self.repo / ".git/index").read_bytes()
        opened = remote_files.read(self.mission, path)
        self.assertEqual(opened, dict(path=path, text="before\r\n", stamp=digest(b"before\r\n")))
        edit = "café\r\n"
        self.assertEqual(remote_files.save(self.mission, path, opened["stamp"], edit),
                         dict(path=path, stamp=digest(edit.encode())))
        self.assertEqual(file.read_bytes(), edit.encode())
        self.assertEqual(file.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.repo / ".git/index").read_bytes(), index)
        with self.assertRaises(Conflict):
            remote_files.save(self.mission, path, opened["stamp"], "stale")
        self.assertEqual(file.read_bytes(), edit.encode())

    def test_refuses_unsafe_paths_and_non_text(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside")
        self.put("nested/file.txt", b"text")
        self.put("bin", b"a" * 8192 + b"\0")
        self.put("invalid", b"\xff")
        self.put("oversize", b"x" * (remote_files.MAX_BYTES + 1))
        self.put(".env", b"secret")
        self.put("safe", b"text")
        self.git("add", "--", ".")
        self.put("untracked", b"untracked")
        (self.repo / "nested/file.txt").unlink()
        (self.repo / "nested").rmdir()
        (self.repo / "nested").symlink_to(self.root)
        with (self.repo / "safe").open("rb") as stream:
            stamp = digest(stream.read())
        for path in ("../outside.txt", str(outside), ".git/config", ".env",
                     "untracked", "nested/file.txt", "bin", "invalid", "oversize"):
            with self.subTest(path=path):
                with self.assertRaises((ValueError, PermissionError)):
                    remote_files.read(self.mission, path)
                with self.assertRaises((ValueError, PermissionError)):
                    remote_files.save(self.mission, path, stamp, "replacement")
        for text in ("é" * (remote_files.MAX_BYTES // 2 + 1), "\x00", "\ud800"):
            with self.assertRaises(ValueError):
                remote_files.save(self.mission, "safe", stamp, text)
        self.assertEqual(outside.read_text(), "outside")

    def test_environment_and_infrastructure_secrets_are_private(self):
        for name in (".envrc", "kubeconfig", "terraform.tfstate", "terraform.tfstate.backup", "prod.tfvars"):
            with self.subTest(name=name), self.assertRaises(PermissionError):
                remote_files._path_parts("config/" + name)
        self.assertEqual(remote_files._path_parts("infra/main.tf"), ["infra", "main.tf"])

    def test_simultaneous_saves_allow_one_edit(self):
        path = "file.txt"
        file = self.put(path, b"before")
        self.git("add", "--", path)
        stamp = remote_files.read(self.mission, path)["stamp"]

        def edit(text):
            try:
                remote_files.save(self.mission, path, stamp, text)
            except Conflict:
                return None
            return text

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(edit, ("first", "second")))
        self.assertEqual([result for result in results if result], [file.read_text()])
