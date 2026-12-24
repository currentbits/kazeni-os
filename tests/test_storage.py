"""Kazeni's own disk use: protections, reviewed removal and the opt-in automatic policy."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from kazeni import artifact_cache, ci_retention, storage, studio_api, studio_ops
from kazeni.controller import acquire, record
from tests import test_ci_retention, test_studio_ops
from tests.test_studio_patch import PatchRepo

OLD = 90 * 86400


def age(path, seconds=OLD):
    when = time.time() - seconds
    os.utime(path, (when, when), follow_symlinks=False)


def tree(root):
    """Everything below a directory, with content, so a test can require that nothing changed."""
    return {str(path.relative_to(root)): (path.lstat().st_ino, path.lstat().st_mtime_ns,
                                          path.read_bytes() if path.is_file() and not path.is_symlink() else None)
            for path in sorted(root.rglob("*"))}


class Storage(PatchRepo):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.project = self.mission._owner.tasks
        self.number = 0
        # The inherited record has no cleanup or close time, so it is never offered.

    def closed(self, *, vm=False, partial=False, screenshot=True, folder=None, **changes):
        self.number += 1
        name = f"{self.number:024x}"
        task = (folder or self.project) / name
        task.mkdir(mode=0o700)
        (task / "owner").touch(0o600)
        record(task, dict(dict(id=name, commit=self.commit, mode="coding", state="closed", outcome="success",
                               cleanup="complete", created_at=time.time() - OLD, closed_at=time.time() - OLD), **changes))
        if screenshot:
            (task / "desktop.png").write_bytes(b"p" * 5000)
        if partial:
            (task / "desktop.tmp").write_bytes(b"p" * 5000)
            age(task / "desktop.tmp")
        if vm:
            (task / "vm" / "nested").mkdir(parents=True)
            (task / "vm" / "nested" / "disk.qcow2").write_bytes(b"d" * 9000)
        return task

    def plan(self, days=30):
        return storage.plan(self.state, days)

    def names(self, days=30):
        return {item["name"] for item in self.plan(days)["items"]}

    def apply(self, plan):
        return storage.reclaim(self.state, [item["id"] for item in plan["items"]], plan["days"],
                               plan["expires_at"], plan["token"])

    def enable(self, **changes):
        settings = dict(dict(enabled=True, free_mib=storage.Policy().free_mib, days=7), **changes)
        return storage.set_policy(self.state, **settings, stamp=storage.status(self.state)["policy"]["stamp"])

    def low_space(self):
        return patch("kazeni.storage._free", return_value=0)


class ReviewTests(Storage):
    def test_plan_writes_nothing_and_apply_removes_only_the_reviewed_items(self):
        task = self.closed(vm=True, partial=True)
        sparse = task / "vm" / "sparse.img"
        with sparse.open("wb") as stream:
            stream.truncate(64 * storage.MIB)
        before = tree(self.state)
        plan = self.plan()
        self.assertEqual(tree(self.state), before)
        self.assertEqual({(item["kind"], item["name"]) for item in plan["items"]}, {
            ("vm", f"{task.name}/vm"), ("partial", f"{task.name}/desktop.tmp"),
            ("screenshots", f"{task.name}/desktop.png")})
        blocks = sum(path.lstat().st_blocks * 512 for path in
                     (task / "desktop.png", task / "desktop.tmp", task / "vm", *(task / "vm").rglob("*")))
        self.assertEqual(plan["bytes"], blocks)
        self.assertLess(blocks, storage.MIB)
        self.closed()  # Added after the review.
        self.assertEqual(self.apply(plan), dict(removed=3, bytes=blocks, skipped=[]))
        self.assertEqual({path.name for path in task.iterdir()}, {"owner", "status.json"})
        self.assertEqual(len(self.names()), 1)
        self.assertEqual(self.apply(plan)["removed"], 0)

    def test_token_covers_items_age_expiry_and_state_directory(self):
        task = self.closed()
        plan = self.plan()
        item = plan["items"][0]["id"]
        for changed in (dict(items=[]), dict(items=["0" * 64]), dict(days=0), dict(expires_at=plan["expires_at"] + 1),
                        dict(reviewed="0" * 64), dict(items="x"), dict(items=[1]), dict(expires_at=None)):
            args = dict(dict(items=[item], days=30, expires_at=plan["expires_at"], reviewed=plan["token"]), **changed)
            with self.subTest(changed), self.assertRaises(ValueError):
                storage.reclaim(self.state, **args)
        with patch("kazeni.storage.time.time", return_value=plan["expires_at"] + 1), self.assertRaises(ValueError):
            self.apply(plan)
        other = self.root / "other"
        other.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            storage.reclaim(other, [item], 30, plan["expires_at"], plan["token"])
        self.assertTrue((task / "desktop.png").exists())

    def test_minimum_age_and_page_size(self):
        self.closed(closed_at=time.time() - 3 * 86400)
        self.assertEqual(self.names(), set())
        self.assertEqual(len(self.names(days=2)), 1)
        for days in (-1, 3651, True, 1.5):
            with self.assertRaises(ValueError):
                self.plan(days)
        self.closed()
        with patch("kazeni.storage.MAX_ITEMS", 1):
            plan = self.plan(days=0)
            self.assertEqual((len(plan["items"]), plan["remaining"]), (1, 1))

    def test_changes_between_plan_and_apply_are_skipped(self):
        def replace(task):
            (task / "desktop.png").unlink()
            (task / "desktop.png").write_bytes(b"p" * 5000)

        def rewrite(task):
            info = (task / "desktop.png").stat()
            (task / "desktop.png").write_bytes(b"q" * 5000)
            os.utime(task / "desktop.png", ns=(info.st_atime_ns, info.st_mtime_ns))

        def refer(task):
            folder = self.project / "objectives" / ("e" * 24)
            folder.mkdir(parents=True, mode=0o700)
            record(folder, dict(id="e" * 24, state="running", planner=task.name))

        changes = dict(
            replace=replace, rewrite=rewrite, refer=refer,
            reopen=lambda task: record(task, dict(id=task.name, state="running", mode="coding")),
            checkpoint=lambda task: (task / "checkpoint.patch").write_bytes(b"work"),
            link=lambda task: ((task / "desktop.png").unlink(), (task / "desktop.png").symlink_to(self.repo / "old.txt")),
            hardlink=lambda task: os.link(task / "desktop.png", self.root / "second-name"),
        )
        for name, change in changes.items():
            with self.subTest(name):
                task = self.closed()
                plan = self.plan()
                plan["items"] = [item for item in plan["items"] if item["name"].startswith(task.name)]
                with storage._base(self.state) as base:
                    plan["token"] = storage._token(base, [item["id"] for item in plan["items"]], 30, plan["expires_at"])
                time.sleep(.02)  # File times advance with the kernel tick, not with every write.
                change(task)
                result = self.apply(plan)
                self.assertEqual((result["removed"], result["skipped"]), (0, [plan["items"][0]["id"]]))
                self.assertTrue(os.path.lexists(task / "desktop.png"))
        self.assertTrue((self.repo / "old.txt").exists())

    def test_a_directory_changed_after_its_review_is_kept(self):
        task = self.closed(vm=True, screenshot=False)
        plan = self.plan()
        time.sleep(.02)
        (task / "vm" / "nested" / "new.txt").write_text("written after the review")
        self.assertEqual(self.apply(plan)["removed"], 0)
        self.assertTrue((task / "vm" / "nested" / "disk.qcow2").exists())

    def test_a_file_rewritten_while_removing_survives(self):
        task = self.closed(vm=True, screenshot=False)
        disk = task / "vm" / "nested" / "disk.qcow2"
        real = storage._drop

        def drop(fd, row, place):
            if row[0] == disk.name:
                disk.write_bytes(b"new content")
            return real(fd, row, place)

        plan = self.plan()
        with patch("kazeni.storage._drop", drop):
            self.assertEqual(self.apply(plan)["removed"], 0)
        self.assertEqual(disk.read_bytes(), b"new content")

    def test_a_file_added_while_removing_survives(self):
        task = self.closed(vm=True, screenshot=False)
        added = task / "vm" / "nested" / "late.txt"
        real = os.unlink

        def unlink(name, **kwargs):
            real(name, **kwargs)
            if name == "disk.qcow2":
                added.write_text("late")

        plan = self.plan()
        with patch("kazeni.storage.os.unlink", unlink):
            self.assertEqual(self.apply(plan)["removed"], 0)
        self.assertEqual(added.read_text(), "late")


class ProtectionTests(Storage):
    def kept(self, task, days=0):
        """Nothing in this task is offered, removed by a plan or taken automatically."""
        before = tree(task)
        plan = self.plan(days)
        self.assertFalse([item for item in plan["items"] if item["name"].startswith(task.name)])
        self.apply(plan)
        with self.low_space():
            (self.state / storage.TURN).unlink(missing_ok=True)
            storage.maintain(self.state)
        self.assertEqual(tree(task), before)

    def setUp(self):
        super().setUp()
        self.enable(days=1)

    def test_control_task_is_removable(self):
        self.closed(vm=True, partial=True)
        self.assertEqual(len(self.names(0)), 3)

    def test_open_restorable_and_unfinished_tasks(self):
        cases = [dict(state=state) for state in ("queued", "provisioning", "running", "exporting", "suspending",
                                                 "suspended", "resuming", "cleaning", "failed", "")]
        cases += [dict(cleanup="pending"), dict(cleanup=None), dict(sealed={"image": "x"}), dict(boot_files=["x"]),
                  dict(resume_safe=True), dict(checkpoint_bytes=10), dict(closed_at=None), dict(closed_at=True),
                  dict(closed_at=time.time() + 1e6), dict(mode="ci"), dict(mode=None), dict(id="f" * 24)]
        for changes in cases:
            with self.subTest(changes):
                self.kept(self.closed(vm=True, partial=True, **changes))

    def test_checkpoints_and_continuation_files(self):
        task = self.closed(vm=True, partial=True)
        (task / "checkpoint.patch").write_bytes(b"unfinished work")
        self.kept(task)
        task = self.closed(screenshot=False)
        for name in ("checkpoint.tmp", "restore.patch", "restore.tmp", "conversation.json", "agent.json", "notes.txt"):
            (task / name).write_text("{}")
            age(task / name)
        self.kept(task)

    def test_locked_or_unlocked_records(self):
        for name in ("owner", "agent.lock"):
            task = self.closed(vm=True, partial=True)
            with (task / name).open("a+b") as lock:
                self.assertTrue(acquire(lock))
                self.kept(task)
        task = self.closed(vm=True)
        (task / "owner").unlink()
        self.kept(task)
        task = self.closed(vm=True)
        task.chmod(0o755)
        self.kept(task)

    def test_everything_that_refers_to_a_task(self):
        places = [self.project / folder / ("e" * 24) for folder in
                  ("objectives", "runs", "agent-dispatch-in", "agent-dispatch-out", "agent-handoff-out",
                   "remote-workflow", "remote-fleet", "publisher", "a-future-record")]
        key = self.project.name
        places += [self.state / "worktrees" / key / "records", self.state / "reviews" / key]
        for place in places:
            with self.subTest(str(place.relative_to(self.state))):
                task = self.closed(vm=True, partial=True)
                place.mkdir(parents=True, mode=0o700)
                (place / "state.json").write_text(json.dumps({"nested": [{"any_field": task.name}]}))
                self.kept(task)
        task = self.closed(vm=True)
        (self.state / "reviews" / key / f"{task.name}.json").write_text("{}")
        self.kept(task)

    def test_teams_and_tasks_named_by_open_or_ci_tasks(self):
        for changes in (dict(fleet_id="e" * 24), dict(parent_id="e" * 24), dict(children=["e" * 24])):
            self.kept(self.closed(vm=True, partial=True, **changes))
        for changes in (dict(state="suspended"), dict(mode="ci")):
            task = self.closed(vm=True, partial=True)
            self.closed(source=task.name, **changes)
            self.kept(task)

    def test_unreadable_records_keep_their_whole_project(self):
        task = self.closed(vm=True, partial=True)
        folder = self.project / "objectives"
        folder.mkdir(mode=0o700)
        cached = self.state / "ci-cache" / ("d" * 64)
        cached.parent.mkdir(mode=0o700)
        cached.write_bytes(b"input")
        age(cached)
        (folder / "state.json").symlink_to(self.repo / "old.txt")
        self.kept(task)
        self.assertEqual(self.plan()["unavailable"], [self.project.name])
        self.assertTrue(cached.exists())
        (folder / "state.json").unlink()
        (folder / ("e" * 24)).symlink_to(self.root)  # A linked folder could hide what it refers to.
        self.kept(task)
        (folder / ("e" * 24)).unlink()
        self.closed(screenshot=False).joinpath("status.json").write_text("{broken")
        self.kept(task)
        self.assertTrue(cached.exists())

    def test_patches_need_the_owner_receipt_for_the_same_export(self):
        for mode in ("coding", "report"):
            for outcome in ("success", "failed"):
                task = self.closed(screenshot=False, mode=mode, outcome=outcome)
                (task / "report.patch").write_bytes(b"work")
                with self.subTest(mode=mode, outcome=outcome):
                    self.kept(task)
                    storage.record_applied(task, b"another export")
                    self.kept(task)
                    storage.record_applied(task, b"work")
                    if outcome == "failed":
                        self.kept(task)
                        continue
                    self.assertIn(f"{task.name}/report.patch", self.names())
                    with self.low_space():
                        (self.state / storage.TURN).unlink(missing_ok=True)
                        self.assertEqual(storage.maintain(self.state), 0)
                    self.assertEqual(self.apply(self.plan())["removed"], 1)
                    self.assertFalse((task / "report.patch").exists())

    def test_private_state_is_never_offered(self):
        self.closed(vm=True, partial=True)
        names = ("suspend-identity.txt", "usage.sqlite3", "quotas.json", "budget.json", "prices.json", "remote.sqlite3",
                 "scheduler-pressure.json", "unknown.bin")
        kept = []
        for folder in (self.state, self.project):
            for name in names:
                kept.append(folder / name)
        for folder in ("vault", "grants", "publisher"):
            (self.state / folder).mkdir(mode=0o700)
            kept.append(self.state / folder / "secret.tmp")
        for path in kept:
            path.write_text("keep")
            age(path)
        self.apply(self.plan(0))
        with self.low_space():
            storage.maintain(self.state)
        self.assertTrue(all(path.read_text() == "keep" for path in kept))

    def test_partial_files_must_be_idle_even_without_a_minimum_age(self):
        task = self.closed(screenshot=False)
        fresh, stale = self.state / f".{'a' * 32}.tmp", self.state / f".{'b' * 32}.tmp"
        for path in (task / "desktop.tmp", fresh, stale):
            path.write_text("partial")
        age(stale)
        self.assertEqual(self.names(0), {stale.name})


class PathTests(Storage):
    def test_links_are_never_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "desktop.png").write_text("not ours")
        before = tree(outside)
        task = self.closed(screenshot=False)
        (task / "vm").symlink_to(outside)
        (task / "desktop.png").symlink_to(outside / "desktop.png")
        inner = self.closed(vm=True, screenshot=False)
        (inner / "vm" / "escape").symlink_to(outside)
        (self.project / ("9" * 24)).symlink_to(outside)
        with self.assertRaises(OSError):
            alias = self.root / "alias"
            alias.symlink_to(self.state)
            storage.plan(alias)
        self.assertEqual(self.names(0), set())  # A linked record makes the project unreadable.
        (self.project / ("9" * 24)).unlink()
        plan = self.plan(0)
        self.assertEqual([item["name"] for item in plan["items"]], [f"{inner.name}/vm"])
        self.assertEqual(self.apply(plan)["removed"], 1)
        self.assertFalse((inner / "vm").exists())
        self.assertEqual(tree(outside), before)

    def test_swapped_directories_do_not_redirect_removal(self):
        outside = self.root / "outside"
        (outside / "nested").mkdir(parents=True)
        (outside / "nested" / "disk.qcow2").write_bytes(b"d" * 9000)
        before = tree(outside)
        real = storage._drop
        for level in ("vm", "vm/nested"):
            with self.subTest(level):
                task = self.closed(vm=True, screenshot=False)
                target = task / level
                armed = [True]

                def swap(fd, row, place):
                    if armed and row[0] == target.name:
                        armed.clear()
                        target.rename(self.root / f"moved-{self.number}")
                        target.symlink_to(outside if level == "vm" else outside / "nested")
                    return real(fd, row, place)

                plan = self.plan()
                with patch("kazeni.storage._drop", swap):
                    self.assertEqual(self.apply(plan)["removed"], 0)
                self.assertFalse(armed)
                self.assertEqual(tree(outside), before)
                target.unlink()

    def test_swapped_task_directory_keeps_using_the_locked_one(self):
        task = self.closed(vm=True, screenshot=False)
        plan = self.plan()
        decoy = self.root / "decoy"
        (decoy / "vm" / "nested").mkdir(parents=True)
        (decoy / "vm" / "nested" / "disk.qcow2").write_bytes(b"d" * 9000)
        before = tree(decoy)
        real = storage._describe

        def swap(fd, name, info, place):
            if name == "vm" and not task.is_symlink():
                task.rename(self.root / "locked")
                task.symlink_to(decoy)
            return real(fd, name, info, place)

        with patch("kazeni.storage._describe", swap):
            self.apply(plan)
        self.assertEqual(tree(decoy), before)

    def test_other_owners_filesystems_and_open_permissions_are_refused(self):
        task = self.closed(vm=True)
        plan = self.plan()
        with patch("kazeni.storage.os.getuid", return_value=os.getuid() + 1):
            for action in (self.plan, lambda: self.apply(plan)):
                with self.assertRaises(PermissionError):
                    action()
        real = storage._place
        inode = (task / "vm" / "nested").stat().st_ino
        with patch("kazeni.storage._place", lambda fd: ("other", 1) if os.fstat(fd).st_ino == inode else real(fd)):
            self.assertEqual(self.names(), {f"{task.name}/desktop.png"})
            self.assertEqual(self.apply(plan)["removed"], 1)
        self.assertTrue((task / "vm" / "nested" / "disk.qcow2").exists())
        self.state.chmod(0o755)
        with self.assertRaises(PermissionError):
            self.plan()


class AutomaticTests(Storage):
    def test_off_by_default(self):
        self.closed(vm=True, partial=True)
        self.assertEqual(storage.Policy().enabled, False)
        before = tree(self.state)
        with self.low_space():
            self.assertEqual(storage.maintain(self.state), 0)
        self.assertEqual(tree(self.state), before)

    def test_takes_only_regenerable_files_past_the_minimum_age(self):
        self.enable()
        old = self.closed(vm=True, partial=True)
        recent = self.closed(vm=True, closed_at=time.time() - 86400)
        (old / "report.patch").write_bytes(b"work")
        storage.record_applied(old, b"work")
        with patch("kazeni.storage._free", return_value=2**60), patch("kazeni.storage._Scan") as scan:
            self.assertEqual(storage.maintain(self.state), 0)
            scan.assert_not_called()
        with self.low_space():
            self.assertGreater(storage.maintain(self.state), 9000)
        self.assertFalse((old / "vm").exists() or (old / "desktop.tmp").exists())
        self.assertTrue((old / "desktop.png").exists() and (old / "report.patch").exists())
        self.assertTrue((recent / "vm").exists())
        self.assertEqual(set(storage.AUTOMATIC), {"vm", "partial", "cache"})

    def test_stops_at_the_threshold_and_waits_between_scans(self):
        self.enable()
        for _ in range(3):
            self.closed(vm=True, screenshot=False)
        floor = storage.Policy().free_mib * storage.MIB
        with patch("kazeni.storage._free", side_effect=[0, 0, floor]):
            self.assertGreater(storage.maintain(self.state), 0)
        self.assertEqual(len(self.names()), 1)
        with self.low_space():
            self.assertEqual(storage.maintain(self.state), 0)
            age(self.state / storage.TURN)
            self.assertGreater(storage.maintain(self.state), 0)

    def test_a_waiting_job_can_need_more_than_the_policy_keeps(self):
        self.enable()
        self.closed(vm=True, screenshot=False)
        free = storage.Policy().free_mib * storage.MIB
        with patch("kazeni.storage._free", return_value=free):
            self.assertEqual(storage.maintain(self.state), 0)
            self.assertGreater(storage.maintain(self.state, free + 1), 0)

    def test_concurrent_callers_and_failures(self):
        self.enable()
        size = self.closed(vm=True, screenshot=False)
        expected = self.plan()["bytes"]
        with self.low_space(), ThreadPoolExecutor(8) as pool:
            freed = list(pool.map(lambda _: storage.maintain(self.state), range(16)))
        self.assertEqual(sorted(freed)[-2:], [0, expected])
        self.assertFalse((size / "vm").exists())
        self.assertEqual(storage.maintain(self.root / "missing"), 0)
        with patch("kazeni.storage._free", side_effect=RuntimeError):
            self.assertEqual(storage.maintain(self.state), 0)
        (self.state / storage.SETTINGS).write_text("[]")
        self.assertEqual(storage.maintain(self.state), 0)
        with self.assertRaises(ValueError):
            storage.status(self.state)

    def test_policy_requires_its_reviewed_stamp_and_valid_limits(self):
        stamp = storage.status(self.state)["policy"]["stamp"]
        self.enable(free_mib=2048)
        self.assertEqual(storage.status(self.state)["policy"]["free_mib"], 2048)
        with self.assertRaises(ValueError):
            storage.set_policy(self.state, False, 2048, 7, stamp)
        for changes in (dict(free_mib=1023), dict(days=0), dict(enabled=1), dict(days=True)):
            with self.assertRaises(ValueError):
                self.enable(**changes)

    def test_caches_keep_referenced_and_recent_entries(self):
        shared = self.state / "ci-cache"
        exports = self.project / artifact_cache.CACHE
        for folder in (shared, exports):
            folder.mkdir(mode=0o700)
            for digit in "abc":
                (folder / (digit * 64)).write_bytes(b"input")
                if digit != "c":
                    age(folder / (digit * 64))
        run = self.project / "runs" / ("e" * 24)
        run.mkdir(parents=True, mode=0o700)
        record(run, dict(id="e" * 24, state="success", dependencies={"compiler": "a" * 64}))
        self.enable()
        with self.low_space():
            self.assertGreater(storage.maintain(self.state), 0)
        self.assertEqual({path.name[0] for path in shared.iterdir()}, {"a", "c"})
        self.assertIn("c" * 64, {path.name for path in exports.iterdir()})
        self.assertNotIn("b" * 64, {path.name for path in exports.iterdir()})


class CITests(unittest.TestCase):
    setUp = test_ci_retention.Retention.setUp
    run_fixture = test_ci_retention.Retention.run_fixture
    save = test_ci_retention.Retention.save

    def apply(self, plan):
        return storage.reclaim(self.state, [item["id"] for item in plan["items"]], plan["days"],
                               plan["expires_at"], plan["token"])

    def test_ci_output_follows_the_saved_retention_policy(self):
        old, task = self.run_fixture(90)
        _, latest = self.run_fixture(60)
        self.assertEqual(storage.plan(self.state, 0)["items"], [])
        self.save()
        plan = storage.plan(self.state, 0)
        item, = plan["items"]
        expected = ci_retention.preview(self.engine, self.policy)
        self.assertEqual((item["kind"], item["bytes"]), ("ci", expected.estimated_bytes))
        with patch("kazeni.storage._free", return_value=0):
            storage.set_policy(self.state, True, 2048, 1, storage.status(self.state)["policy"]["stamp"])
            self.assertEqual(storage.maintain(self.state), 0)
        self.assertEqual(self.apply(plan), dict(removed=1, bytes=expected.estimated_bytes, skipped=[]))
        self.assertFalse((task / "artifact-0.bin").exists())
        self.assertTrue((latest / "artifact-0.bin").exists() and (task / "desktop.png").exists())
        self.assertTrue((old / "status.json").exists() and (task / "status.json").exists())

    def test_a_new_run_or_policy_invalidates_the_reviewed_output(self):
        _, task = self.run_fixture(90)
        self.run_fixture(60)
        self.save()
        plan = storage.plan(self.state, 0)
        self.run_fixture(50)
        self.assertEqual(self.apply(plan)["removed"], 0)
        plan = storage.plan(self.state, 0)
        self.save(ci_retention.Policy())
        self.assertEqual(self.apply(plan)["removed"], 0)
        self.assertTrue((task / "artifact-0.bin").exists())


class InventoryTests(Storage):
    def test_totals_match_allocated_blocks(self):
        self.closed(vm=True, partial=True)
        self.closed(vm=True, state="suspended")
        (self.state / "ci-cache").mkdir(mode=0o700)
        (self.state / "ci-cache" / ("d" * 64)).write_bytes(b"input")
        (self.state / "worktrees" / self.project.name / "trees").mkdir(parents=True)
        (self.state / "worktrees" / self.project.name / "trees" / "file.txt").write_text("checkout")
        report = storage.status(self.state, self.repo)
        blocks = sum(path.lstat().st_blocks * 512 for path in (self.state, *self.state.rglob("*")))
        self.assertEqual(report["bytes"], blocks)
        self.assertEqual(sum(report["categories"].values()), blocks)
        self.assertEqual(sum(row["bytes"] for row in report["projects"]), blocks)
        self.assertEqual(storage.totals(self.state), report["categories"])
        self.assertTrue(all(report["categories"][name] for name in ("vm", "active", "cache", "worktrees", "screenshots")))
        row = next(row for row in report["projects"] if row["project"] == self.project.name)
        self.assertEqual(row["path"], str(self.repo))

    def test_images_are_listed_and_never_part_of_a_plan(self):
        out = self.root / "source" / "out"
        out.mkdir(parents=True)
        (out / "kazeni.iso").write_bytes(b"i" * 5000)
        (out / "notes.txt").write_text("other")
        (out / "linked.iso").symlink_to(out / "kazeni.iso")
        before = tree(out)
        report = storage.images(self.root / "source")
        self.assertEqual([Path(row["path"]).name for row in report["images"]], ["kazeni.iso"])
        self.assertEqual(report["bytes"], (out / "kazeni.iso").stat().st_blocks * 512)
        self.assertEqual(storage.images(self.root), dict(images=[], bytes=0))
        self.assertEqual(self.plan(0)["items"], [])
        self.assertEqual(tree(out), before)


class InterfaceTests(Storage):
    server = test_studio_ops.Operations.server
    http = test_studio_ops.Operations.http

    def kazeni(self, *args, data=None):
        command = [sys.executable, "-m", "kazeni", "storage", "--state-dir", self.state, *args]
        return subprocess.run(command, input=data, capture_output=True, text=True, timeout=30)

    def test_command_line_round_trip(self):
        task = self.closed(vm=True)
        shown = json.loads(self.kazeni("status").stdout)
        self.assertGreater(shown["categories"]["vm"], 0)
        plan = self.kazeni("plan").stdout
        self.assertTrue((task / "vm").exists())
        self.assertNotEqual(self.kazeni("reclaim", "--file", "-", data="{}").returncode, 0)
        self.assertEqual(json.loads(self.kazeni("reclaim", "--file", "-", data=plan).stdout)["removed"], 2)
        self.assertFalse((task / "vm").exists())
        self.assertFalse(json.loads(self.kazeni("policy").stdout)["enabled"])
        self.assertFalse((self.state / storage.SETTINGS).exists())
        changed = json.loads(self.kazeni("policy", "--enable", "--days", "9").stdout)
        self.assertEqual((changed["enabled"], changed["days"], changed["free_mib"]), (True, 9, 10240))
        self.assertFalse(json.loads(self.kazeni("policy", "--disable").stdout)["enabled"])

    def test_registry_gates_and_http(self):
        task = self.closed(vm=True)
        self.api = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)
        operations = ("connect_storage", "connect_plan_reclaim", "connect_reclaim", "connect_storage_policy")
        plan = studio_ops.call(self.mission, "connect_plan_reclaim", {}, allow_admin=True, allow_private=True)
        reclaim = dict(items=[item["id"] for item in plan["items"]], days=plan["days"],
                       expires_at=plan["expires_at"], reviewed=plan["token"])
        policy = dict(enabled=True, free_mib=2048, days=7, stamp="0" * 64)
        for name, args in zip(operations, ({}, {}, reclaim, policy)):
            for flags in (dict(allow_private=True, allow_write=True), dict(allow_admin=True, allow_write=True)):
                with self.subTest(name, **flags), self.assertRaises(PermissionError):
                    studio_ops.call(self.mission, name, args, **flags)
        for name, args in ((operations[2], reclaim), (operations[3], policy)):
            with self.assertRaises(PermissionError):
                studio_ops.call(self.mission, name, args, allow_admin=True, allow_private=True)
        self.assertTrue((task / "vm").exists())
        with self.server():
            shown = self.http("connect_storage")
            self.assertFalse(shown["policy"]["enabled"])
            plan = self.http("connect_plan_reclaim", days=30)
            reclaim.update(items=[item["id"] for item in plan["items"]], expires_at=plan["expires_at"],
                           reviewed=plan["token"])
            self.assertEqual(self.http("connect_reclaim", **reclaim)["removed"], 2)
            policy["stamp"] = shown["policy"]["stamp"]
            self.assertTrue(self.http("connect_storage_policy", **policy)["enabled"])
        self.assertFalse((task / "vm").exists())
