"""Checkpoint cleanup against temporary files and a simulated Btrfs filesystem."""
from contextlib import contextmanager, redirect_stdout
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import shutil
import tempfile
import unittest
from unittest.mock import patch

from test_recovery import load_command


recovery = load_command('kazeni-recovery')
UUID = '1c92f8e9-e64b-4980-a8a8-88d87b794083'
ESP = 'ABCD-1234'
OLD = 'kazeni-recovery-20261230T100000Z-00000001'
NEW = 'kazeni-recovery-20261231T100000Z-00000002'
INCOMPLETE = 'kazeni-recovery-20261231T110000Z-00000003'


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o022))
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.top = work / 'top'
        self.boot = work / 'boot'
        self.main = self.top / '@'
        self.main.joinpath(recovery.DB_LOCK.parent).mkdir(parents=True)
        self.entries = self.boot / 'loader/entries'
        self.entries.mkdir(parents=True)
        self.images = self.boot / 'kazeni-recovery'
        self.images.mkdir()
        self.state = self.boot / 'kazeni-recovery-actions'
        self.restart = work / 'restart'
        self.mounts = []
        self.default = 301
        self.commands = []
        self.machine = recovery.Machine(UUID, ESP, '@', 301, ())
        self.point(OLD, 302)
        self.point(NEW, 303)
        self.enterContext(patch.multiple(recovery, BOOT=self.boot, ROOT=self.main, RESTART=self.restart,
                                         ROOT_UID=os.geteuid(), mount_paths=lambda: iter(self.mounts),
                                         root_id=self.root_id, command=self.command))

    def point(self, name, identity):
        root = self.top / name
        etc = root / 'etc'
        etc.mkdir(parents=True)
        (root / 'identity').write_text(str(identity))
        (etc / 'kazeni-installed').write_text('0.59.0\n')
        (etc / 'fstab').write_text(
            f'UUID={UUID} / btrfs defaults 0 0\n'
            f'UUID={UUID} /home btrfs subvol=@home 0 0\n'
            f'UUID={ESP} /boot vfat umask=0077 0 2\n')
        local = root / 'var/lib/pacman/local'
        records = local / 'linux-1-1'
        records.mkdir(parents=True)
        (records / 'desc').write_text('%NAME%\nlinux\n')
        (records / 'files').write_text('%FILES%\nusr/lib/modules/1/vmlinuz\n')
        (local / 'kazeni-0.59.1-1').mkdir()
        for name_in_record in ('desc', 'files'):
            (local / 'kazeni-0.59.1-1' / name_in_record).write_text('record\n')
        (root / 'var/log').mkdir()
        kernel = root / 'usr/lib/modules/1'
        kernel.mkdir(parents=True)
        (kernel / 'vmlinuz').write_text('kernel')
        (kernel / 'modules.dep').touch()
        folder = self.images / name
        folder.mkdir()
        entry = recovery.Entry((f'root=UUID={UUID}', f'rootflags=subvol={name}'),
                               (('linux', 'vmlinuz-linux'), ('initrd', 'initramfs-linux.img')))
        (folder / 'vmlinuz-linux').write_text('kernel')
        (folder / 'initramfs-linux.img').write_text('usr/lib/modules/1/driver.ko')
        (self.entries / f'{name}.conf').write_text(entry.render('Recovery', f'kazeni-recovery/{name}/'))

    @staticmethod
    def root_id(path):
        record = path / 'identity'
        return int(record.read_text()) if record.exists() else None

    def command(self, *args):
        self.commands.append(args)
        match args:
            case ('btrfs', 'quota', 'status', _):
                return 'Enabled: no'
            case ('btrfs', 'subvolume', 'show', path):
                identity = self.root_id(path)
                return (f'{path.name}\nUUID: 00000000-0000-0000-0000-{identity:012d}\n'
                        f'Parent UUID: {UUID}\nSubvolume ID: {identity}\n')
            case ('btrfs', 'subvolume', 'list', '-o', _):
                return ''
            case ('btrfs', 'subvolume', 'get-default', _):
                return f'ID {self.default} gen 1 top level 5 path @'
            case ('btrfs', 'subvolume', 'delete', '--commit-after', '--subvolid', identity, top):
                root, = (path for path in top.iterdir() if self.root_id(path) == int(identity))
                shutil.rmtree(root)  # Simulate the kernel deleting the selected snapshot.
                return ''
            case ('btrfs', 'filesystem', 'sync', _):
                return ''
            case ('lsinitcpio', '-l', path):
                return path.read_text()
            case ('stat', '--format=%w', '--', path):
                # Linux filesystems can expose a creation time independent of mtime/ctime.
                return f'inode:{path.stat().st_ino}'
            case _:
                self.fail(f'Unexpected command {args}')

    def cleanup(self):
        return recovery.Cleanup(self.machine, self.top)

    def rows(self):
        return {row['id']: row for row in self.cleanup().inventory()[0]['checkpoints']}

    def remove(self, token):
        self.cleanup().remove(OLD, token)

    def test_exclusive_estimate_requires_consistent_full_accounting(self):
        status = 'Quotas on /test:\n  Enabled: yes\n  Mode: qgroup (full accounting)\n  Inconsistent: no'
        table = 'qgroupid rfer excl path\n-------- ---- ---- ----\n0/302 4096 512 old\n1/303 1024 256 group'
        with patch.object(recovery, 'command', side_effect=[status, table, status]):
            self.assertEqual(recovery.exclusive_usage(self.top), {302: 512})
        inconsistent = status.replace('Inconsistent: no', 'Inconsistent: yes')
        for replies in ([inconsistent], [status.replace('qgroup (full accounting)', 'squota')],
                        [status, table, inconsistent], [status, 'unrecognized output'], [OSError()]):
            with self.subTest(replies=replies), patch.object(recovery, 'command', side_effect=replies):
                self.assertEqual(recovery.exclusive_usage(self.top), {})
        with patch.object(recovery, 'exclusive_usage', return_value={302: 512}):
            rows = self.rows()
            self.assertEqual(rows[OLD]['exclusive_bytes'], 512)
            self.assertIsNone(rows[NEW]['exclusive_bytes'])

    def test_inventory_measures_boot_files_and_keeps_newest_usable(self):
        self.point(INCOMPLETE, 304)
        (self.entries / f'{INCOMPLETE}.conf').rename(self.entries / f'{INCOMPLETE}.tmp')
        rows = self.rows()
        self.assertEqual(list(rows), [INCOMPLETE, NEW, OLD])
        self.assertFalse(rows[INCOMPLETE]['complete'])
        self.assertIn('missing', rows[INCOMPLETE]['reason'])
        self.assertIsNone(rows[INCOMPLETE]['token'])
        self.assertIn('newest', rows[NEW]['reason'])
        self.assertIsNone(rows[NEW]['token'])
        older = rows[OLD]
        self.assertTrue(older['complete'])
        self.assertEqual(older['version'], '0.59.1-1')
        self.assertEqual(older['boot_bytes'], sum(path.stat().st_size for path in
                                                 [*self.images.joinpath(OLD).iterdir(),
                                                  self.entries / f'{OLD}.conf']))
        self.assertIsNone(older['exclusive_bytes'])
        self.assertRegex(older['token'], '^[0-9a-f]{64}$')

    def test_rechecks_changed_snapshot_same_name_and_boot_file_same_contents(self):
        token = self.rows()[OLD]['token']
        point = self.top / OLD
        (point / 'identity').write_text('305')
        with self.assertRaisesRegex(recovery.RecoveryError, 'changed'):
            self.remove(token)
        (point / 'identity').write_text('302')
        asset = self.images / OLD / 'vmlinuz-linux'
        previous = asset.stat()
        asset.rename(asset.with_suffix('.old'))
        asset.write_text('kernel')
        os.utime(asset, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        asset.with_suffix('.old').unlink()
        with self.assertRaisesRegex(recovery.RecoveryError, 'changed'):
            self.remove(token)
        self.assertEqual(asset.read_text(), 'kernel')
        self.assertTrue(point.exists())

    def test_protects_running_mount_default_and_other_boot_references(self):
        token = self.rows()[OLD]['token']
        self.machine = recovery.Machine(UUID, ESP, OLD, 302, ())
        self.assertTrue(self.rows()[OLD]['running'])
        with self.assertRaisesRegex(recovery.RecoveryError, 'running'):
            self.remove(token)
        self.machine = recovery.Machine(UUID, ESP, '@', 301, ())
        self.mounts.append((self.top.parent / 'other-mount', Path('/') / OLD, 'btrfs'))
        with self.assertRaisesRegex(recovery.RecoveryError, 'mounted'):
            self.remove(token)
        self.mounts.clear()
        self.default = 302
        with self.assertRaisesRegex(recovery.RecoveryError, 'default'):
            self.remove(token)
        self.default = 301
        for reference in ('options rootflags=subvolid=302', f'options rootflags=subvol={OLD}',
                          f'linux /kazeni-recovery/{OLD.lower()}/vmlinuz-linux'):
            self.entries.joinpath('kazeni.conf').write_text(reference + '\n')
            with self.subTest(reference=reference), self.assertRaisesRegex(recovery.RecoveryError, 'boot entry'):
                self.remove(token)

    def test_protects_undo_dependencies_pending_restart_and_package_changes(self):
        token = self.rows()[OLD]['token']
        self.state.mkdir()
        journal = dict(id='1' * 32, checkpoint=OLD, uuid=UUID, esp=ESP, action='restore',
                       old=301, new=305, hashes={}, unsafe=False)
        (self.state / 'current.json').write_text(json.dumps(journal))
        with self.assertRaisesRegex(recovery.RecoveryError, 'Undo restore'):
            self.remove(token)
        (self.state / 'pending.json').write_text(json.dumps(journal))
        with self.assertRaisesRegex(recovery.RecoveryError, 'pending recovery'):
            self.remove(token)
        (self.state / 'pending.json').unlink()
        (self.state / 'current.json').unlink()
        self.restart.touch()
        with self.assertRaisesRegex(recovery.RecoveryError, 'pending recovery'):
            self.remove(token)
        self.restart.unlink()
        (self.main / recovery.DB_LOCK).touch()
        self.assertIsNone(self.rows()[OLD]['token'])
        (self.main / recovery.DB_LOCK).unlink()
        unfinished = self.main / 'var/lib/kazeni/unfinished'
        unfinished.parent.mkdir()
        unfinished.touch()
        with self.assertRaisesRegex(recovery.RecoveryError, 'last package change'):
            self.remove(token)

    def test_refuses_unexpected_links_mounts_and_files(self):
        token = self.rows()[OLD]['token']
        asset = self.images / OLD / 'vmlinuz-linux'
        saved = self.top / '@kazeni-previous-example'
        saved.mkdir()
        sentinel = saved / 'sentinel'
        sentinel.write_text('do not touch')
        self.mounts.append((asset, Path('/'), 'vfat'))
        with self.assertRaisesRegex(recovery.RecoveryError, 'Unexpected mount'):
            self.remove(token)
        self.mounts.clear()
        asset.unlink()
        asset.symlink_to(sentinel)
        with self.assertRaisesRegex(recovery.RecoveryError, 'Unexpected file type'):
            self.remove(token)
        asset.unlink()
        asset.write_text('kernel')
        extra = self.images / OLD / 'other.img'
        extra.write_text('unrelated')
        with self.assertRaisesRegex(recovery.RecoveryError, 'unexpected EFI'):
            self.remove(token)
        self.assertEqual(sentinel.read_text(), 'do not touch')
        self.assertEqual(extra.read_text(), 'unrelated')

    def test_resumes_after_entry_one_image_directory_and_snapshot(self):
        for interruption in ('entry', 'image', 'directory', 'snapshot'):
            with self.subTest(interruption=interruption):
                # Each run gets a fresh checkpoint with the same dated identifier.
                if not (self.top / OLD).exists():
                    self.point(OLD, 302)
                token = self.rows()[OLD]['token']
                unlink, rmdir, command = Path.unlink, Path.rmdir, self.command

                def interrupted_unlink(path, *args, **kwargs):
                    unlink(path, *args, **kwargs)
                    if ((interruption == 'entry' and path == self.entries / f'{OLD}.conf')
                            or (interruption == 'image' and path == self.images / OLD / 'initramfs-linux.img')):
                        raise KeyboardInterrupt

                def interrupted_rmdir(path):
                    rmdir(path)
                    if interruption == 'directory' and path == self.images / OLD:
                        raise KeyboardInterrupt

                def interrupted_command(*args):
                    result = command(*args)
                    if interruption == 'snapshot' and args[:3] == ('btrfs', 'subvolume', 'delete'):
                        raise KeyboardInterrupt
                    return result

                with (patch.object(Path, 'unlink', interrupted_unlink),
                      patch.object(Path, 'rmdir', interrupted_rmdir),
                      patch.object(recovery, 'command', interrupted_command)):
                    with self.assertRaises(KeyboardInterrupt):
                        self.remove(token)
                row = self.rows()[OLD]
                self.assertFalse(row['complete'])
                self.assertIn('interrupted', row['reason'])
                self.assertRegex(row['token'], '^[0-9a-f]{64}$')
                self.remove(row['token'])
                self.assertNotIn(OLD, self.rows())
                self.assertTrue((self.top / NEW).is_dir())
                self.assertTrue((self.top / '@').is_dir())
                self.assertTrue((self.entries / f'{NEW}.conf').is_file())

    def test_interrupted_removal_refuses_replaced_remaining_file(self):
        token = self.rows()[OLD]['token']
        original = recovery.sync_directory

        def stop_after_entry(path):
            if path == self.entries:
                raise KeyboardInterrupt
            original(path)

        with patch.object(recovery, 'sync_directory', stop_after_entry):
            with self.assertRaises(KeyboardInterrupt):
                self.remove(token)
        asset = self.images / OLD / 'initramfs-linux.img'
        asset.write_text('changed')
        row = self.rows()[OLD]
        self.assertIsNone(row['token'])
        self.assertIn('changed after removal started', row['reason'])
        self.assertEqual(asset.read_text(), 'changed')

    def test_cli_rechecks_under_both_locks_and_emits_json(self):
        held = []

        @contextmanager
        def private_lock(_):
            with tempfile.TemporaryFile() as lock:
                yield lock

        @contextmanager
        def package_lock():
            held.append('package')
            try:
                yield
            finally:
                held.pop()

        @contextmanager
        def top_level(machine, writing):
            held.append(writing)
            try:
                yield self.top
            finally:
                held.pop()

        updater = SimpleNamespace(UpdateError=recovery.RecoveryError, UPDATE_LOCK=None,
                                  private_lock=private_lock, package_db_lock=package_lock,
                                  no_shutdown=contextmanager(lambda: iter((None,))), recover_lock=lambda: None)

        remove = recovery.Cleanup.remove

        def checked(cleanup, name, token):
            self.assertEqual(held, [True, 'package'])
            remove(cleanup, name, token)

        output = io.StringIO()
        with (patch.multiple(recovery, installed=lambda: self.machine, load_updater=lambda: updater, top_level=top_level),
              patch.object(recovery.Cleanup, 'remove', checked),
              patch.dict(os.environ),
              redirect_stdout(output)):
            previous = os.umask(0o022)
            try:
                self.assertEqual(recovery.main(['list']), 0)
                data = json.loads(output.getvalue())
                token = data['checkpoints'][1]['token']
                output.seek(0)
                output.truncate()
                self.assertEqual(recovery.main(['remove', OLD, token]), 0)
                self.assertEqual(output.getvalue(), f'Removed checkpoint {OLD}.\n')
            finally:
                os.umask(previous)


if __name__ == '__main__':
    unittest.main()
