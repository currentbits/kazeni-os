"""Exercise the installed recovery flow against temporary directories and mocked disk commands."""
from contextlib import contextmanager, ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_recovery import load_command, update


recovery = load_command('kazeni-recovery')
UUID = '1c92f8e9-e64b-4980-a8a8-88d87b794083'
ESP = 'ABCD-1234'
POINT = 'kazeni-recovery-20261231T182400Z-12345678'
UNLOCK = ('rd.luks.name=196459bd-61a7-45e9-988d-42bfa071bac2=kazeni-root',)
SPACE = 4 * 1024**3


class RecoveryActionTests(unittest.TestCase):
    @contextmanager
    def system(self):
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            self.work = Path(work)
            self.top = self.work / 'top'
            self.boot = self.work / 'boot'
            self.entries = self.boot / 'loader/entries'
            self.checkpoint = self.boot / 'kazeni-recovery' / POINT
            self.restart = self.work / 'restart'
            self.entries.mkdir(parents=True)
            self.checkpoint.mkdir(parents=True)
            home = self.top / '@home'
            home.mkdir(parents=True)
            (home / 'document').write_text('my latest changes')
            self.make_root('@', 301, 'new-kernel')
            self.make_root(POINT, 302, 'old-kernel')
            self.make_assets(self.boot, 'new-kernel')
            self.make_assets(self.checkpoint, 'old-kernel')
            main = self.entry('@')
            for index, name in enumerate(recovery.MENU):
                (self.entries / name).write_text(main.render('Kazeni OS', software=bool(index)))
            self.point_file = self.entries / f'{POINT}.conf'
            self.point_file.write_text(self.entry(POINT).render('Recovery', f'kazeni-recovery/{POINT}/'))
            self.space = {self.top: SPACE, self.boot: SPACE}
            self.booted = POINT
            stack.enter_context(patch.multiple(recovery, BOOT=self.boot, ROOT=self.top / POINT, RESTART=self.restart,
                                              root_id=self.root_id, command=self.command))
            stack.enter_context(patch.object(recovery.shutil, 'disk_usage',
                                             side_effect=lambda path: SimpleNamespace(free=self.space[path])))
            stack.enter_context(patch.object(recovery.os, 'uname', return_value=SimpleNamespace(release='old-kernel')))
            yield

    def entry(self, name):
        return recovery.Entry((*UNLOCK, f'root=UUID={UUID}', f'rootflags=subvol={name}', 'rw'),
                              (('linux', 'vmlinuz-linux'), ('initrd', 'intel-ucode.img'),
                               ('initrd', 'initramfs-linux.img')))

    def make_root(self, name, identity, release):
        root = self.top / name
        (root / 'etc').mkdir(parents=True)
        (root / 'id').write_text(str(identity))
        (root / 'etc/kazeni-installed').write_text('0.59.0\n')
        (root / 'etc/fstab').write_text(
            f'UUID={UUID} / btrfs defaults,compress=zstd 0 0\n'
            f'UUID={UUID} /home btrfs subvol=@home,compress=zstd 0 0\n'
            f'UUID={ESP} /boot vfat umask=0077 0 2\n')
        modules = root / 'usr/lib/modules' / release
        modules.mkdir(parents=True)
        (modules / 'vmlinuz').write_text(release)
        (modules / 'modules.dep').touch()
        record = root / 'var/lib/pacman/local/linux-1-1'
        record.mkdir(parents=True)
        (record / 'files').write_text(f'%FILES%\nusr/lib/modules/{release}/vmlinuz\n')
        (record / 'desc').write_text('%NAME%\nlinux\n')
        (root / 'var/log').mkdir()
        (root / 'var/log/pacman.log').write_text('[time] [ALPM] transaction completed\n')
        (root / 'var/lib/kazeni').mkdir()
        (root / 'home').mkdir()

    @staticmethod
    def make_assets(path, release):
        (path / 'vmlinuz-linux').write_text(release)
        (path / 'initramfs-linux.img').write_text(f'usr/lib/modules/{release}/driver.ko')
        (path / 'intel-ucode.img').write_text('ucode')

    @staticmethod
    def root_id(path):
        return int((path / 'id').read_text()) if path.exists() else None

    def command(self, *args):
        if args[:3] == ('btrfs', 'subvolume', 'snapshot'):
            shutil.copytree(args[-2], args[-1])
            (args[-1] / 'id').write_text('303')
        elif args[:3] == ('btrfs', 'filesystem', 'sync'):
            pass
        elif args[:3] == ('btrfs', 'property', 'get'):
            return 'ro=false'
        elif args[0] == 'lsinitcpio':
            return args[-1].read_text()
        else:
            self.fail(f'unexpected disk command {args}')

    def helper(self):
        machine = recovery.Machine(UUID, ESP, self.booted, self.root_id(self.top / self.booted), UNLOCK)
        return recovery.Recovery(machine, self.top)

    def restore(self):
        helper = self.helper()
        status = helper.status()
        self.assertEqual(status['restore'], POINT, status)
        self.assertIsNone(status['undo'])
        helper.apply('restore', POINT)
        return helper.journal(helper.current)

    def simulate_boot(self, name):
        self.booted = name
        recovery.ROOT = self.top / name
        self.restart.unlink(missing_ok=True)

    def check_root(self, path, expected, release):
        self.assertEqual(self.root_id(path), expected)
        self.assertEqual((self.boot / 'vmlinuz-linux').read_text(), release)
        self.assertEqual((self.boot / 'initramfs-linux.img').read_text(),
                         f'usr/lib/modules/{release}/driver.ko')
        self.assertEqual((self.top / '@home/document').read_text(), 'my latest changes')
        self.assertEqual((self.checkpoint / 'vmlinuz-linux').read_text(), 'old-kernel')
        self.assertIn(f'subvol={POINT}', self.point_file.read_text())
        self.assertIn('rootflags=subvol=@ ', (self.entries / 'kazeni.conf').read_text())
        self.assertIn('kazeni.graphics=software', (self.entries / 'software.conf').read_text())

    def test_restore_and_undo_publish_matching_main_and_keep_checkpoints(self):
        with self.system():
            row = self.restore()
            helper = self.helper()
            self.check_root(self.top / '@', 303, 'old-kernel')
            self.assertEqual(self.root_id(helper.previous(row)), 301)
            self.assertTrue(helper.archive(row).is_dir())
            self.assertIsNone(helper.status()['undo'])
            self.simulate_boot('@')
            helper = self.helper()
            self.assertEqual(helper.status()['undo'], row['id'])
            helper.apply('undo', row['id'])
            self.check_root(self.top / '@', 301, 'new-kernel')
            self.assertEqual(self.root_id(helper.promoted(row)), 303)
            self.assertTrue(self.restart.exists())
            self.assertTrue(self.helper().status()['restart'])
            self.assertEqual(self.root_id(self.top / POINT), 302)
            self.simulate_boot('@')
            self.assertIsNone(self.helper().status()['undo'])

    def test_restore_keeps_broken_previous_system_without_offering_undo(self):
        for changed in ('unfinished', 'missing kernel', 'stale pacman', 'interrupted pacman', 'wrong initramfs'):
            with self.subTest(changed=changed), self.system():
                old = self.top / '@'
                if changed == 'unfinished':
                    (old / 'var/lib/kazeni/unfinished').touch()
                elif changed == 'missing kernel':
                    (self.boot / 'vmlinuz-linux').unlink()
                elif changed == 'stale pacman':
                    (old / recovery.DB_LOCK).touch()
                elif changed == 'interrupted pacman':
                    (old / 'var/log/pacman.log').write_text('[time] [ALPM] transaction started\n')
                else:
                    (self.boot / 'initramfs-linux.img').write_text('broken')
                row = self.restore()
                self.assertEqual(self.root_id(self.helper().previous(row)), 301)
                self.simulate_boot('@')
                status = self.helper().status()
                self.assertIsNone(status['undo'])
                self.assertIn('needs repair', status['message'])
                with self.assertRaisesRegex(recovery.RecoveryError, 'needs repair'):
                    self.helper().apply('undo', row['id'])

    def test_rejects_mismatched_checkpoint_boot_assets_mount_config_and_space(self):
        for change in ('kernel', 'initramfs', 'home', 'unlock', 'root space', 'boot space', 'image path'):
            with self.subTest(change=change), self.system():
                if change == 'kernel':
                    (self.checkpoint / 'vmlinuz-linux').write_text('wrong-kernel')
                elif change == 'initramfs':
                    (self.checkpoint / 'initramfs-linux.img').write_text('corrupt')
                elif change == 'home':
                    fstab = self.top / POINT / 'etc/fstab'
                    fstab.write_text(fstab.read_text().replace('subvol=@home', 'subvol=@'))
                elif change == 'unlock':
                    self.point_file.write_text(self.point_file.read_text().replace(UNLOCK[0], ''))
                elif change == 'root space':
                    self.space[self.top] = 100
                elif change == 'boot space':
                    self.space[self.boot] = 100
                else:
                    self.point_file.write_text(self.point_file.read_text().replace('vmlinuz-linux', '../vmlinuz-linux'))
                status = self.helper().status()
                self.assertIsNone(status['restore'], status)
                with self.assertRaises(recovery.RecoveryError):
                    self.helper().apply('restore', POINT)
                self.assertEqual(self.root_id(self.top / '@'), 301)
                self.assertFalse(self.helper().pending.exists())

    def test_undo_rechecks_integrity_and_exact_selection(self):
        with self.system():
            row = self.restore()
            self.simulate_boot('@')
            helper = self.helper()
            with self.assertRaisesRegex(recovery.RecoveryError, 'selection has changed'):
                helper.apply('undo', 'a' * 32)
            (helper.archive(row) / 'intel-ucode.img').write_text('other microcode')
            with self.assertRaisesRegex(recovery.RecoveryError, 'boot files are missing or have changed'):
                helper.apply('undo', row['id'])
            self.assertEqual(self.root_id(self.top / '@'), 303)

    def test_retries_after_each_durable_restore_and_undo_step(self):
        for action, mutations in [('restore', 19), ('undo', 11)]:
            for stop in range(1, mutations + 1):
                with self.subTest(action=action, stop=stop), self.system():
                    identifier = POINT
                    if action == 'undo':
                        identifier = self.restore()['id']
                        self.simulate_boot('@')
                    helper = self.helper()
                    count = 0
                    write = recovery.atomic_write
                    command = self.command

                    def interrupt():
                        nonlocal count
                        count += 1
                        if count == stop:
                            raise InterruptedError('power failure')

                    def write_then_interrupt(path, data):
                        write(path, data)
                        interrupt()

                    def command_then_interrupt(*args):
                        result = command(*args)
                        if args[0] == 'btrfs' and args[1] in ('subvolume', 'filesystem'):
                            interrupt()
                        return result

                    with (patch.object(recovery, 'atomic_write', side_effect=write_then_interrupt),
                          patch.object(recovery, 'command', side_effect=command_then_interrupt),
                          self.assertRaises(InterruptedError)):
                        helper.apply(action, identifier)
                    # Following the protected recovery entry still boots the original checkpoint at every step.
                    self.assertIn(f'subvol={POINT}', self.point_file.read_text())
                    self.assertEqual((self.checkpoint / 'vmlinuz-linux').read_text(), 'old-kernel')
                    if action == 'undo' and helper.pending.exists():
                        self.simulate_boot(POINT)
                    status = self.helper().status()
                    self.assertEqual(status['pending'], action)
                    self.assertEqual(status[action], identifier, status)
                    self.helper().apply(action, identifier)
                    after = (303, 'old-kernel') if action == 'restore' else (301, 'new-kernel')
                    self.check_root(self.top / '@', *after)

    def test_retry_after_reboot_into_the_new_main_before_journal_cleanup(self):
        for action in ('restore', 'undo'):
            with self.subTest(action=action), self.system():
                identifier = POINT
                if action == 'undo':
                    identifier = self.restore()['id']
                    self.simulate_boot('@')
                helper = self.helper()
                record = helper.record

                def interrupted(path, row):
                    record(path, row)
                    if path == helper.current:
                        raise InterruptedError('power failure')

                with patch.object(helper, 'record', side_effect=interrupted), self.assertRaises(InterruptedError):
                    helper.apply(action, identifier)
                self.simulate_boot('@')
                self.assertEqual(self.helper().status()[action], identifier)
                self.helper().apply(action, identifier)
                self.assertFalse(helper.pending.exists())

    def test_installed_validation_rejects_mismatched_runtime_mounts(self):
        with self.system():
            root = self.top / POINT
            specs = {root: ['btrfs', f'/{POINT}', UUID], root / 'home': ['btrfs', '/@home', UUID],
                     self.boot: ['vfat', '/', ESP]}
            original_is_dir = Path.is_dir
            original_stat = Path.stat

            def is_dir(path):
                return path == Path('/sys/firmware/efi') or original_is_dir(path)

            def stat(path, **kwargs):
                if path == self.boot:
                    return SimpleNamespace(st_uid=0, st_mode=0o700)
                return original_stat(path, **kwargs)

            with (patch.object(Path, 'is_dir', is_dir), patch.object(Path, 'stat', stat),
                  patch.object(recovery.os, 'geteuid', return_value=0),
                  patch.object(recovery, 'RUN', self.work),
                  patch.object(recovery, 'mount_info', side_effect=specs.__getitem__),
                  patch.object(recovery, 'unlock_options', return_value=UNLOCK)):
                self.assertEqual(recovery.installed().running, 302)
                specs[root / 'home'][1] = '/@'
                with self.assertRaisesRegex(recovery.RecoveryError, 'Mount the installed @home'):
                    recovery.installed()
                specs[root / 'home'][1] = '/@home'
                specs[self.boot][2] = 'ABCD-0000'
                with self.assertRaisesRegex(recovery.RecoveryError, 'fstab does not match'):
                    recovery.installed()

    def test_updater_refuses_pending_recovery_and_undo_before_reboot(self):
        with self.system(), patch.multiple(update, BOOT=self.boot, RUNTIME=self.work):
            helper = self.helper()
            helper.state.mkdir()
            helper.pending.touch()
            with self.assertRaisesRegex(update.UpdateError, 'Finish the recovery action'):
                update.recovery_idle()
            helper.pending.unlink()
            (self.work / 'kazeni-recovery-restart').touch()
            with self.assertRaisesRegex(update.UpdateError, 'Finish the recovery action'):
                update.recovery_idle()

    def test_status_command_is_json_and_rechecks_installed_state_after_lock(self):
        with self.system():
            helper = self.helper()
            lock = self.work / 'lock'
            updater = SimpleNamespace(UPDATE_LOCK=lock, UpdateError=update.UpdateError,
                                      private_lock=lambda path: path.open('w'))

            @contextmanager
            def mounted(machine, writable):
                self.assertFalse(writable)
                yield self.top

            with (patch.object(recovery, 'installed', return_value=helper.machine) as installed,
                  patch.object(recovery, 'load_updater', return_value=updater),
                  patch.object(recovery, 'top_level', side_effect=mounted),
                  patch.object(recovery.os, 'umask'),
                  patch.dict(recovery.os.environ), redirect_stdout(io.StringIO()) as out,
                  redirect_stderr(io.StringIO()) as err):
                self.assertEqual(recovery.main(['status']), 0, err.getvalue())
                self.assertEqual(installed.call_count, 2)
                self.assertEqual(json.loads(out.getvalue()), helper.status())


if __name__ == '__main__':
    unittest.main()
