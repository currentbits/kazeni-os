"""Which files scripts/build-iso gives to the builder. A stand-in for Docker looks at them instead of building."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOCKER = r"""#!/bin/bash
for word; do
    [[ $word == type=bind,src=*,dst=/src,readonly ]] && src=${word#type=bind,src=} && src=${src%,dst=/src,readonly}
    if [[ $word == type=bind,src=*,dst=/local-firmware,readonly ]]; then
        staged=${word#type=bind,src=}
        staged=${staged%,dst=/local-firmware,readonly}
        echo "staged $staged"
        find "$staged" -type f -printf 'firmware %f\n'
    fi
    if [[ $word == type=bind,src=*,dst=/out ]]; then
        echo "output $word"
    fi
done
echo "tree $src"
cd "$src" && find . -path ./.git -prune -o -path ./out -prune -o -type f -printf 'file %P %m\n' && cat words
"""


class BuildIso(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "project"
        (self.root / "scripts").mkdir(parents=True)
        shutil.copy2(ROOT / "scripts/build-iso", self.root / "scripts")
        (self.root / ".gitignore").write_text("out/\nignored\n")
        (self.root / "words").write_text("committed\n")
        (self.root / "words").chmod(0o664)
        docker = self.root.parent / "bin/docker"
        docker.parent.mkdir()
        docker.write_text(DOCKER)
        docker.chmod(0o755)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost", *args], cwd=self.root, check=True,
                       capture_output=True)

    def commit(self):
        self.git("init")
        self.git("add", ".")
        self.git("commit", "-m", "First")

    def build(self, *args):
        """Return the exit code, what the builder saw, and what the person who builds reads."""
        path = f"{self.root.parent / 'bin'}:{os.environ['PATH']}"
        done = subprocess.run([self.root / "scripts/build-iso", *args], cwd="/", capture_output=True, text=True,
                              env=os.environ | dict(PATH=path))
        self.assertEqual([path.name for path in (self.root / "out").glob(".tree*")], [])
        return done.returncode, done.stdout, done.stderr

    def test_the_image_has_the_files_of_the_commit(self):
        self.commit()
        (self.root / "private-notes").touch()
        (self.root / "ignored").touch()
        code, seen, said = self.build()
        self.assertEqual(code, 0)
        self.assertIn(f"tree {self.root}/out/.tree.", seen)
        self.assertEqual(sorted(line for line in seen.splitlines() if line.startswith("file")),
                         ["file .gitignore 644", "file scripts/build-iso 755", "file words 644"])
        self.assertIn("Not in the image, because they are not committed:\nprivate-notes\n", said)
        self.assertNotIn("ignored", said)

    def test_a_changed_tree_needs_its_flag(self):
        self.commit()
        (self.root / "words").write_text("changed\n")
        (self.root / "new").touch()
        code, seen, said = self.build("--test")
        self.assertEqual((code, seen), (1, ""))
        self.assertIn("Commit your changes first. For a trial image with them, use scripts/build-iso --changed.", said)
        code, seen, said = self.build("--changed", "--test")
        self.assertEqual(code, 0)
        self.assertIn(f"tree {self.root}\n", seen)
        self.assertIn("changed\n", seen)
        self.assertIn("file new", seen)
        self.assertIn("This is a trial image.", said)

    def test_the_source_archive_of_a_release_builds_as_it_is(self):
        # Also when it was unpacked somewhere inside another repository.
        for outer in (False, True):
            if outer:
                subprocess.run(["git", "init", "-q", self.root.parent], check=True)
            with self.subTest(outer=outer):
                code, seen, said = self.build()
                self.assertEqual((code, said), (0, ""))
                self.assertIn(f"tree {self.root}\n", seen)

    def test_a_repository_that_git_cannot_read_is_no_source_archive(self):
        self.commit()
        (self.root / "private-notes").touch()
        os.rename(self.root / ".git", self.root.parent / "kept")
        broken = (lambda: (self.root / ".git").mkdir(),  # For example a repository of another user, or a damaged one.
                  lambda: (self.root / ".git").write_text("gitdir: /missing\n"),  # A worktree without its repository.
                  lambda: (self.root / ".git").symlink_to("/missing"))
        for outer in (False, True):
            if outer:  # Git finds this one instead.
                subprocess.run(["git", "init", "-q", self.root.parent], check=True)
            for number, damage in enumerate(broken):
                damage()
                with self.subTest(outer=outer, number=number):
                    code, seen, said = self.build()
                    self.assertEqual((code, seen), (1, ""))
                    self.assertIn("Git cannot read the repository of this directory", said)
                    self.assertEqual(self.build("--changed")[0], 0)
                git = self.root / ".git"
                git.rmdir() if git.is_dir() else git.unlink()
        # The index is damaged, so nobody knows whether files were changed.
        shutil.rmtree(self.root.parent / ".git")
        os.rename(self.root.parent / "kept", self.root / ".git")
        (self.root / ".git/index").write_text("junk")
        code, seen, _ = self.build()
        self.assertNotEqual(code, 0)
        self.assertEqual(seen, "")

    def test_private_firmware_stages_only_exact_files_and_uses_private_output(self):
        firmware = self.root.parent / "local files"
        firmware.mkdir()
        names = {"renesas_usb_fw.mem", "wd719x-wcs.bin", "wd719x-risc.bin"}
        for name in names | {"ignored.bin"}:
            (firmware / name).write_bytes(b"fixture")
        code, seen, said = self.build("--local-firmware", firmware)
        self.assertEqual(code, 0)
        self.assertIn("DO NOT REDISTRIBUTE", said)
        self.assertIn(f"src={self.root}/out/local-firmware,dst=/out", seen)
        self.assertEqual({line.removeprefix("firmware ") for line in seen.splitlines()
                          if line.startswith("firmware ")}, names)
        staged = Path(next(line.removeprefix("staged ") for line in seen.splitlines()
                           if line.startswith("staged ")))
        self.assertFalse(staged.is_relative_to(self.root))
        self.assertFalse(staged.exists())

    def test_private_firmware_rejects_empty_symlink_and_incomplete_inputs(self):
        firmware = self.root.parent / "local"
        firmware.mkdir()
        renesas = firmware / "renesas_usb_fw.mem"
        with self.subTest("no selected files"):
            self.assertEqual(self.build("--local-firmware", firmware)[:2], (2, ""))
        renesas.touch()
        with self.subTest("empty file"):
            self.assertEqual(self.build("--local-firmware", firmware)[:2], (2, ""))
        renesas.unlink()
        renesas.symlink_to(self.root / "words")
        with self.subTest("symlink"):
            self.assertEqual(self.build("--local-firmware", firmware)[:2], (2, ""))
        renesas.unlink()
        (firmware / "wd719x-wcs.bin").write_bytes(b"fixture")
        with self.subTest("incomplete WD pair"):
            code, seen, said = self.build("--local-firmware", firmware)
            self.assertEqual((code, seen), (2, ""))
            self.assertIn("requires both", said)

    def test_other_words_are_refused(self):
        code, seen, said = self.build("--chnaged")
        self.assertEqual((code, seen), (2, ""))
        self.assertIn("Usage: scripts/build-iso [--changed]", said)


if __name__ == "__main__":
    unittest.main()
