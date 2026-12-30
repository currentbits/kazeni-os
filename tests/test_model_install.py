"""Model bundle lifecycle with tiny fixtures and explicit network boundaries."""
import hashlib
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from kazeni import model_install as models


class ModelInstallTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = root / "models"
        self.artifacts = root / "downloads"
        self.artifacts.mkdir()
        runtime = root / models.RUNTIME
        runtime.mkdir()
        executable = runtime / "llama-server"
        executable.write_text("#!/bin/sh\n")
        executable.chmod(0o755)
        (runtime / "libtest.so").symlink_to("llama-server")
        with tarfile.open(self.artifacts / "llama.tar.gz", "w:gz") as archive:
            archive.add(runtime, arcname=models.RUNTIME)
        (self.artifacts / models.WEIGHTS).write_bytes(b"fixture weights")
        catalog = {}
        for file in self.artifacts.iterdir():
            data = file.read_bytes()
            catalog[file.name] = (file.name, hashlib.sha256(data).hexdigest(), len(data))
        self.enterContext(patch.object(models, "ARTIFACTS", catalog))
        self.enterContext(patch.object(models, "directory", return_value=self.store))
        self.enterContext(patch.object(models, "supported", return_value=True))
        self.fetch = self.enterContext(patch.object(
            models, "_download", side_effect=lambda path, name, size: shutil.copyfile(self.artifacts / name, path)
        ))

    def test_install_verify_update_and_remove_are_explicit(self):
        with self.assertRaises(FileNotFoundError):
            models.installed()
        self.fetch.assert_not_called()
        models.install()
        first = models.installed()
        self.assertEqual(self.fetch.call_count, 2)
        models.verify(first)
        self.fetch.reset_mock()
        models.install()
        second = models.installed()
        self.assertNotEqual(first, second)
        self.assertFalse(first.exists())
        self.fetch.assert_not_called()
        models.remove()
        self.assertFalse(second.exists())
        with self.assertRaises(FileNotFoundError):
            models.installed()

    def test_corrupt_runtime_and_failed_repair_preserve_active_bundle(self):
        models.install()
        first = models.installed()
        (first / models.SERVER).write_bytes(b"replaced executable")
        with self.assertRaisesRegex(ValueError, "Runtime verification failed"):
            models.verify(first)
        (first / models.WEIGHTS).write_bytes(b"corrupt")
        self.fetch.side_effect = lambda path, name, size: path.write_bytes(b"bad download")
        with self.assertRaisesRegex(ValueError, "Size check failed"):
            models.install()
        self.assertEqual(models.installed(), first)
        self.assertEqual(list(self.store.glob("bundle-*")), [first])

    def test_refuses_redirected_storage_and_serializes_with_active_agents(self):
        self.store.symlink_to(self.artifacts, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "real directory"):
            models.install()
        self.fetch.assert_not_called()
        self.store.unlink()
        models.install()
        with models.lock():
            with self.assertRaisesRegex(ValueError, "in use"):
                models.remove()
        first = models.installed()
        (self.store / "active").write_text("../downloads")
        with self.assertRaisesRegex(ValueError, "Invalid active"):
            models.remove()
        self.assertTrue(first.is_dir())
        self.assertTrue((self.artifacts / models.WEIGHTS).is_file())

    def test_archive_rejects_file_outside_runtime(self):
        archive = self.artifacts / "llama.tar.gz"
        with tarfile.open(archive, "w:gz") as stream:
            runtime = tarfile.TarInfo(models.RUNTIME)
            runtime.type = tarfile.DIRTYPE
            stream.addfile(runtime)
            stream.addfile(tarfile.TarInfo(str(models.SERVER)))
            stream.addfile(tarfile.TarInfo(f"{models.RUNTIME}/../outside"))
        with self.assertRaisesRegex(ValueError, "Unsafe path"), models._archive(self.artifacts):
            self.fail("the archive was accepted")
