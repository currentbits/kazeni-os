"""Task-tree invariants. Integration commands may only reach a dependent VM."""
import base64
from contextlib import ExitStack
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import coding, controller, fleet, vm, worker
from kazeni.controller import Controller, read, record
from kazeni.worker import check, Stopped


class FleetTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.repo = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.state = self.repo / "state"
        self.owner = Controller(self.repo, state_dir=self.state)
        self.settings = dict(title="Daily", lease=900, children=["Morning", "Night"],
                             prompt="Verify", provider="local", model="demo", limit=11)

    def start(self):
        def fake_start(control, commit, reservation, *, task_id, fleet, expires_at):
            task = control.tasks / task_id
            task.mkdir()
            lock = self.stack.enter_context((task / "owner").open("xb"))
            self.assertTrue(controller.acquire(lock))
            self.assertEqual(control.coding, True)
            info = dict(id=task_id, commit=commit, created_at=time.time(), expires_at=expires_at,
                        state="queued", mode="coding", **fleet)
            record(task, info)
            return info

        self.stack.enter_context(patch.object(Controller, "prepare", return_value="b"*40))
        self.stack.enter_context(patch.object(Controller, "_start", autospec=True, side_effect=fake_start))
        self.agents = self.stack.enter_context(patch.object(fleet.agent, "start"))
        root = fleet.launch(self.owner, **self.settings)
        self.root = self.owner.path(root["id"])
        self.children = [self.owner.path(child) for child in root["children"]]
        self.data = root

    def close(self, child, patch_bytes=b"", outcome="success"):
        record(child, read(child), state="closed", outcome=outcome)
        (child / "report.patch").write_bytes(patch_bytes)

    def test_revision_deadline_and_turns_are_shared(self):
        self.start()
        self.assertEqual(self.agents.call_count, 3)
        self.assertEqual([call.kwargs["limit"] for call in self.agents.call_args_list], [5, 3, 3])
        self.assertTrue((self.root / "fleet.ready").exists())
        for child in self.children:
            info = read(child)
            self.assertEqual(info["parent_id"], self.root.name)
            self.assertEqual(info["expires_at"], self.data["expires_at"])
            self.assertEqual(info["commit"], self.data["commit"])
        self.assertIn("Morning", self.agents.call_args_list[0].kwargs["prompt"])

    def test_schedule_reserves_the_exact_fleet_id_once(self):
        for value in ("../not-a-task", "a" * 23, False):
            with self.assertRaisesRegex(ValueError, "reserved fleet"):
                fleet.launch(self.owner, fleet_id=value, **self.settings)
        self.settings["fleet_id"] = "e" * 24
        self.start()
        self.assertEqual(self.data["id"], "e" * 24)
        with self.assertRaises(FileExistsError):
            fleet.launch(self.owner, **self.settings)
        self.assertEqual(self.agents.call_count, 3)

    def test_cannot_overcommit_or_delegate_from_a_bound_session(self):
        for children in ([], ["one"], ["a", "b", "c", "d", "e", "f", "g"], [" ", "b"]):
            with self.assertRaises(ValueError):
                fleet.launch(self.owner, **dict(self.settings, children=children))
        with self.assertRaises(ValueError):
            fleet.launch(self.owner, **dict(self.settings, limit=2))
        with self.assertRaises(PermissionError):
            fleet.launch(Controller(self.repo, coding=True, state_dir=self.state), **self.settings)
        with patch.object(Controller, "prepare", return_value="b"*40), \
                controller.reserve(self.state), controller.reserve(self.state):
            with self.assertRaises(BlockingIOError):
                fleet.launch(self.owner, **self.settings)
            self.assertEqual(self.owner.list_tasks(), [])
            with controller.reserve(self.state), controller.reserve(self.state):
                pass

    def test_larger_fleet_shares_a_bounded_queue_and_single_base(self):
        self.settings.update(children=list("abcdef"), strategy="workflow",
                             needs=[[], [], [0, 1], [], [2, 3], [4]], limit=29)
        self.start()
        self.assertEqual(len(self.children), 6)
        self.assertEqual(self.agents.call_count, 7)
        self.assertEqual([call.kwargs["limit"] for call in self.agents.call_args_list], [5] + [4]*6)
        self.assertEqual([path for path, _ in fleet.dependencies(self.children[4], read(self.children[4]))],
                         [self.children[2], self.children[3]])
        for i, child in enumerate(self.children):
            self.close(child, f"change-{i}".encode())
        with patch.object(fleet, "apply_patch") as apply:
            fleet.integrate(self.root, self.data, Mock(), Mock())
            self.assertEqual([call.args[0] for call in apply.call_args_list], [b"change-5"])

    def test_large_fleet_refuses_partial_admission_and_releases_locks(self):
        settings = dict(self.settings, children=list("abcd"))
        with patch.object(Controller, "prepare", return_value="b"*40), controller.reserve(self.state):
            with self.assertRaises(BlockingIOError):
                fleet.launch(self.owner, **settings)
            self.assertEqual(self.owner.list_tasks(), [])
        with ExitStack() as reservations:
            for i in range(7):
                reservations.enter_context(controller.reserve(self.state, large_fleet=i >= 4))
            with self.assertRaises(BlockingIOError):
                controller.reserve(self.state, large_fleet=True)

    def test_child_connections_are_distinct_and_never_merged(self):
        self.settings.update(provider="openai", key="private-lead", overrides=[
            dict(provider="local", endpoint="http://localhost:1234/v1", model="child-a"),
            dict(provider="anthropic", key="private-child", model="child-b")])
        self.start()
        lead, first, second = [call.kwargs for call in self.agents.call_args_list]
        self.assertEqual(lead["key"], "private-lead")
        self.assertNotIn("key", first)
        self.assertEqual(first["model"], "child-a")
        self.assertEqual(second["key"], "private-child")
        self.assertNotIn("endpoint", second)
        for task in (self.root, *self.children):
            self.assertNotIn("private-", (task / "status.json").read_text())

    def test_rejects_invalid_child_connections_before_reserving(self):
        for choices in ([None], [None, {}], [None, dict(provider="openai", model="a")],
                        [None, dict(provider="local", model="a", limit=5)]):
            with self.assertRaises(ValueError):
                fleet.launch(self.owner, **self.settings, overrides=choices)
        self.assertEqual(self.owner.list_tasks(), [])

    def test_cancel_tree_and_scope(self):
        self.start()
        child, sibling = self.children
        bound = Controller(self.repo, state_dir=self.state, coding=True, task_id=child.name)
        self.assertNotIn("parent_id", bound.status(child.name))
        for other in (self.root, sibling):
            with self.assertRaises(PermissionError):
                bound.cancel(other.name)
        bound.cancel(child.name)
        self.assertFalse((sibling / "cancel").exists())
        self.assertFalse((self.root / "cancel").exists())
        lead = Controller(self.repo, state_dir=self.state, coding=True, task_id=self.root.name)
        with self.assertRaises(PermissionError):
            lead.cancel(self.root.name)
        self.owner.cancel(self.root.name)
        for task in (self.root, *self.children):
            with self.assertRaises(Stopped):
                check(task, time.monotonic()+3)

    def test_launch_failure_never_releases_the_start_barrier(self):
        with patch.object(Controller, "prepare", return_value="a"*40), \
                patch("kazeni.controller.subprocess.Popen"), \
                patch("kazeni.fleet.agent.start", side_effect=[None, RuntimeError("no agent")]):
            with self.assertRaisesRegex(RuntimeError, "no agent"):
                fleet.launch(self.owner, **self.settings)
        tasks = [p for p in self.owner.tasks.iterdir() if p.is_dir()]
        self.assertEqual(len(tasks), 2)
        for task in tasks:
            self.assertTrue((task / "cancel").exists())
            self.assertFalse((task / "fleet.ready").exists())

    def test_only_initial_handshake_can_retry_and_only_once(self):
        self.start()
        image, code, variables, emulator = [self.repo / name for name in
                                             ("guest.iso", "code.fd", "vars.fd", "qemu-system-x86_64")]
        for part in (image, code, variables, emulator):
            part.touch()
        self.stack.enter_context(patch.object(vm, "find_firmware", return_value=(code, variables)))
        self.stack.enter_context(patch.object(worker.hibernate.shutil, "which", return_value=str(emulator)))

        def boot(work, *args, **kwargs):
            self.assertEqual((work / "source.tar").read_bytes(), b"snapshot")
            for name in ("qemu.log", "control", "agent", "packages"):
                (work / name).touch(exist_ok=False)
            return Mock(pid=123, vm_pid=123, level="filter")

        def archive(repo, commit, work, deadline):
            (work / "source.tar").write_bytes(b"snapshot")

        for task, error, attempts in [(self.children[0], coding.StartupTimeout("startup"), 2),
                                     (self.children[1], TimeoutError("command"), 1)]:
            with self.subTest(error=error), patch.object(worker, "capacity", return_value=True), \
                    patch.object(worker.scheduler, "_cpus", return_value=8), \
                    patch.object(worker.scheduler.host_pressure, "sample",
                                 return_value=worker.scheduler.host_pressure.Sample()), \
                    patch.object(worker, "snapshot", side_effect=archive) as snapshot, \
                    patch.object(vm, "launch", side_effect=boot), patch.object(vm, "stop") as stop, \
                    patch.object(coding, "supervise", side_effect=error) as monitor, \
                    patch.object(worker.signal, "signal"):
                worker.run(task, self.repo, image, False, 0)
                snapshot.assert_called_once()
                self.assertEqual(stop.call_count, attempts)
                self.assertEqual(monitor.call_count, attempts)
                self.assertEqual(len({call.args[3] for call in monitor.call_args_list}), 1)
                self.assertEqual(read(task)["outcome"], "failed")
                self.assertEqual(read(task)["boot_attempt"], attempts)
                self.assertFalse((task / "vm").exists())

    def test_failed_or_wrong_child_cannot_trigger_integration(self):
        self.start()
        a, b = self.children
        self.close(a)
        self.close(b, outcome="failed")
        with self.assertRaisesRegex(RuntimeError, "Integration skipped"):
            fleet.wait_for_children(self.root, self.data, time.monotonic()+1, check)
        record(b, read(b), commit="c"*40, outcome="success")
        with self.assertRaisesRegex(ValueError, "Mismatched"):
            fleet.wait_for_children(self.root, self.data, time.monotonic()+1, check)

    def test_handoff_is_opaque_chunked_and_checked(self):
        self.start()
        payload = b"$(touch host)\xff" * 8000
        self.close(self.children[0], payload)
        self.close(self.children[1])
        calls = []

        def send(op, command):
            self.assertEqual(op, "exec")
            self.assertNotIn("touch host", command)
            self.assertLess(len(command), 100000)
            calls.append(command)
            return {"ok": True, "exit_code": 0}
        fleet.integrate(self.root, self.data, send, lambda: None)
        self.assertEqual(read(self.root)["integrated"], 2)
        self.assertEqual(b"".join(base64.b64decode(c.split("'")[1]) for c in calls[:-1]), payload)
        self.assertTrue(calls[-1].startswith("git apply "))
        with self.assertRaisesRegex(RuntimeError, "could not be combined"):
            fleet.integrate(self.root, self.data, lambda *a, **k: {"ok": True, "exit_code": 1}, lambda: None)

    def test_sequence_exports_the_cumulative_patch_only_once(self):
        self.settings.update(children=["One", "Two", "Three"], strategy="sequence")
        self.start()
        self.assertIn("already applied", self.agents.call_args_list[-1].kwargs["prompt"])
        self.assertNotIn("strategy", self.agents.call_args_list[-1].kwargs)
        for index, task in enumerate([*self.children, self.root]):
            data = read(task)
            fleet.wait_for_children(task, data, time.monotonic()+2, check)
            if index:
                send = Mock(return_value={"ok": True, "exit_code": 0})
                fleet.integrate(task, data, send, lambda: None)
                self.assertEqual(send.call_count, 2)
                chunk = send.call_args_list[0].kwargs["command"].split("'")[1]
                self.assertEqual(base64.b64decode(chunk), bytes(range(index)))
                self.assertEqual(read(task)["integrated"], index)
            self.close(task, bytes(range(index+1)))

    def test_workflow_join_passes_only_the_final_combined_patch_to_the_lead(self):
        self.settings.update(children=["One", "Two", "Join"], strategy="workflow",
                             needs=[[], [], [0, 1]], workspace_id="a"*32, memory="Style guidelines")
        self.start()
        first, second, join = self.children
        self.assertEqual(fleet.dependencies(second, read(second)), [])
        for task, call in zip([self.root, *self.children], self.agents.call_args_list):
            self.assertEqual(read(task)["workspace_id"], "a"*32)
            self.assertNotIn("Style guidelines", (task / "status.json").read_text())
            self.assertEqual(call.kwargs["prompt"].count("Style guidelines"), 1)
            client = Controller(self.repo, state_dir=self.state, coding=True, task_id=task.name)
            self.assertFalse({"needs", "workspace_id"} & client.status(task.name).keys())
        self.close(first, b"one")
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            fleet.integrate(join, read(join), self.fail, lambda: None)
        self.close(second, b"two")
        for task, expected in [(join, [b"one", b"two"]), (self.root, [b"joined"])]:
            send = Mock(return_value={"ok": True, "exit_code": 0})
            fleet.integrate(task, read(task), send, lambda: None)
            self.assertEqual([base64.b64decode(c.kwargs["command"].split("'")[1])
                              for c in send.call_args_list[::2]], expected)
            self.close(task, b"joined")

    def test_workflow_partial_chain_and_failed_dependency(self):
        self.settings.update(children=["One", "Two", "Three"], strategy="workflow", needs=[[], [], [0]])
        self.start()
        first, second, third = self.children
        self.close(first, outcome="failed")
        fleet.wait_for_children(second, read(second), time.monotonic()+2, check)
        with self.assertRaisesRegex(RuntimeError, "earlier assignment failed"):
            fleet.wait_for_children(third, read(third), time.monotonic()+2, check)
        record(self.root, self.data, needs=[[], [0], [0]])
        with self.assertRaises(ValueError):
            fleet.dependencies(third, read(third))

    def test_invalid_workflow_stops_before_reserving_or_starting(self):
        with patch.object(Controller, "prepare") as prepare:
            for strategy, needs in (("workflow", [[], [False]]), ("workflow", [[], [1]]),
                                    ("workflow", None), ("parallel", [[], []])):
                with self.assertRaises(ValueError):
                    fleet.launch(self.owner, **self.settings, strategy=strategy, needs=needs)
            prepare.assert_not_called()

    def test_sequence_waits_before_admission_and_skips_failed_predecessor(self):
        self.settings.update(strategy="sequence")
        self.start()
        first, second = self.children
        with patch.object(fleet.time, "sleep", side_effect=lambda _: self.close(first, outcome="failed")), \
                patch.object(worker.scheduler, "reserve") as reserve:
            worker.run(second, self.repo, "iso", False, 0)
            reserve.assert_not_called()
        self.assertIn("earlier assignment failed", read(second)["error"])
        self.assertEqual(read(second)["outcome"], "failed")

    def test_sequence_checks_order_and_cancellation(self):
        with self.assertRaises(ValueError):
            fleet.launch(self.owner, **self.settings, strategy="unknown")
        self.settings.update(strategy="sequence")
        self.start()
        first, second = self.children
        self.close(first, b"private")
        record(first, read(first), stage=2)
        with self.assertRaisesRegex(ValueError, "Mismatched"):
            fleet.integrate(second, read(second), self.fail, lambda: None)
        self.owner.cancel(self.root.name)
        with self.assertRaises(Stopped):
            fleet.wait_for_children(second, read(second), time.monotonic()+1, check)

    def test_oversized_patch_rejected(self):
        self.start()
        self.close(self.children[0], b"x" * (512*1024+1))
        self.close(self.children[1])
        with self.assertRaisesRegex(ValueError, "512 KiB"):
            fleet.integrate(self.root, self.data, self.fail, lambda: None)
