"""The host builds a patched Windows source archive from Git objects, without the checkout."""
import hashlib
import io
import json
import os
import subprocess
import tarfile
import time
from unittest.mock import Mock, patch

from kazeni import ci, patched_source, worker
from kazeni.controller import read, record
from tests.test_studio_patch import PatchRepo


class PatchedSource(PatchRepo):
    def setUp(self):
        super().setUp()
        self.number = 0

    def add(self, files, message="more"):
        for name, data in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.git("add", "-f", ".")
        self.git("commit", "-qm", message)
        self.commit = self.git("rev-parse", "HEAD").decode().strip()

    def build(self, export, *, commit=None, sha256=None, repo=None):
        self.number += 1
        task = self.root / f"task{self.number}"
        work = task / "vm"
        work.mkdir(parents=True)
        (task / "restore.patch").write_bytes(export)
        patched_source.snapshot(repo or self.repo, commit or self.commit, work, time.monotonic() + 60,
                                sha256 or hashlib.sha256(export).hexdigest())
        self.assertEqual([path.name for path in work.iterdir()], ["source.tar"])
        return self.members((work / "source.tar").read_bytes())

    def members(self, data):
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            return {item.name: (item.type, item.mode, item.mtime, item.linkname,
                                tar.extractfile(item).read() if item.isfile() else None) for item in tar}

    def committed(self, export):
        """Archive an ordinary commit of the same patch, as an unpatched job would."""
        dates = {f"GIT_{role}_DATE": self.git("show", "-s", "--format=%cI", self.commit).decode().strip()
                 for role in ("AUTHOR", "COMMITTER")}
        self.git("apply", "--index", "--whitespace=nowarn", self.artifact)
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "commit", "-qm", "patched"], env=ci.git_env() | dates, check=True)
        data = self.git("archive", "--format=tar", "--prefix=./", "HEAD")
        self.git("reset", "-q", "--hard", self.commit)
        return self.members(data)

    def test_a_patch_cannot_change_attributes(self):
        self.add({"tests/test_a.py": b"assert 0\n", "sub/.gitattributes": b"*.txt text\n"})
        for name in (".gitattributes", "docs/.gitattributes"):
            export = self.added(name, b"tests export-ignore\n")
            with self.subTest(name), self.assertRaisesRegex(ValueError, "changes .gitattributes"):
                self.build(export)
        with self.assertRaisesRegex(ValueError, "changes .gitattributes"):
            self.build(self.diff(b"sub/.gitattributes", b"*.txt text", b"* export-ignore"))
        self.assertIn("./x.gitattributes", self.build(self.added("x.gitattributes", b"tests export-ignore\n")))

    def test_expanding_a_file_cannot_exhaust_host_memory(self):
        text = b"$Format:%w(0,16384,16384)" + b"%n" * 150000 + b"$\n"
        self.add({".gitattributes": b"v.txt export-subst\n", "v.txt": text})
        work = self.root / "ordinary/vm"
        work.mkdir(parents=True)
        with patch.object(worker, "MAX_GIT_MEMORY", 256 * 1024**2):
            with self.assertRaisesRegex(RuntimeError, "memory limits"):
                worker.snapshot(self.repo, self.commit, work, time.monotonic() + 60)

    def test_git_that_applies_a_patch_is_limited_too(self):
        with patch.object(worker, "MAX_GIT_MEMORY", 1), self.assertRaisesRegex(ValueError, "could not prepare"):
            patched_source._git(self.repo, "log", "-1", "-p")

    def added(self, path, data):
        name = path.encode()
        lines = data.splitlines(keepends=True)
        return (b"diff --git a/%s b/%s\nnew file mode 100644\nindex 0000000..1111111\n--- /dev/null\n+++ b/%s\n"
                b"@@ -0,0 +1,%d @@\n" % (name, name, name, len(lines)) + b"".join(b"+" + line for line in lines))

    def diff(self, path, before, after):
        sides = [line for sign, text in ((b"-", before), (b"+", after)) for line in (sign + text,)]
        return (b"diff --git a/%s b/%s\nindex 1111111..2222222 100644\n--- a/%s\n+++ b/%s\n@@ -1 +1 @@\n" % ((path,) * 4)
                + b"\n".join(sides) + b"\n")

    def new(self, path):
        return (b"diff --git a/%s b/%s\nnew file mode 100644\nindex 0000000..2222222\n--- /dev/null\n+++ b/%s\n"
                b"@@ -0,0 +1 @@\n+new\n" % ((path,) * 3))

    def test_matches_an_ordinary_job_for_a_commit_of_the_patch(self):
        (self.repo / "tool.sh").write_bytes(b"#!/bin/sh\n")
        (self.repo / "tool.sh").chmod(0o755)
        os.symlink("old.txt", self.repo / "link")
        self.add({"crlf.txt": b"one\r\ntwo\r\n", "eol.bat": b"echo one\n", "deep/only.txt": b"x\n",
                  ".gitattributes": b"*.bat text eol=crlf\nhidden export-ignore\n", "hidden": b"h\n"})
        export = self.export(files={"old.txt": b"First line\nRevised\n", "crlf.txt": b"one\r\nthree\r\nmixed\n",
                                    "eol.bat": b"echo two\n", "tool.sh": b"#!/bin/sh\nexit 1\n",
                                    "new dir/café.txt": b"no newline", "empty": b""},
                             delete=("delete.txt", "deep/only.txt"))
        before = self.git("status", "--porcelain=v2", "--branch"), self.git("count-objects", "-v"), self.git("show-ref")
        archive = self.build(export)
        self.assertEqual((self.git("status", "--porcelain=v2", "--branch"), self.git("count-objects", "-v"),
                          self.git("show-ref")), before)
        self.assertEqual(archive["./crlf.txt"][-1], b"one\r\nthree\r\nmixed\n")
        self.assertEqual(archive["./eol.bat"][-1], b"echo two\r\n")
        self.assertNotIn("./delete.txt", archive)
        self.assertFalse([name for name in archive if name.startswith("./deep")])
        self.assertEqual(archive, self.committed(export))

    def test_line_ending_settings_match_an_ordinary_job(self):
        self.git("config", "core.autocrlf", "true")
        (self.repo / ".git/info/attributes").write_text("raw.txt -text\n")
        self.add({"raw.txt": b"raw\n"})
        self.artifact.write_bytes(self.diff(b"raw.txt", b"raw", b"new"))
        export = self.artifact.read_bytes()
        archive = self.build(export)
        self.assertEqual(archive["./raw.txt"][-1], b"new\n")
        self.assertEqual(archive["./old.txt"][-1], b"First line\r\nSecond line\r\n")

    def test_never_runs_hooks_filters_or_uses_the_checkout(self):
        marker = self.root / "ran"
        self.add({".gitattributes": b"*.txt filter=evil diff=evil\n"})
        export = self.export()
        for kind in ("smudge", "clean", "process"):
            self.git("config", f"filter.evil.{kind}", f"touch {marker}; cat")
        self.git("config", "diff.evil.textconv", f"touch {marker}; cat")
        self.git("config", "core.fsmonitor", f"touch {marker}")
        hook = self.repo / ".git/hooks/post-index-change"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        (self.repo / "old.txt").write_text("unsaved\n")
        archive = self.build(export)
        self.assertEqual(archive["./old.txt"][-1], b"First line\nRevised second line\n")
        self.assertFalse(marker.exists())
        self.assertEqual((self.repo / "old.txt").read_text(), "unsaved\n")

    def test_linked_worktrees_and_sha256_repositories(self):
        export = self.export()
        tree = self.root / "linked"
        self.git("worktree", "add", "-q", "--detach", tree)
        self.assertEqual(self.build(export, repo=tree)["./old.txt"][-1], b"First line\nRevised second line\n")
        self.repo = self.root / "sha256"
        self.repo.mkdir()
        self.git("init", "-q", "--object-format=sha256")
        self.add({"note": b"old\n"})
        self.assertEqual(self.build(self.diff(b"note", b"old", b"new"))["./note"][-1], b"new\n")

    def test_refuses_a_changed_patch_or_one_that_does_not_apply(self):
        export = self.export()
        with self.assertRaisesRegex(ValueError, "changed before verification"):
            self.build(export, sha256="0" * 64)
        for data in (self.diff(b"old.txt", b"Other line", b"x"), self.diff(b"missing", b"a", b"b"),
                     self.new(b"old.txt"), self.new(b"old.txt/child")):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "does not apply to the original"):
                self.build(data)

    def test_refuses_unsupported_changes_as_linux_does(self):
        rename = (b"diff --git a/old.txt b/new.txt\nsimilarity index 100%\nrename from old.txt\nrename to new.txt\n")
        mode = b"diff --git a/old.txt b/old.txt\nold mode 100644\nnew mode 100755\n"
        binary = b"diff --git a/old.txt b/old.txt\nindex 1111111..2222222 100644\nGIT binary patch\nliteral 0\n"
        for data in (rename, mode, binary, self.new(b"link").replace(b"100644", b"120000"), self.new(b"../out"),
                     self.new(b".git/config"), self.new(b".kazeni/workflows/x.yml")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.build(data)

    def test_no_path_can_reach_through_a_link_or_a_windows_alias(self):
        os.symlink("/outside", self.repo / "Link")
        self.add({"Docs/readme": b"x\n", "old~1.txt": b"old\n"})
        for path, message in ((b"Link/file", "does not apply"), (b"link/file", "only by case"),
                              (b"docs/other", "only by case"), (b"OLD.txt", "only by case"),
                              (b"LINK~1/file", "short name"), (b"KAZENI~1/x", "short name"),
                              (b"nul.txt", "cannot store"), (b"dir /x", "cannot store"), (b"a./x", "cannot store"),
                              (b"what?", "cannot store"), (b".kazeni./x", "cannot store")):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                self.build(self.new(path))
        self.assertEqual(self.build(self.diff(b"old~1.txt", b"old", b"new"))["./old~1.txt"][-1], b"new\n")
        # A name that Windows cannot hold may still be deleted.
        self.add({"aux": b"new\n"})
        gone = (b"diff --git a/aux b/aux\ndeleted file mode 100644\nindex 2222222..0000000\n--- a/aux\n+++ /dev/null\n"
                b"@@ -1 +0,0 @@\n-new\n")
        self.assertNotIn("./aux", self.build(gone))

    def test_size_limit_applies_to_the_patched_archive(self):
        with patch.object(worker, "MAX_SOURCE", 4096), self.assertRaisesRegex(RuntimeError, "64 MiB snapshot"):
            self.build(self.export())

    def job(self, export, sha256):
        image = self.root / "image.qcow2"
        image.touch()
        self.number += 1
        task = self.mission._owner.tasks / f"{self.number:024x}"
        task.mkdir()
        (task / "restore.patch").write_bytes(export)
        now = time.time()
        record(task, {}, mode="ci", platform="windows-x64", commit=self.commit, created_at=now, expires_at=now + 90,
               image_identity=ci.image_identity(image), ci_patch_sha256=sha256)
        sources = []

        def launch(work, *_, disks):
            sources.append(self.members((work / "source.tar").read_bytes()))
            return Mock(pid=999, vm_pid=999, level="filter")

        with (patch.object(worker.scheduler, "reserve", return_value=(Mock(), None)),
              patch.object(worker.signal, "signal"), patch.object(worker, "stop_guest"),
              patch("kazeni.windows.launch", side_effect=launch), patch("kazeni.windows.supervise")):
            worker.run(task, self.repo, image, False, 0)
        self.assertFalse((task / "restore.patch").exists())
        return read(task), sources

    def test_worker_starts_the_guest_only_with_the_patched_source(self):
        export = self.export()
        result, (source,) = self.job(export, hashlib.sha256(export).hexdigest())
        self.assertEqual(result["outcome"], "success", json.dumps(result))
        self.assertEqual(source["./old.txt"][-1], b"First line\nRevised second line\n")
        result, sources = self.job(export + b"\n", hashlib.sha256(export).hexdigest())
        self.assertEqual((result["outcome"], sources), ("failed", []))
        self.assertIn("changed before verification", result["error"])
