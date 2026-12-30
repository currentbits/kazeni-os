"""Scratchpad storage and the shell's save lifecycle."""
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "desktop/quickshell"
HELPER = SHELL / "scratchpad.py"


class StorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.state = self.home / "state"
        self.note = self.state / "kazeni/scratchpad/note.txt"

    def run_helper(self, operation, data=b"", state=None):
        return subprocess.run(
            [sys.executable, "-I", str(HELPER), operation], input=data, capture_output=True,
            env=dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(state or self.state)),
            timeout=10,
        )

    def assert_quiet_failure(self, result):
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b"", b""))

    def test_round_trip_restart_and_clear(self):
        self.assertEqual(json.loads(self.run_helper("read").stdout), "")
        text = '  café 📝\n<a>literal</a>\n$(false)\t\n'
        result = self.run_helper("write", text.encode())
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        self.assertEqual(self.note.read_bytes(), text.encode())
        self.assertEqual(json.loads(self.run_helper("read").stdout), text)
        self.assertEqual(stat.S_IMODE(self.note.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.note.stat().st_mode), 0o600)
        self.assertEqual(self.run_helper("write").returncode, 0)
        self.assertEqual(json.loads(self.run_helper("read").stdout), "")

    def test_relative_state_path_uses_home(self):
        self.assertEqual(self.run_helper("write", b"private", Path("relative")).returncode, 0)
        self.assertEqual((self.home / ".local/state/kazeni/scratchpad/note.txt").read_bytes(), b"private")

    def test_unsafe_storage_is_rejected_quietly(self):
        self.run_helper("write", b"old note").check_returncode()
        self.note.chmod(0o644)
        self.assert_quiet_failure(self.run_helper("read"))
        self.assert_quiet_failure(self.run_helper("write", b"new note"))
        self.assertEqual(self.note.read_bytes(), b"old note")

        self.note.unlink()
        elsewhere = self.home / "elsewhere"
        elsewhere.write_bytes(b"keep this")
        self.note.symlink_to(elsewhere)
        self.assert_quiet_failure(self.run_helper("read"))
        self.assert_quiet_failure(self.run_helper("write", b"new note"))
        self.assertEqual(elsewhere.read_bytes(), b"keep this")

    def test_agent_guest_never_opens_storage(self):
        module = runpy.run_path(str(HELPER))
        for marker in ("/dev/kazeni-task", "/dev/virtio-ports/org.kazeni.agent"):
            with patch.object(Path, "exists", lambda path: str(path) == marker), \
                    patch.object(Path, "mkdir") as mkdir:
                self.assertEqual(module["main"](), 1)
                mkdir.assert_not_called()

    def test_failed_replace_retains_previous_save(self):
        self.run_helper("write", b"old note").check_returncode()
        folder = os.open(self.note.parent, os.O_DIRECTORY)
        self.addCleanup(os.close, folder)
        write_note = runpy.run_path(str(HELPER))["write_note"]
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            write_note(self.note.parent, folder, b"new note")
        self.assertEqual(self.note.read_bytes(), b"old note")
        self.assertEqual(list(self.note.parent.iterdir()), [self.note])


@unittest.skipUnless(shutil.which("node"), "Node.js is needed to exercise shell save state")
class SaveLifecycleTests(unittest.TestCase):
    def test_hide_reopen_failure_and_retry_keep_the_latest_edits(self):
        source = (SHELL / "ScratchpadStore.qml").read_text()
        functions = source[source.index("    function load()"):source.index("    Connections {")]
        started = source.split("        onStarted: {", 1)[1].split("        onExited:", 1)[0].rsplit("}", 1)[0]
        script = """
            const assert = require("node:assert/strict");
            const Host = { agentGuest: true };
            const Qt = { callLater: callback => callback() };
            const debounce = {
                running: false,
                restart() { this.running = true; },
                stop() { this.running = false; }
            };
            const worker = { running: false, stdinEnabled: false };
            const root = {
                note: "", operation: "", error: "", ready: false, revision: 0,
                savedRevision: 0, writingRevision: 0,
                get dirty() { return this.revision !== this.savedRevision; }
            };

            const writes = [];
            function write(text) { writes.push(text); }
            const lifecycle = new Proxy(root, {
                has: (target, key) => key in target || key === "stdinEnabled",
                get: (target, key) => key === "stdinEnabled" ? worker.stdinEnabled : target[key],
                set(target, key, value) {
                    if (key === "stdinEnabled") worker.stdinEnabled = value;
                    else target[key] = value;
                    return true;
                }
            });
            // QML resolves unqualified properties in the surrounding object.
            with (lifecycle) {
        """ + functions + "function started() {" + started + "}\n" + """
                load();
                assert.equal(root.operation, "");
                Host.agentGuest = false;
                load();
                finished(false, "");
                assert.equal(root.ready, false);
                edit("cannot replace an unread note");
                assert.equal(root.note, "");
                assert.match(root.error, /Could not open/);
                load();
                finished(true, JSON.stringify("on disk"));
                edit("first edit");
                flush();
                started();
                edit("latest edit");
                flush();
                load();
                assert.equal(root.note, "latest edit");
                finished(false, "");
                assert.equal(root.dirty, true);
                assert.match(root.error, /Could not save/);
                load();
                assert.match(root.error, /Could not save/);
                flush();
                started();
                edit("edited during retry");
                flush();
                finished(true, "");
                assert.equal(root.dirty, true);
                started();
                finished(true, "");
                assert.equal(root.dirty, false);
                assert.deepEqual(writes, ["first edit", "latest edit", "edited during retry"]);
            }
        """
        result = subprocess.run(["node"], input=script, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
