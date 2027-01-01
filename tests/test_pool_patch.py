"""Verification of pool patches against real Git repositories."""
import hashlib
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

from kazeni import pool_patch
from kazeni.controller import git_env


class PoolPatchTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.repo = Path(directory) / "project"
        self.repo.mkdir()
        self.git("init", "--quiet", "--template=", "--object-format=sha1")
        self.file = self.repo / "file.txt"
        self.file.write_text("original\n")
        (self.repo / ".gitattributes").write_text("*.txt filter=check\n")
        (self.repo / "link").symlink_to("file.txt")
        self.git("add", ".")
        self.commit("Base")
        self.base = self.git("rev-parse", "HEAD").decode().strip()

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", "-C", cwd or self.repo, *args], env=git_env(),
                                       stderr=subprocess.PIPE, timeout=10)

    def commit(self, message):
        self.git("-c", "user.name=Kazeni Test", "-c", "user.email=test@example.test", "commit", "-qm", message)

    def verify(self, patch, **overrides):
        metadata = {"size": len(patch), "sha256": hashlib.sha256(patch).hexdigest()} | overrides
        return pool_patch.verify(self.repo, self.base, patch, **metadata)

    def edit_patch(self):
        self.file.write_text("proposed\n")
        return self.git("diff", "--", "file.txt")

    def test_base_snapshot_supports_dirty_checkout_without_running_hooks_or_filters(self):
        patch = self.edit_patch()
        self.file.write_text("staged\n")
        self.git("add", "file.txt")
        self.file.write_text("unstaged\n")
        notes = self.repo / "notes"
        notes.write_text("untracked\n")
        index = self.repo / ".git/index"
        before = index.read_bytes()
        hooks = self.repo / "hooks"
        hooks.mkdir()
        sentinel = self.repo / "unexpected"
        command = f"touch {shlex.quote(str(sentinel))}"
        hook = hooks / "post-checkout"
        hook.write_text(f"#!/bin/sh\n{command}\n")
        hook.chmod(0o700)
        self.git("config", "core.hooksPath", str(hooks))
        self.git("config", "filter.check.clean", command)
        self.git("config", "filter.check.smudge", command)
        self.assertEqual(self.verify(patch), dict(commit=self.base, size=len(patch),
                         sha256=hashlib.sha256(patch).hexdigest(), patch=patch.decode(), stale=False))
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(self.file.read_text(), "unstaged\n")
        self.assertEqual(notes.read_text(), "untracked\n")
        self.assertEqual((self.repo / "link").readlink(), Path("file.txt"))
        self.assertFalse(sentinel.exists())

    def test_head_advancing_marks_an_applicable_patch_stale(self):
        patch = self.edit_patch()
        self.file.write_text("advanced\n")
        self.git("add", "file.txt")
        self.commit("Different text")
        self.assertTrue(self.verify(patch)["stale"])
        self.assertEqual(self.file.read_text(), "advanced\n")
        self.assertTrue(self.verify(b"")["stale"])

    def test_bad_metadata_non_utf8_and_non_applicable_diff_are_rejected(self):
        patch = self.edit_patch()
        with self.assertRaisesRegex(ValueError, "size"):
            self.verify(patch, size=len(patch) + 1)
        with self.assertRaisesRegex(ValueError, "512 KiB"):
            self.verify(b"x" * (pool_patch.PATCH_LIMIT + 1))
        with self.assertRaisesRegex(ValueError, "digest"):
            self.verify(patch, sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            self.verify(b"\xff")
        with self.assertRaisesRegex(ValueError, "base commit"):
            self.verify(patch.replace(b"-original", b"-unrelated"))
        with self.assertRaisesRegex(ValueError, "full pool patch base"):
            pool_patch.verify(self.repo, "HEAD", patch, size=len(patch), sha256=hashlib.sha256(patch).hexdigest())

    def test_unsafe_paths_and_symlink_changes_are_rejected(self):
        patch = self.edit_patch().replace(b"a/file.txt", b"a/../file.txt").replace(b"b/file.txt", b"b/../file.txt")
        with self.assertRaises(ValueError):
            self.verify(patch)
        (self.repo / "introduced").symlink_to("file.txt")
        self.git("add", "introduced")
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            self.verify(self.git("diff", "--cached", "--", "introduced"))
        self.git("restore", "--staged", "introduced")
        self.git("mv", "link", "renamed")
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            self.verify(self.git("diff", "--cached"))

    def test_sha256_base_is_verified_from_a_linked_worktree(self):
        self.repo = self.repo.parent / "sha256"
        self.repo.mkdir()
        self.git("init", "--quiet", "--template=", "--object-format=sha256")
        (self.repo / "file.txt").write_text("original\n")
        self.git("add", "file.txt")
        self.commit("SHA-256 base")
        self.base = self.git("rev-parse", "HEAD").decode().strip()
        linked = self.repo.parent / "linked"
        self.git("worktree", "add", "--detach", str(linked), self.base)
        self.repo, self.file = linked, linked / "file.txt"
        self.assertEqual(len(self.base), 64)
        self.assertFalse(self.verify(self.edit_patch())["stale"])
