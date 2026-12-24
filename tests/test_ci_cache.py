"""Shared CI caches: keys from committed files, trust, a bounded private store and the guest's archives."""
import importlib.util
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import (ci, ci_api, ci_cache, ci_cache_keys as keys, ci_cache_linux,
                    ci_cache_windows, ci_cli, ci_disks, ci_guest, storage, windows, worker, workflow)
from kazeni.controller import acquire, record
from test_ci import Project

FLOW = """version: 1
name: Cached
triggers: [manual, push, pull_request]
jobs:
  build:
    runs_on: linux-x64
    cache:
      - key: "npm-${{ hashFiles('**/lock.json') }}"
        restore_keys: ["npm-"]
        paths: [node_modules, ~/.npm]
    steps:
      - run: make
"""
PUSH = dict(event="push")
PULL = dict(event="pull_request")


def tree(**files):
    return keys.Tree({name.replace("__", "/"): value for name, value in files.items()})


class Keys(unittest.TestCase):
    FILES = {name: hashlib.sha1(name.encode()).hexdigest() for name in (
        "lock.json", "a/lock.json", "a/b/lock.json", "a/b/other.json", "src/x.py", "src/.hidden/y.py", "Upper.TXT")}

    def matched(self, *patterns, platform="linux-x64"):
        found = keys.Tree(self.FILES)
        fold = platform == "windows-x64"
        return {found.files[index][0] for text in patterns for index in found._select(text, fold)}

    def test_patterns_follow_github(self):
        for patterns, expected in (
                (["lock.json"], {"lock.json"}), (["*/lock.json"], {"a/lock.json"}),
                (["**/lock.json"], {"lock.json", "a/lock.json", "a/b/lock.json"}),
                (["a/**/lock.json"], {"a/lock.json", "a/b/lock.json"}),
                (["a/**"], {"a/lock.json", "a/b/lock.json", "a/b/other.json"}),
                (["src"], {"src/x.py", "src/.hidden/y.py"}), (["src/?.py"], {"src/x.py"}),
                (["*.json", "src/*.py"], {"lock.json", "src/x.py"}), (["a*b"], set()), (["lock.json/**"], set()),
                (["**"], set(self.FILES)), (["**/**/y.py"], {"src/.hidden/y.py"}), (["upper.txt"], set())):
            with self.subTest(patterns):
                self.assertEqual(self.matched(*patterns), expected)
        self.assertEqual(self.matched("upper.txt", platform="windows-x64"), {"Upper.TXT"})

    def test_hash_depends_on_contents_and_is_empty_without_a_match(self):
        first = tree(a="1" * 40, b="2" * 40)
        value = first.hash_files(["*"], "linux-x64")
        self.assertRegex(value, "[0-9a-f]{64}")
        self.assertEqual(value, tree(a="1" * 40, b="2" * 40).hash_files(["a", "b", "a"], "linux-x64"))
        self.assertNotEqual(value, tree(a="1" * 40, b="3" * 40).hash_files(["*"], "linux-x64"))
        self.assertEqual(first.hash_files(["missing"], "linux-x64"), "")

    def test_hostile_patterns_are_bounded(self):
        started = time.monotonic()
        names = keys.Tree({"a" * 250 + str(index): "0" * 40 for index in range(200)})
        self.assertEqual(names.hash_files(["*a" * 120 + "*b"], "linux-x64"), "")
        deep = keys.Tree({"/".join(["a"] * 100) + f"/{index}": "0" * 40 for index in range(100)})
        self.assertEqual(deep.hash_files(["/".join(["**", "a"] * 60) + "/b"], "linux-x64"), "")
        self.assertLess(time.monotonic() - started, 10)
        with patch.object(keys, "MAX_SECONDS", 0), self.assertRaises(keys.Unresolved):
            names.hash_files(["*b"], "linux-x64")
        with patch.object(keys, "MAX_STEPS", 100), self.assertRaises(keys.Unresolved):
            keys.Tree({str(index): "0" * 40 for index in range(200)}).hash_files(["*"], "linux-x64")


