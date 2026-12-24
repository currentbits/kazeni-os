import hashlib
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from kazeni import objective_branch


PATCH = b"""diff --git a/note b/note
index 321ba87..eaaa2f8 100644
--- a/note
+++ b/note
@@ -1 +1 @@
-broken
+fixed
"""


class ObjectiveBranchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.mission = SimpleNamespace(repo=self.repo)
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        (self.repo / "note").write_text("broken\n")
        self.git("add", "note")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip().decode()
        self.session = "a" * 24
        self.branch = f"kazeni/objective-{self.session}"
        self.ref = f"refs/heads/{self.branch}"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args])

    def inputs(self, patch=PATCH, title="Fix the note"):
        return self.mission, self.session, self.base, patch, hashlib.sha256(patch).hexdigest(), title

    def test_create_and_verify_with_dirty_checkout(self):
        note = self.repo / "note"
        note.write_text("staged\n")
        self.git("add", "note")
        note.write_text("unstaged\n")
        head = (self.repo / ".git/HEAD").read_bytes()
        status = self.git("status", "--porcelain")
        index = (self.repo / ".git/index").read_bytes()
        result = objective_branch.create(*self.inputs())
        self.assertEqual(self.branch, result["branch"])
        self.assertEqual(self.base, result["base"])
        self.assertEqual(self.git("rev-parse", self.ref).strip().decode(), result["head"])
        self.assertEqual(b"fixed\n", self.git("show", f"{self.ref}:note"))
        self.assertEqual(f"{self.base}\n".encode(), self.git("show", "-s", "--format=%P", self.ref))
        self.assertEqual(result, objective_branch.create(*self.inputs()))
        self.assertEqual(result, objective_branch.verify(*self.inputs(), result["head"]))
        self.assertEqual(index, (self.repo / ".git/index").read_bytes())
        self.assertEqual(head, (self.repo / ".git/HEAD").read_bytes())
        self.assertEqual("unstaged\n", note.read_text())
        self.assertEqual(status, self.git("status", "--porcelain"))

    def test_existing_branch_is_never_overwritten(self):
        self.git("branch", self.branch, self.base)
        with self.assertRaises(ValueError):
            objective_branch.create(*self.inputs())
        self.assertEqual(self.base, self.git("rev-parse", self.ref).strip().decode())

    def test_verify_requires_original_tip_and_message(self):
        result = objective_branch.create(*self.inputs())
        with self.assertRaises(ValueError):
            objective_branch.verify(*self.inputs(title="Changed title"), result["head"])
        self.git("update-ref", self.ref, self.base)
        with self.assertRaises(ValueError):
            objective_branch.verify(*self.inputs(), result["head"])

    def test_rejects_private_paths_and_bad_digest(self):
        patch = PATCH.replace(b"note", b".env")
        with self.assertRaises(PermissionError):
            objective_branch.create(*self.inputs(patch))
        args = list(self.inputs())
        args[4] = "0" * 64
        with self.assertRaises(ValueError):
            objective_branch.create(*args)
        self.assertEqual(b"", self.git("branch", "--list", self.branch))

    def test_create_ignores_checkout_attributes_and_hooks(self):
        (self.repo / ".gitattributes").write_text("note filter=objective-test\n")
        self.git("config", "filter.objective-test.clean", "false")
        self.git("config", "filter.objective-test.required", "true")
        hooks = self.repo / "hooks"
        hooks.mkdir()
        hook = hooks / "reference-transaction"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.git("config", "core.hooksPath", str(hooks))
        result = objective_branch.create(*self.inputs())
        self.assertEqual(b"fixed\n", self.git("show", f"{result['head']}:note"))

    def test_rejects_patch_that_changes_a_symlink(self):
        (self.repo / "note").unlink()
        (self.repo / "note").symlink_to("broken")
        self.git("add", "note")
        self.git("commit", "-qm", "symlink")
        self.base = self.git("rev-parse", "HEAD").strip().decode()
        (self.repo / "note").unlink()
        (self.repo / "note").symlink_to("fixed")
        patch = self.git("diff", "--", "note")
        with self.assertRaises(ValueError):
            objective_branch.create(*self.inputs(patch))
        self.assertEqual(b"", self.git("branch", "--list", self.branch))
