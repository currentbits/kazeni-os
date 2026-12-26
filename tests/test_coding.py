"""Host-side permission, protocol and VM boundary checks."""
import base64
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import guest_iso
from kazeni import coding, controller, desktop_capture, inputs, mcp, vm


class CodingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.owner = controller.Controller(self.root, state_dir=self.root / "state")
        self.task = self.owner.tasks / ("e" * 24)
        self.task.mkdir()
        owner = (self.task / "owner").open("xb")
        self.addCleanup(owner.close)
        self.assertTrue(controller.acquire(owner))
        (self.task / "vm").mkdir()
        self.data = {"state": "running", "id": self.task.name, "mode": "coding"}
        controller.record(self.task, self.data)
        self.actor = controller.Controller(self.root, state_dir=self.root / "state",
                                           coding=True, task_id=self.task.name)
        self.session = coding.Session(self.task, self.data, Mock(), Mock(), Mock())

    def test_scoped_server(self):
        server = mcp.Server(self.actor)
        self.assertIn("guest_exec", server.tools)
        self.assertNotIn("desktop_key", server.tools)
        self.assertNotIn("approve", server.tools)
        self.assertNotIn("guest_exec", mcp.Server(self.owner).tools)
        with self.assertRaises(PermissionError):
            self.actor.status("a" * 24)
        with self.assertRaises(PermissionError):
            self.actor.submit()
        with self.assertRaises(PermissionError):
            coding.action(self.actor, self.task.name, "key", key="ret")
        self.actor.allow_input = True
        self.assertIn("desktop_click", mcp.Server(self.actor).tools)
        unattached = controller.Controller(self.root, coding=True, state_dir=self.root / "state")
        self.assertEqual(unattached.list_tasks(), [])
        with self.assertRaises(PermissionError):
            unattached.screenshot(self.task.name)

    def test_checkpoint_retains_last_valid_export_and_clears_on_revert(self):
        path = self.task / "checkpoint.patch"
        def capture(payload):
            with patch.object(self.session, "send", return_value={"ok": True, "checkpoint": payload}):
                self.session.checkpoint()
        capture("YQ==")
        self.assertEqual(path.read_bytes(), b"a")
        for invalid in ("??", [], base64.b64encode(b"x" * (512 * 1024 + 1)).decode()):
            capture(invalid)
            self.assertTrue(self.data["checkpoint_error"])
            self.assertEqual(path.read_bytes(), b"a")
        capture("")
        self.assertFalse(path.exists())
        self.assertFalse(self.session.finished)
        self.assertEqual(self.data["checkpoint_bytes"], 0)
        self.assertFalse(self.session.handle({"op": "checkpoint"})["ok"])

    def test_checkpoint_survives_interruption_but_not_explicit_cancel_or_success(self):
        for outcome in ("failed", "expired", "success", "cancelled"):
            path = self.task / "checkpoint.patch"
            path.write_bytes(b"changes")
            (self.task / "restore.patch").write_bytes(b"temporary")
            controller.finish(self.task, self.data, outcome)
            self.assertEqual(path.exists(), outcome in ("failed", "expired"))
            self.assertFalse((self.task / "restore.patch").exists())

    def test_mcp_no_approval_or_extra_fields(self):
        server = mcp.Server(self.actor)
        with patch.object(coding, "action") as action:
            for name in ("approve", "install_package", "desktop_click"):
                response = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                  "params": {"name": name, "arguments": {}}})
                self.assertIn("error", response)
            reply = server._tools_call({"name": "request_package",
                                        "arguments": {"task_id": self.task.name, "package": "tree", "approve": True}})
            self.assertTrue(reply["isError"])
            action.assert_not_called()

    def test_permissions_and_validation(self):
        for op, args in [("exec", {"command": ""}), ("request", {"package": "../tree"}),
                         ("approve", {"package": "tree;id"}), ("click", {"x": False, "y": 2}),
                         ("type", {"text": "a" * 257}), ("key", {"key": "super+quit"}),
                         ("exec", {"command": "ls", "cwd": "/tmp"}), ("qmp", {})]:
            with self.assertRaises(ValueError):
                coding.validate(op, args)
        self.assertEqual(inputs.chord("Super+ret"), ["meta_l", "ret"])
        self.assertEqual(inputs.typing("A!"), [["shift", "a"], ["shift", "1"]])
        frame = bytes(16) + (640).to_bytes(4, "big") + (480).to_bytes(4, "big")
        with self.assertRaises(ValueError):
            inputs.click(640, 0, frame)
        self.assertEqual(inputs.click(639, 479, frame)[1]["data"]["value"], 32767)

    def test_package_lifecycle(self):
        with patch.object(self.session, "send", return_value={"ok": True, "paused": False}):
            def ask(op, package="tree"):
                return self.session.handle(dict(op=op, package=package))
            self.assertFalse(ask("approve")["ok"])
            self.assertTrue(ask("request")["ok"])
            self.assertFalse(ask("approve", "ripgrep")["ok"])
            self.assertFalse(self.session.handle({"op": "finish"})["ok"])
            self.assertEqual(ask("deny")["decision"], "denied")
            self.session.packages.sendall.assert_not_called()
            self.assertTrue(ask("request")["ok"])
            with patch.object(coding, "receive", return_value={"ok": True}):
                self.assertEqual(ask("approve")["decision"], "installed")
            self.session.packages.sendall.assert_called_once_with(b"tree\n")
            self.assertFalse(ask("approve")["ok"])

    def test_pause_blocks_mutations(self):
        with patch.object(self.session, "send", return_value={"ok": True, "paused": True}) as send:
            for request in [dict(op="key", key="ret"), dict(op="exec", command="true"),
                            dict(op="request", package="tree"), dict(op="finish")]:
                self.assertFalse(self.session.handle(request)["ok"])
            self.assertTrue(all(call.args == ("ping",) for call in send.call_args_list))
            self.assertTrue(controller.read(self.task)["paused"])

    def test_export_is_opaque(self):
        patch_bytes = b"untrusted test patch"
        with patch.object(self.session, "ping", return_value=False), patch.object(
                self.session, "send", return_value={"ok": True, "patch": base64.b64encode(patch_bytes)}):
            self.session.handle({"op": "finish"})
        self.assertEqual((self.task / "report.patch").read_bytes(), patch_bytes)
        self.assertTrue(self.session.finished)

    def test_vm_channels_and_no_host_mount(self):
        firmware = self.root / "test.fd"
        firmware.write_bytes(b"vars")
        with patch.object(vm, "find_firmware", return_value=(firmware, firmware)), \
                patch.object(vm.confine, "launch") as start:
            vm.launch(self.task, guest_iso.write(self.root / "iso"), False, coding=True)
        args = start.call_args.args[0]
        self.assertIn("virtserialport,chardev=agent,name=org.kazeni.agent", args)
        self.assertIn("virtserialport,chardev=packages,name=org.kazeni.packages", args)
        self.assertEqual(args[args.index("-nic")+1], "none")
        self.assertNotIn("-virtfs", args)

    def test_operator_can_resume_without_giving_agent_an_override(self):
        with patch.object(self.session, "ping", return_value=True), patch.object(inputs, "deliver") as deliver:
            self.assertTrue(self.session.handle(dict(op="key", owner_input=True, key="super+k"))["ok"])
            deliver.assert_called_once()
            self.assertFalse(self.session.handle(dict(op="exec", owner_input=True, command="true"))["ok"])
        self.actor.allow_input = True
        server = mcp.Server(self.actor)
        result = server._tools_call({"name": "desktop_key",
                                    "arguments": {"task_id": self.task.name, "key": "ret", "owner_input": True}})
        self.assertTrue(result["isError"])

    def test_desktop_capture_cadence_follows_recent_demand(self):
        session = self.session
        now = time.monotonic()
        session.captured_at = now - 0.3
        with patch.object(vm, "capture", return_value=b"frame") as capture:
            session.guest_check()
            capture.assert_not_called()
            desktop_capture.request(self.task)
            session.guest_check()
            capture.assert_not_called()
            desktop_capture.request(self.task, live=True)
            session.guest_check()
            capture.assert_called_once_with(session.work)
            self.assertEqual(self.owner.screenshot(self.task.name), b"frame")
            session.guest_check()
            capture.assert_called_once()
            expired = time.time() - desktop_capture.DEMAND_SECONDS - 1
            for name in ("live-capture", "preview-capture"):
                os.utime(self.task / name, (expired, expired))
            session.captured_at = now - 10
            session.guest_check()
            capture.assert_called_once()

    def test_live_input_expiring_during_heartbeat_cannot_reach_guest(self):
        with patch.object(inputs, "deliver") as deliver, patch.object(
                self.session, "send", return_value={"ok": True, "paused": False}):
            self.assertTrue(self.session.handle({"op": "take", "operator": "viewer"})["ok"])
            now = time.monotonic()
            with patch.object(time, "monotonic", side_effect=[now, now, now + 2]):
                result = self.session.handle(dict(op="key", operator="viewer", key="ret",
                                                  live_until=now + 1))
            self.assertFalse(result["ok"])
            deliver.assert_not_called()

    def test_guest_installer_rejects_altered_archives(self):
        import hashlib
        import runpy
        path = controller.ROOT / "iso/airootfs/usr/local/lib/kazeni/packages.py"
        install = runpy.run_path(str(path))["install"]
        archive = self.root / "tree.pkg.tar.zst"
        archive.write_bytes(b"fixture")
        (self.root / "tree.sha256").write_text(hashlib.sha256(b"fixture").hexdigest())
        with patch.dict(install.__globals__, CACHE=self.root), patch("subprocess.run") as run:
            self.assertFalse(install("../tree"))
            archive.write_bytes(b"changed")
            self.assertFalse(install("tree"))
            run.assert_not_called()
            archive.write_bytes(b"fixture")
            run.return_value.returncode = 0
            self.assertTrue(install("tree"))
            self.assertEqual(run.call_args.args[0], ["/usr/bin/pacman", "-U", "--noconfirm",
                                                    "--needed", str(archive)])