class Runs(Project):
    def setUp(self):
        super().setUp()
        self.workflow.write_text(FLOW)
        (self.repo / "lock.json").write_text("one")
        self.commit = self.save_commit("Cached")
        self.contents, self.broken = b"cached bytes", None
        # The result must not depend on the free space of this computer.
        self.enterContext(patch.object(ci_cache.shutil, "disk_usage", return_value=Mock(free=ci_disks.SCRATCH + 2 * ci_cache.KEEP_FREE)))

    def save_commit(self, message="Change", **files):
        for name, content in files.items():
            (self.repo / name.replace("_", ".")).write_text(content)
        self.git("add", ".")
        self.git("commit", "-qm", message, "--allow-empty")
        return ci.revision(self.repo, "HEAD")

    def run_job(self, ref="HEAD", *, outcome="success", archive=None, **options):
        """Run the workflow with a fake guest that saves through the real store."""
        manifest = ci.plan(self.repo, ref)
        self.task, working = None, []

        def start(commit, slot, *, task_id, expires_at, ci, restore=None):
            task = self.task = self.owner.tasks / task_id
            (task / "vm").mkdir(parents=True, mode=0o700)
            task.chmod(0o700)
            lock = (task / "owner").open("xb")
            self.assertTrue(acquire(lock))
            data = dict(id=task_id, mode="ci", ci_run=ci["run"], ci_job=ci["job"], state="running", commit=commit,
                        platform=ci["spec"]["runs_on"], cache=ci.get("cache"), steps=[], artifacts=[])
            record(task, data)
            (task / "job.json").write_text(json.dumps(ci["spec"]))
            working.append((lock, task, data))

        def work(_seconds):
            """The guest works after its launch, while the coordinator waits."""
            for lock, task, data in working:
                with lock:
                    self.disks = [disk for disk in ci_disks.prepare(task, data) if disk.name != "scratch"]
                    self.finish(task, data, "failed" if data["ci_job"] == self.broken else outcome, archive)
            working.clear()

        internal = {"patch", "origin", "previous_run"} & options.keys()
        with (patch.object(self.owner, "prepare", side_effect=lambda ref, image: ref),
              patch.object(self.owner, "_start", side_effect=start), patch.object(ci.time, "sleep", side_effect=work)):
            run = (self.engine._run if internal else self.engine.run)(manifest, **options)
        self.assertEqual(run["state"], "success" if outcome == "success" and not self.broken else "failed", run)
        return run, run["jobs"]["build"]["cache"][0]

    def write(self, task):
        def archive(index, item, offset, limit):
            with (task / "vm/disks/save.raw").open("r+b") as disk:
                disk.seek(offset)
                disk.write(self.contents)
            return len(self.contents), hashlib.sha256(self.contents).hexdigest()
        return archive

    def finish(self, task, data, outcome, archive):
        ci_cache.restore(task, data, lambda index, item: None)
        if outcome == "success":
            ci_cache.save(task, data, lambda: None, archive or self.write(task))
        shutil.rmtree(task / "vm")
        record(task, data, state="closed", outcome=outcome, cleanup="complete", closed_at=time.time())

    def entries(self):
        return ci_cache.listing(self.owner)["entries"]


