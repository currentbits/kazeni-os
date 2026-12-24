import base64
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from threading import Thread
import unittest
from unittest.mock import patch

from kazeni import worker


path = Path(__file__).resolve().parents[1] / "desktop" / "coding-agent"
loader = importlib.machinery.SourceFileLoader("coding_agent", str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
bridge = importlib.util.module_from_spec(spec)
loader.exec_module(bridge)


class CodingAgentTests(unittest.TestCase):
    def test_only_coding_sessions_turn_off_python_caches(self):
        for parent, expected in ((None, "1"), ("disk", None)):
            with self.subTest(parent=parent), tempfile.TemporaryDirectory() as temp:
                (Path(temp) / "wire").touch()
                disk = Path(temp) if parent else None
                seen = []
                environment = {"XDG_RUNTIME_DIR": temp, "PATH": "/usr/bin:/bin"}
                with (patch.dict(bridge.os.environ, environment, clear=True),
                      patch.object(bridge, "PORT", Path(temp) / "wire"), patch.object(bridge.os, "umask"),
                      patch.object(bridge, "workspace", return_value=disk),
                      patch.object(bridge, "serve", lambda *args: seen.append(
                          bridge.os.environ.get("PYTHONDONTWRITEBYTECODE")))):
                    bridge.main()
                self.assertEqual(seen, [expected])

    def test_empty_commit_bootstraps_a_coding_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "repo"
            subprocess.run(["git", "init", "--quiet", repo], check=True)
            git = ["git", "-C", repo]
            subprocess.run([*git, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "commit", "--allow-empty", "--quiet", "-m", "seed"], check=True)
            commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            worker.snapshot(repo, commit, root, time.monotonic() + 10)
            checkout = root / "guest"
            checkout.mkdir()
            guest = bridge.Agent(checkout, root)
            guest.initialize(root / "source.tar")
            self.assertEqual(guest.commit, commit)
            self.assertEqual(list(checkout.iterdir()), [checkout / ".git"])

    def test_only_a_job_disk_moves_the_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            disk, ready = Path(temp) / "disk", Path(temp) / "ready"
            with patch.multiple(bridge, SCRATCH=disk, SCRATCH_READY=ready):
                self.assertIsNone(bridge.workspace())
                disk.touch()
                with self.assertRaisesRegex(OSError, "job disk was not mounted"):
                    bridge.workspace(timeout=0)
                ready.touch()
                self.assertEqual(bridge.workspace(), "/scratch/work")

    def test_guest_protocol_and_patch_from_original_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "repo"
            repo.mkdir()
            checkout = root / "guest"
            checkout.mkdir()

            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args])

            git("init", "--quiet")
            (repo / "source").write_text("baseline\n")
            git("add", "source")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--quiet", "-m", "baseline")
            commit = git("rev-parse", "HEAD").decode().strip()
            archive = root / "archive"
            archive.write_bytes(git("archive", "HEAD"))
            agent = bridge.Agent(checkout, root)
            guest, host = socket.socketpair()

            def run_guest():
                with guest, guest.makefile("rwb", buffering=0) as wire:
                    bridge.serve(wire, agent, archive)

            thread = Thread(target=run_guest, daemon=True)
            thread.start()
            host.settimeout(10)
            with host, host.makefile("rb") as wire:
                def request(op, **fields):
                    host.sendall(json.dumps({"op": op, **fields}).encode() + b"\n")
                    return json.loads(wire.readline())

                self.assertEqual(json.loads(wire.readline()), {"ready": True, "commit": commit})
                host.sendall(b"{bad json\n")
                self.assertFalse(json.loads(wire.readline())["ok"])
                marker = root / "kazeni-pause"
                marker.touch()
                self.assertEqual(request("ping"), {"ok": True, "paused": True})
                self.assertFalse(request("exec", command="exit 0")["ok"])
                self.assertFalse(request("finish")["ok"])
                self.assertFalse(request("checkpoint")["ok"])
                self.assertEqual(json.loads((root / "kazeni-agent.json").read_text())["state"],
                                 "paused")
                marker.unlink()
                self.assertEqual(request("notice", message="Installing package\x1b"), {"ok": True})
                self.assertEqual(
                    json.loads((root / "kazeni-agent.json").read_text())["message"],
                    "Installing package ",
                )
                response = request(
                    "exec", command="echo 'changed' > source && git add source && "
                    "git -c user.name=Test -c user.email=test@example.invalid "
                    "commit -qm edit && printf '\\0new' > binary && echo done >&2",
                )
                self.assertEqual(response, {"ok": True, "exit_code": 0, "output": "done\n"})
                index = checkout / ".git/index"
                before = index.read_bytes()
                saved = request("checkpoint")
                self.assertTrue(saved["ok"])
                self.assertEqual(index.read_bytes(), before)
                self.assertFalse(request("ping")["paused"])
                final = request("finish")
                self.assertEqual(final["patch"], saved["checkpoint"])
                self.assertTrue(final["ok"], final)
            thread.join(10)
            self.assertFalse(thread.is_alive())
            patch_file = root / "patch"
            patch_file.write_bytes(base64.b64decode(final["patch"]))
            git("apply", str(patch_file))
            self.assertEqual((repo / "source").read_text(), "changed\n")
            self.assertEqual((repo / "binary").read_bytes(), b"\0new")
            self.assertEqual(json.loads((root / "kazeni-agent.json").read_text()), {
                "state": "finished", "commands": 1, "message": "Patch exported", "commit": commit,
            })

    def test_output_is_bounded_and_timeout_kills_command_group(self):
        result = bridge.run_bounded(["bash", "-c", "printf 12345 >&2"], ".", 3)
        self.assertEqual(result, (b"123", 0, True, False))
        with tempfile.TemporaryDirectory() as temp, patch.object(bridge, "TIMEOUT", 0.1):
            result = bridge.run_bounded(
                ["bash", "-c", "(sleep 0.3; touch escaped) & wait"], temp, 128,
            )
            self.assertEqual(result, (b"", 124, False, True))
            subprocess.run(["sleep", "0.35"], check=True)
            self.assertFalse((Path(temp) / "escaped").exists())


if __name__ == "__main__":
    unittest.main()