class Flow(Runs):
    def test_miss_save_exact_hit_and_changed_lock_file(self):
        first, cache = self.run_job()
        self.assertEqual((cache["hit"], cache["save"], cache["saved_bytes"]), ("none", "saved", len(self.contents)))
        self.assertEqual([disk.name for disk in self.disks], ["save"])
        entry = self.entries()[0]
        self.assertEqual((entry["key"], entry["commit"], entry["in_use"]), (cache["key"], self.commit, False))
        path = self.owner.tasks / ci_cache.STORE / entry["id"]
        self.assertEqual({file.name: file.stat().st_mode & 0o777 for file in path.iterdir()},
                         {"data": 0o600, "entry.json": 0o600})
        second, cache = self.run_job()
        self.assertEqual((cache["hit"], cache["save"]), ("exact", "unchanged"))
        self.assertEqual([(disk.name, disk.writable) for disk in self.disks], [("cache-0", False)])
        self.save_commit(lock_json="two")
        third, changed = self.run_job()
        self.assertEqual((changed["hit"], changed["entry"]["key"], changed["save"]), ("prefix", cache["key"], "saved"))
        self.assertNotEqual(changed["key"], cache["key"])
        text = "\n".join(self.engine.logs(third["id"]))
        self.assertIn(f"Cache {changed['key']}: restored from {cache['key']}", text)
        self.assertIn("saved a new entry", text)
        self.assertEqual(ci_cli.summary(second)["caches"]["build"], [dict(key=cache["key"], restored=cache["key"],
                                                                         save="unchanged")])

    def test_working_tree_and_unmatched_pattern(self):
        _, cache = self.run_job()
        (self.repo / "lock.json").write_text("uncommitted")
        self.assertEqual(self.run_job()[1]["key"], cache["key"])
        self.workflow.write_text(FLOW.replace("npm-${{ hashFiles('**/lock.json') }}", "${{ hashFiles('missing') }}"))
        self.save_commit()
        _, cache = self.run_job()
        self.assertEqual((cache["key"], cache["hit"], cache["save"]), ("", "none", "skipped"))
        self.assertIn("matched no committed file", cache["message"])

    def test_platform_and_paths_are_part_of_the_identity(self):
        self.run_job()
        self.workflow.write_text(FLOW.replace("[node_modules, ~/.npm]", "[node_modules]"))
        self.save_commit()
        self.assertEqual(self.run_job()[1]["hit"], "none")
        manifest = ci.plan(self.repo)
        manifest["workflow"]["jobs"]["build"]["runs_on"] = "windows-x64"
        items = ci_cache.requests(self.owner, manifest, manifest["workflow"]["jobs"])
        run = dict(manifest, id="1", cache=dict(save=True), jobs=dict(build=dict(cache=items["build"])))
        with ci_cache.selected(self.owner, run, "build") as chosen:
            self.assertEqual(chosen[0]["hit"], "none")

    def test_newest_matching_entry_wins(self):
        self.run_job()
        self.save_commit(lock_json="two")
        newer = self.run_job()[1]["key"]
        self.save_commit(lock_json="three")
        self.assertEqual(self.run_job(event=dict(PULL, commit=ci.revision(self.repo, "HEAD")))[1]["entry"]["key"], newer)

    def test_failed_job_and_failed_save(self):
        _, cache = self.run_job(outcome="failed")
        self.assertEqual((cache["save"], self.entries()), ("skipped", []))
        self.assertIn("Only a successful job", cache["message"])
        for error in (ci_cache.Failed("The new entry is larger than 1024 MiB"), RuntimeError("VM exited early"),
                      worker.Stopped("expired")):
            _, cache = self.run_job(archive=Mock(side_effect=error))
            self.assertEqual((cache["save"], self.entries()), ("failed", []))
            self.assertTrue(cache["message"])
        with self.assertRaises(worker.Stopped):
            self.run_job(archive=Mock(side_effect=worker.Stopped("cancelled")))

    def test_retry_of_failed_jobs_uses_what_the_others_saved(self):
        self.workflow.write_text(FLOW + FLOW.partition("jobs:\n")[2].replace("build:", "first:"))
        self.save_commit()
        self.broken = "build"
        run, cache = self.run_job()
        self.assertEqual((cache["save"], run["jobs"]["first"]["cache"][0]["save"]), ("skipped", "saved"))
        self.broken = None
        retry, cache = self.run_job(retry_of=run["id"], failed_only=True)
        self.assertEqual(retry["jobs"]["first"]["reused_from"], run["id"])
        self.assertEqual((cache["hit"], cache["save"], len(self.entries())), ("exact", "unchanged", 1))

    def test_guest_reports_are_checked(self):
        good = hashlib.sha256(self.contents).hexdigest()
        for size, digest in ((len(self.contents), "0" * 64), (0, good), (-1, good), (True, good), ("1", good),
                             (ci_cache.MAX_ENTRY + 1, good), (len(self.contents), None), (len(self.contents) + 1, good)):
            def archive(index, item, offset, limit):
                self.write(self.task)(index, item, offset, limit)
                return size, digest
            with self.subTest((size, digest)):
                self.assertEqual(self.run_job(archive=archive)[1]["save"], "failed")
                self.assertEqual(self.entries(), [])

    def test_the_sandbox_of_a_guest_cannot_redirect_a_save(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "entry.json").write_text("mine")

        def archive(index, item, offset, limit):
            result = self.write(self.task)(index, item, offset, limit)
            (self.task / "vm/cache-0").symlink_to(outside)
            return result
        self.assertEqual(self.run_job(archive=archive)[1]["save"], "saved")

        link = self.owner.tasks / ci_cache.STORE / ("f" * 64)
        link.symlink_to(outside)
        ci_cache._delete(link)
        self.assertFalse(link.is_symlink())
        self.assertEqual((outside / "entry.json").read_text(), "mine")
        task = self.root / "task"
        (task / "vm/disks").mkdir(parents=True)
        os.mkfifo(ci_cache.save_disk(task))
        with self.assertRaises(OSError):
            ci_cache.open_save_disk(task)

    def test_failed_restore_is_a_miss_and_keeps_the_entry(self):
        self.run_job()
        with patch.object(ci_cache, "restore", side_effect=lambda task, data, extract: real(
                task, data, Mock(side_effect=ci_cache.Failed("The archive does not match its digest")))):
            _, cache = self.run_job()
        self.assertEqual(cache["hit"], "none")
        self.assertIn("does not match", ci_cache.describe(cache))
        self.assertEqual(len(self.entries()), 1)  # An untrusted guest must not be able to delete it.

    def test_damaged_entry_is_removed_and_saved_again(self):
        self.run_job()
        data = self.owner.tasks / ci_cache.STORE / self.entries()[0]["id"] / "data"
        raw = bytearray(data.read_bytes())
        raw[ci_cache.HEADER] ^= 1
        data.write_bytes(raw)
        _, cache = self.run_job()
        self.assertEqual((cache["hit"], cache["save"]), ("none", "saved"))
        self.assertIn("damaged", cache["message"])
        self.assertEqual(self.run_job()[1]["hit"], "exact")

    def test_unusable_store_never_blocks_a_job(self):
        store = self.owner.tasks / ci_cache.STORE
        store.symlink_to(self.root)
        _, cache = self.run_job()
        self.assertEqual((cache["hit"], cache["save"]), ("none", "skipped"))
        self.assertIn("unavailable", cache["message"])


real = ci_cache.restore


class Trust(Runs):
    def test_only_manual_and_push_runs_save(self):
        saved = dict(save=True)
        self.assertEqual(ci_cache.policy(None, None), saved)
        self.assertEqual(ci_cache.policy(PUSH, None), saved)
        peer, plain = dict(kind="peer", dispatch="1"), dict(event=None)
        for event, origin, previous in (
                (PULL, None, None), (dict(event="other"), None, None), (None, peer, None),
                (None, dict(kind="objective"), None), (None, dict(kind="repair-verification"), None),
                (None, dict(kind="new"), None), (PUSH, peer, None), (None, None, dict(plain, origin=peer)),
                (None, None, dict(event=PULL)), (None, None, dict(plain, cache=dict(save=False, reason="No")))):
            with self.subTest((event, origin, previous)):
                result = ci_cache.policy(event, origin, previous)
                self.assertFalse(result["save"])
                self.assertTrue(result["reason"])
        self.assertEqual(ci_cache.policy(PUSH, None, dict(event=PUSH, cache=saved)), saved)

    def test_untrusted_runs_restore_and_never_save(self):
        self.run_job()
        self.save_commit(lock_json="two")
        event = dict(PULL, commit=ci.revision(self.repo, "HEAD"))
        run, cache = self.run_job(event=event)
        self.assertEqual((cache["hit"], cache["save"]), ("prefix", "skipped"))
        self.assertIn("Only manual runs", cache["message"])
        self.assertEqual([disk.name for disk in self.disks], ["cache-0"])  # The guest gets nothing to write to.
        for options in (dict(origin=dict(kind="peer", dispatch="1")), dict(retry_of=run["id"], event=event),
                        dict(retry_of=run["id"])):
            self.assertEqual(self.run_job(**options)[1]["save"], "skipped")
        self.assertEqual(len(self.entries()), 1)

    def test_retry_of_a_retry_stays_untrusted_without_a_cached_job(self):
        run = dict(id="1", event=None, origin=dict(kind="peer"))
        retry = dict(id="2", event=None, cache=ci_cache.policy(None, None, run))
        self.assertFalse(ci_cache.policy(None, None, retry)["save"])

    def test_unmerged_commit_cannot_poison_other_branches(self):
        base = self.commit
        self.git("checkout", "-qb", "feature")
        self.contents = b"poison"
        self.save_commit("Feature")
        _, own = self.run_job()
        self.assertEqual(own["save"], "saved")
        self.assertEqual(self.run_job()[1]["hit"], "exact")  # The branch may use its own entry.
        self.git("checkout", "-q", "--detach", base)
        main = self.save_commit("Main")
        self.assertEqual([self.run_job(ref)[1]["hit"] for ref in (base, main)], ["none", "exact"])
        self.assertEqual(self.entries()[0]["commit"], base)
        self.git("merge", "-q", "--no-edit", "feature")
        self.assertEqual(self.run_job(event=dict(PULL, commit=ci.revision(self.repo, "HEAD")))[1]["hit"], "exact")

    def test_patch_check_uses_the_patched_key_and_never_saves(self):
        self.run_job()
        diff = ("diff --git a/lock.json b/lock.json\n--- a/lock.json\n+++ b/lock.json\n@@ -1 +1 @@\n-one\n"
                "\\ No newline at end of file\n+two\n\\ No newline at end of file\n").encode()
        origin = dict(kind="objective", task_id="1" * 24, patch_sha256=hashlib.sha256(diff).hexdigest())
        _, cache = self.run_job(patch=diff, origin=origin)
        self.assertEqual((cache["hit"], cache["save"]), ("prefix", "skipped"))
        self.assertIn("checks a patch", cache["message"])
        self.save_commit(lock_json="two")
        self.assertEqual(self.run_job()[1]["key"], cache["key"])  # A commit of the patch has the same key.
        _, cache = self.run_job(patch=b"not a patch", origin=origin)
        self.assertIsNone(cache["key"])
        self.assertIn("patch", cache["message"])


class Store(Runs):
    def fill(self, count):
        ids = []
        for number in range(count):
            self.save_commit(lock_json=f"version {number}")
            self.run_job()
            ids.append(max(self.entries(), key=lambda entry: entry["created_at"])["id"])
        for number, name in enumerate(ids, 1):
            os.utime(self.owner.tasks / ci_cache.STORE / name, (number, number))
        return ids

    def lease(self, name):
        task = self.owner.tasks / ("d" * 24)
        task.mkdir(exist_ok=True)
        record(task, dict(state="queued", cache=[dict(entry=dict(id=name))]))
        return task

    def test_least_recently_used_entry_goes_first_unless_a_job_needs_it(self):
        ids = self.fill(3)
        self.lease(ids[0])
        self.save_commit(lock_json="new")
        with patch.object(ci_cache, "MAX_BYTES", 3 * len(self.contents)):
            _, cache = self.run_job(event=dict(PUSH, commit=ci.revision(self.repo, "HEAD")))
        left = {entry["id"] for entry in self.entries()}
        self.assertEqual((cache["save"], len(left)), ("saved", 3))
        self.assertIn(ids[0], left)
        self.assertNotIn(ids[1], left)
        self.save_commit(lock_json="newest")
        with patch.object(ci_cache, "MAX_ENTRIES", 3):
            self.run_job()
        self.assertEqual(len(self.entries()), 3)

    def test_leased_entries_block_a_save_instead_of_being_evicted(self):
        ids = self.fill(1)
        self.lease(ids[0])
        self.workflow.write_text(FLOW.replace("[node_modules, ~/.npm]", "[other]"))
        self.save_commit()
        with patch.object(ci_cache, "MAX_BYTES", len(self.contents)):
            _, cache = self.run_job()
        self.assertEqual(cache["save"], "failed")
        self.assertIn("Running jobs", cache["message"])
        self.assertEqual([entry["id"] for entry in self.entries()], ids)

    def test_low_disk_space_skips_the_save_disk_and_the_store(self):
        with patch.object(ci_cache.shutil, "disk_usage", return_value=Mock(free=ci_disks.SCRATCH + ci_cache.KEEP_FREE)):
            _, cache = self.run_job()
            self.assertEqual((cache["save"], self.disks), ("skipped", []))
            self.assertIn("free disk space", cache["message"])
        self.fill(2)
        folder = self.owner.tasks / "folder"
        folder.mkdir()
        with patch.object(ci_cache.shutil, "disk_usage", return_value=Mock(free=0)), self.assertRaises(ci_cache.Failed):
            ci_cache._store(self.owner.tasks, folder, "f" * 64, 1)
        self.assertEqual(len(self.entries()), 2)  # Nothing is evicted when that would not be enough.

    def test_interrupted_removal_is_not_an_entry_and_is_finished_later(self):
        ids = self.fill(2)
        (self.owner.tasks / ci_cache.STORE / ids[0] / "entry.json").unlink()
        self.assertEqual([entry["id"] for entry in self.entries()], ids[1:])
        self.save_commit(lock_json="next")
        self.run_job()
        self.assertFalse((self.owner.tasks / ci_cache.STORE / ids[0]).exists())

    def test_owner_commands_and_read_only_interfaces(self):
        ids = self.fill(3)
        self.lease(ids[0])
        listing = ci_cache.listing(self.owner)
        self.assertEqual([entry["id"] for entry in listing["entries"]], ids[::-1])
        self.assertEqual(listing["bytes"], 3 * len(self.contents))
        self.assertEqual(ci_cache.show(self.owner, ids[1][:12])["id"], ids[1])
        for name in ("", "zz", "0" * 64, "../" + ids[1]):
            with self.assertRaises(ValueError):
                ci_cache.show(self.owner, name)
        with self.assertRaisesRegex(ValueError, "running job"):
            ci_cache.remove(self.owner, ids[0])
        self.assertEqual(ci_cache.remove(self.owner, ids[1])["removed_entries"], 1)
        with ci_api.Service(self.engine) as service:
            answer = service.call("caches", {})
            self.assertEqual([entry["id"] for entry in answer["entries"]], [ids[2], ids[0]])
            self.assertNotIn(str(self.root), json.dumps(answer))
        self.assertNotIn("caches", ci_api.MUTATIONS)
        output = io.StringIO()
        args = Mock(ci_action="caches", caches_action="clear", repo=self.repo, state_dir=self.owner.tasks.parent,
                    image=self.image)
        with contextlib.redirect_stdout(output):
            self.assertEqual(ci_cli.main(args), 0)
        self.assertEqual(json.loads(output.getvalue()), dict(removed_entries=1, removed_bytes=len(self.contents), in_use=1))

    def test_storage_counts_and_cleans_unused_entries(self):
        ids = self.fill(3)  # All last used in 1970.
        self.lease(ids[0])
        used = self.owner.tasks / ci_cache.STORE / ids[1]
        os.utime(used)
        state = self.owner.tasks.parent
        self.assertGreater(storage.totals(state)["cache"], 0)
        names = [item["name"] for item in storage.plan(state, 30)["items"] if item["kind"] == "cache"]
        self.assertEqual(names, [f"{ci_cache.STORE}/{ids[2]}"])
        current = storage.status(state)["policy"]
        storage.set_policy(state, True, 10240, 7, current["stamp"])
        with patch.object(storage, "_free", return_value=0):
            storage.maintain(state)
        self.assertEqual({entry["id"] for entry in self.entries()}, set(ids[:2]))


class Archives(unittest.TestCase):
    """The Linux guest's helper, with ordinary files in place of disks."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.device = self.root / "device"
        self.device.touch()
        self.home, self.checkout = self.root / "home", self.root / "checkout"
        self.reset()

    def reset(self):
        for path in (self.home, self.checkout):
            if path.exists():
                subprocess.run(["chmod", "-R", "u+rwX", path], check=True)
                shutil.rmtree(path)
            path.mkdir()

    def call(self, action, *paths, **fields):
        spec = dict(action=action, index=0, paths=paths, device=str(self.device), offset=4096, **fields)
        (self.root / "spec.json").write_text(json.dumps(spec))
        result = subprocess.run(["python3", "-I", ci_cache_linux.HELPER, self.root / "spec.json"], cwd=self.checkout,
                                env=dict(os.environ, HOME=str(self.home)), capture_output=True, check=True, timeout=60)
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def save(self, *paths, limit=2 ** 30):
        return self.call("save", *paths, limit=limit)

    def restore(self, saved, *paths):
        return self.call("restore", *paths, size=saved["size"], sha256=saved["sha256"])

    def test_round_trip_keeps_links_modes_times_and_long_paths(self):
        module = self.checkout / "node_modules"
        long = module / "/".join(["d" * 120] * 4)
        long.mkdir(parents=True)
        (long / ("f" * 200)).write_bytes(b"long")
        (module / "tool").write_text("#!/bin/sh\n")
        (module / "tool").chmod(0o755)
        os.utime(module / "tool", (1000, 1000.5))
        (module / "relative").symlink_to("tool")
        (module / "absolute").symlink_to("/usr/bin/python3")
        os.link(module / "tool", module / "zz-hard")
        (module / "empty").mkdir()
        (module / "locked").mkdir()
        (module / "locked/file").write_text("read-only")
        (module / "locked/file").chmod(0o444)
        (module / "locked").chmod(0o555)
        os.mkfifo(module / "pipe")
        (self.home / "one file").write_text("home")
        paths = ("node_modules", "~/one file", "missing")
        saved = self.save(*paths)
        self.assertEqual(saved["files"], 7)
        self.reset()
        self.assertEqual(self.restore(saved, *paths)["kept"], 0)
        self.assertEqual((long / ("f" * 200)).read_bytes(), b"long")
        self.assertEqual(((module / "tool").stat().st_mode & 0o777, (module / "tool").stat().st_mtime), (0o755, 1000.5))
        self.assertEqual([os.readlink(module / name) for name in ("relative", "absolute")], ["tool", "/usr/bin/python3"])
        self.assertTrue((module / "tool").samefile(module / "zz-hard"))
        self.assertEqual((module / "locked").stat().st_mode & 0o777, 0o555)
        self.assertTrue((module / "empty").is_dir())
        self.assertFalse((module / "pipe").exists())
        self.assertEqual((self.home / "one file").read_text(), "home")
        self.assertEqual(sorted(os.listdir(self.checkout)), ["node_modules"])

    def test_existing_files_win_and_nothing_follows_a_link(self):
        (self.checkout / "vendor/deep").mkdir(parents=True)
        (self.checkout / "vendor/tracked").write_text("cached")
        (self.checkout / "vendor/deep/new").write_text("cached")
        saved = self.save("vendor")
        self.reset()
        (self.checkout / "vendor").mkdir()
        (self.checkout / "vendor/tracked").write_text("committed")
        (self.checkout / "vendor/deep").symlink_to(self.home)
        self.assertEqual(self.restore(saved, "vendor")["kept"], 2)
        self.assertEqual((self.checkout / "vendor/tracked").read_text(), "committed")
        self.assertEqual(os.listdir(self.home), [])
        shutil.rmtree(self.checkout / "vendor")
        (self.checkout / "vendor").symlink_to(self.home)
        self.assertIn("follows a link", self.restore(saved, "vendor")["error"])
        self.assertIn("follows a link", self.save("vendor")["error"])
        self.assertEqual(os.listdir(self.home), [])

    def test_a_home_directory_may_be_on_another_disk(self):
        other = self.root / "scratch"
        other.mkdir()
        (self.home / ".cache").symlink_to(other)
        (other / "tool").mkdir()
        (other / "tool/file").write_text("x")
        saved = self.save("~/.cache/tool")
        shutil.rmtree(other / "tool")
        self.restore(saved, "~/.cache/tool")
        self.assertEqual((other / "tool/file").read_text(), "x")

    def test_oversized_and_missing_paths_are_not_saved(self):
        self.assertEqual(self.save("missing")["error"], "None of the paths exist")
        (self.checkout / "big").write_bytes(os.urandom(3 * 2 ** 20))
        self.assertIn("larger than 2 MiB", self.save("big", limit=2 * 2 ** 20)["error"])

    def test_hostile_and_damaged_archives_change_nothing(self):
        def archive(*members):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w") as target:
                for name, kind, link in members:
                    info = tarfile.TarInfo(name)
                    info.type, info.linkname, info.size = kind, link, 4 if kind == tarfile.REGTYPE else 0
                    target.addfile(info, io.BytesIO(b"evil") if info.size else None)
            return stream.getvalue()

        link, file, folder, hard = tarfile.SYMTYPE, tarfile.REGTYPE, tarfile.DIRTYPE, tarfile.LNKTYPE
        root = ("0", folder, "")
        cases = {
            "parent": archive(root, ("0/../../escape", file, "")), "absolute": archive(("/tmp/escape", file, "")),
            "through link": archive(root, ("0/a", link, str(self.home)), ("0/a/escape", file, "")),
            "root link": archive(("0", link, str(self.home)), ("0/escape", file, "")),
            "other path": archive(("1", file, "")), "device": archive(root, ("0/null", tarfile.CHRTYPE, "")),
            "hard link": archive(root, ("0/a", hard, "../../spec.json")), "text": b"not a tar" * 200,
            "cut": archive(root, ("0/a", file, ""))[:1026]}
        for name, raw in cases.items():
            with self.subTest(name):
                self.device.write_bytes(bytes(4096) + raw)
                saved = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
                self.assertIn("error", self.restore(saved, "target"))
                self.assertEqual((os.listdir(self.home), os.listdir(self.checkout)), ([], []))
        raw = archive(root, ("0/a", file, ""))
        self.device.write_bytes(bytes(4096) + raw)
        self.assertIn("error", self.restore(dict(size=len(raw), sha256="0" * 64), "target"))
        self.assertEqual(os.listdir(self.checkout), [])
        # A link itself is data. It is created but never used to place another file.
        raw = archive(("0", link, str(self.home)))
        self.device.write_bytes(bytes(4096) + raw)
        self.restore(dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest()), "target")
        self.assertEqual((os.readlink(self.checkout / "target"), os.listdir(self.home)), (str(self.home), []))


class Transports(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def session(self, *, running=False, device=None):
        """A guest shell on this computer, with a plain process in place of the user service."""
        def send(_op, command):
            if device and "request.json" in command and "base64 -d" in command:
                text = base64.b64decode(command.split("'")[1]).replace(b"/dev/kazeni-save", os.fsencode(device))
                command = command.replace(command.split("'")[1], base64.b64encode(text).decode())
            if command.startswith("/usr/bin/systemd-run"):
                command = "/usr/bin/bash" + command.partition("/usr/bin/bash")[2]
                if running:
                    command = "true"
            result = subprocess.run(["bash", "-c", command], cwd=self.root, capture_output=True, text=True, timeout=30)
            return dict(ok=True, exit_code=result.returncode, output=result.stdout)
        return Mock(send=send)

    def test_linux_request_runs_the_helper_and_reports_its_reason(self):
        (self.root / "folder").mkdir()
        (self.root / "folder/file").write_text("x" * 5000)
        device = self.root / "device"
        device.touch()
        spec = dict(action="save", index=0, paths=["folder"], device=str(device), offset=0, limit=2 ** 20)
        result = ci_cache_linux.run(self.session(), spec)
        self.assertEqual(result["sha256"], hashlib.sha256(device.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ci_cache.Failed, "None of the paths exist"):
            ci_cache_linux.run(self.session(), dict(spec, paths=["missing"]))
        with self.assertRaisesRegex(ci_cache.Failed, "FileNotFoundError"):
            ci_cache_linux.run(self.session(), dict(spec, device="/dev/kazeni-missing"))

    def test_large_artifact_leaves_over_the_disk_and_falls_back_to_the_channel(self):
        content = os.urandom(ci_guest.BULK + 5000)
        (self.root / "dist").mkdir()
        (self.root / "dist/app").write_bytes(content)
        (self.root / "job.json").write_text(json.dumps(dict(artifacts=[1])))
        data = dict(platform="linux-x64")
        self.enterContext(patch.object(ci_disks.shutil, "disk_usage", return_value=Mock(free=32 * ci_disks.GIB)))
        for link, reads in ((True, 1), (False, len(content) // ci_guest.CHUNK + 1)):
            (self.root / "vm").mkdir(exist_ok=True)
            _, disk = ci_disks.prepare(self.root, data)
            self.assertEqual((disk.name, disk.path.stat().st_size), ("save", ci_cache.START + ci_guest.MAX_FILE))
            session = self.session(device=disk.path if link else self.root / "missing")
            with patch.object(ci_guest, "execute", wraps=ci_guest.execute) as execute:
                self.assertEqual(ci_guest.download(session, "dist/app", ci_guest.MAX_FILE,
                                                   ci_cache_linux.bulk(session, self.root)), content)
            self.assertEqual(sum(ci_guest.READER[:40] in call.args[1] for call in execute.call_args_list), reads)
        self.assertEqual(ci_disks.prepare(self.root, dict(platform="windows-x64")), [])
        self.assertIsNone(ci_cache_linux.bulk(session, self.root))

    def test_linux_request_has_a_time_limit(self):
        with patch.object(ci_cache, "LIMIT_SECONDS", 0), patch.object(ci_guest, "stop_step") as stop, \
                self.assertRaisesRegex(ci_cache.Failed, "minutes"):
            ci_cache_linux.run(self.session(running=True), dict(action="save"))
        stop.assert_called_once()

    def test_windows_request_and_replies(self):
        digest = "a" * 64
        for code, out, expected in ((0, f"KAZENI-CACHE 12 {digest}\r\n", (12, digest)),
                                    (3, "KAZENI-ERROR None of the paths exist\r\n", "None of the paths exist"),
                                    (0, "KAZENI-CACHE x\n", "invalid reply"), (0, "", "invalid reply")):
            files = {}
            with (self.subTest(out), patch.object(windows, "write_file", side_effect=lambda agent, path, chunks:
                                                  files.update({path: b"".join(chunks)})),
                  patch.object(windows, "start", return_value=7) as start,
                  patch.object(windows, "wait", return_value=(code, out.encode(), b""))):
                pattern = rb"(\d+) ([0-9a-f]{64})"
                if isinstance(expected, str):
                    with self.assertRaisesRegex(ci_cache.Failed, expected):
                        ci_cache_windows.run(None, None, "save", 0, dict(paths=["é $(x)"]), pattern)
                else:
                    match = ci_cache_windows.run(None, None, "save", 0, dict(paths=["é $(x)"]), pattern)
                    self.assertEqual((int(match[1]), match[2].decode()), expected)
                self.assertEqual(start.call_args.args[1], ["-File", "C:\\kazeni-ci\\cache.ps1", "save", "0"])
                self.assertEqual(json.loads(files["C:\\kazeni-ci\\in\\cache-0.json"])["paths"], ["é $(x)"])

    def test_windows_disks_use_a_driver_that_every_image_has(self):
        entry = self.root / "data"
        entry.write_bytes(bytes(8192))
        (self.root / "vm").mkdir()
        save = ci_disks.create(self.root / "vm", "save", 2 ** 20)
        args = ci_disks.nvme([ci_disks.Disk("cache-0", entry), save], str)
        self.assertIn("nvme,drive=ci-cache-0,serial=kazeni-cache-0", args)
        self.assertIn("nvme,drive=ci-save,serial=kazeni-save", args)
        self.assertIn("readonly=on", next(arg for arg in args if "id=ci-cache-0" in arg))
        self.assertEqual(ci_disks.nvme([], str), [])
        self.assertEqual(ci_disks.file_limit([save], 5), 2 ** 20)

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_editor_keeps_the_field_and_the_panel_describes_it(self):
        from kazeni import ci_panel, editor_store
        document = editor_store.load_document(FLOW)
        editor_store.rename_job(document, "build", "compile")
        plan = workflow.parse(editor_store.dump_document(document).encode())
        self.assertEqual(plan["jobs"]["compile"]["cache"], workflow.parse(FLOW.encode())["jobs"]["build"]["cache"])
        text = ci_panel.describe(dict(commit="1" * 40, workflow=plan))
        self.assertIn("Cache  npm-<hash of **/lock.json> → node_modules, ~/.npm", text)


if __name__ == "__main__":
    unittest.main()
