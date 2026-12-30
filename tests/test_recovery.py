"""Exercise the recovery entry, guard ordering, and desktop retry without an installed VM."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_command(name):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / 'desktop' / name))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


update = load_command('kazeni-update')
hardware = load_command('kazeni-hardware')
UUID = '1c92f8e9-e64b-4980-a8a8-88d87b794083'
PRIMARY = f"""title Kazeni
linux /vmlinuz-linux
initrd /intel-ucode.img
initrd /initramfs-linux.img
options root=UUID={UUID} rw rootflags=subvol=@
"""


class HardwareQualificationTests(unittest.TestCase):
    def test_virtual_report_collects_capabilities_without_unique_identifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cpuinfo = root / 'cpuinfo'
            cpuinfo.write_text(
                'vendor_id: AuthenticAMD\ncpu family: 25\nmodel: 33\nstepping: 2\n'
                'model name: private-cpu-label\nflags: svm hypervisor\n'
            )
            meminfo = root / 'meminfo'
            meminfo.write_text('MemTotal: 16777216 kB\nMemAvailable: 12582912 kB\n')
            efi = root / 'efi'
            efi.mkdir()
            (efi / 'fw_platform_size').write_text('64\n')
            disk = root / 'disks/private-disk-name'
            (disk / 'device').mkdir(parents=True)
            (disk / 'device/serial').write_text('private-serial')
            (disk / 'size').write_text(str(2048 * 32768))
            wifi = root / 'net/private-interface'
            (wifi / 'wireless').mkdir(parents=True)
            (wifi / 'operstate').write_text('up')
            (wifi / 'address').write_text('00:11:22:33:44:55')
            gpu = root / 'pci/0000:01:00.0'
            gpu.mkdir(parents=True)
            (gpu / 'class').write_text('0x030000')
            (gpu / 'vendor').write_text('0x1002')
            (gpu / 'device').write_text('0x73bf')
            (gpu / 'driver').symlink_to(root / 'amdgpu')
            audio = root / 'sound/card0'
            audio.mkdir(parents=True)
            (audio / 'id').write_text('private-audio-label')
            live = root / 'archiso'
            live.mkdir()

            commands = {
                '/usr/bin/pacman': (0, 'kazeni-desktop 0.21.0-1\n'),
                '/usr/bin/systemd-detect-virt': (0, 'kvm\n'),
                '@DEFAULT_AUDIO_SINK@': (0, 'Volume: 0.4\n'),
                '@DEFAULT_AUDIO_SOURCE@': (1, ''),
            }

            def command(*args):
                key = args[-1] if args[0].endswith('wpctl') else args[0]
                code, output = commands[key]
                return subprocess.CompletedProcess(args, code, output)

            with (patch.multiple(
                hardware, CPUINFO=cpuinfo, MEMINFO=meminfo, EFI=efi, DISKS=disk.parent,
                NET=wifi.parent, PCI=gpu.parent, MODULES=root / "modules", SOUND=audio.parent, LIVE_MEDIA=live,
                KVM=root / 'missing-kvm', DRM=root / 'drm', DEV_DRI=root / 'dri',
                BLUETOOTH=root / 'bluetooth', KERNEL_CMDLINE=root / 'cmdline',
            ), patch.object(hardware, 'command_result', side_effect=command)):
                report = hardware.qualification()

        self.assertEqual(report['system']['session'], 'live')
        self.assertEqual(report['system']['desktop_package_version'], '0.21.0-1')
        self.assertEqual(report['virtualization'], {'status': 'detected', 'technology': 'kvm'})
        self.assertEqual(report['physical_qualification'], 'unverified')
        self.assertEqual(report['firmware'], {
            'boot_mode': 'uefi', 'efi_platform_bits': 64,
            'pci_drivers': {'status': 'unknown', 'devices': []},
        })
        self.assertEqual(report['cpu']['virtualization_extensions'], ['svm'])
        self.assertEqual(report['memory']['visible_total_mib'], 16384)
        self.assertEqual(report['memory']['available_mib'], 12288)
        self.assertEqual(report['kvm']['status'], 'device_missing')
        self.assertEqual(report['graphics']['pci_devices'][0]['driver'], 'amdgpu')
        self.assertEqual(report['storage']['whole_disks'][0]['capacity_mib'], 32768)
        self.assertEqual(report['network']['wifi_links_up'], 1)
        self.assertEqual(report['audio']['alsa_cards'], 1)
        self.assertTrue(report['audio']['default_pipewire_output'])
        self.assertFalse(report['audio']['default_pipewire_input'])
        self.assertTrue(all(check['status'] == 'unverified' for check in report['manual_checks']))
        payload = json.dumps(report)
        for value in ('private-', '00:11:22:33:44:55', '0000:01:00.0'):
            self.assertNotIn(value, payload)

    def test_pci_firmware_combines_bindings_aliases_files_and_current_boot_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            modules = root / 'modules'
            release = os.uname().release
            index = modules / release / 'modules.alias'
            index.parent.mkdir(parents=True)
            index.write_text(
                'alias pci:v00001077d00001080sv* qla1280\n'
                'alias pci:v00001077d00008070sv* qla2xxx\n'
                'alias pci:v00001077d00001634sv* qede\n'
                'alias pci:v00001077d00000001sv* bfa\n'
                'alias pci:v00009005d0000043Fsv* aic94xx\n'
            )
            firmware = root / 'firmware'
            compressed = firmware / 'updates' / release / 'qlogic/1280.bin.zst'
            compressed.parent.mkdir(parents=True)
            compressed.touch()

            def device(slot, vendor, product, bound=None):
                path = root / 'pci' / f'0000:01:{slot:02x}.0'
                path.mkdir(parents=True)
                (path / 'vendor').write_text(f'0x{vendor:04x}')
                (path / 'device').write_text(f'0x{product:04x}')
                (path / 'modalias').write_text(f'pci:v{vendor:08X}d{product:08X}sv00000000')
                if bound:
                    (path / 'driver').symlink_to(root / bound)

            device(0, 0x1077, 0x1080)
            device(1, 0x1077, 0x8070, 'qla2xxx')
            device(2, 0x1077, 0x1634)
            device(3, 0x1912, 0x0014, 'xhci_hcd')
            device(4, 0x101c, 0x3296, 'wd719x')
            device(5, 0x9005, 0x043f)
            device(6, 0x8086, 0x0000, 'xhci_hcd')
            device(7, 0x1077, 0x0001, 'vfio-pci')

            def command(*args, timeout):
                if args[0].endswith('journalctl'):
                    return SimpleNamespace(returncode=0, stdout=(
                        'wd719x 0000:01:04.0: Direct firmware load for private-name failed with error -2\n'
                        'xhci_hcd 0000:01:03.0: failed to load firmware ignored.mem, fallback to ROM\n'
                        'bfa 0000:01:08.0: Direct firmware load for absent-device failed with error -2\n'
                    ))
                if args[-1] == 'qla1280':
                    return SimpleNamespace(returncode=0, stdout='qlogic/1040.bin\nqlogic/1280.bin\n')
                if args[-1] == 'qed':
                    return SimpleNamespace(returncode=0, stdout='qed/one.bin\nqed/two.bin\n')
                self.assertEqual(args[-1], 'aic94xx')
                return None

            with (patch.multiple(hardware, PCI=root / 'pci', MODULES=modules,
                                 FIRMWARE=firmware, FIRMWARE_OVERRIDE=root / 'override'),
                  patch.object(hardware, 'command_result', side_effect=command)):
                report = hardware.pci_firmware()

        self.assertEqual(report['status'], 'detected')
        self.assertEqual({item['driver']: item['status'] for item in report['devices']}, {
            'qla1280': 'unknown',
            'qla2xxx': 'driver_bound',
            'qed': 'possibly_missing',
            'xhci_pci_renesas': 'driver_bound',
            'wd719x': 'load_failure_observed',
            'aic94xx': 'unknown',
        })
        self.assertNotIn('0000:01', json.dumps(report))
        self.assertNotIn('private-name', json.dumps(report))

    def test_pci_firmware_omits_absent_devices_and_reports_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pci = root / 'pci'
            modules = root / 'modules'
            index = modules / os.uname().release / 'modules.alias'
            index.parent.mkdir(parents=True)
            index.write_text('alias pci:v00001657d* bfa\n')
            with (patch.multiple(hardware, PCI=pci, MODULES=modules),
                  patch.object(hardware, 'command_result', return_value=None) as command):
                self.assertEqual(hardware.pci_firmware(), {'status': 'unknown', 'devices': []})
                unrelated = pci / '0000:01:00.0'
                unrelated.mkdir(parents=True)
                (unrelated / 'modalias').write_text('pci:v00008086d00000000sv00000000')
                self.assertEqual(hardware.pci_firmware(), {'status': 'no_matching_hardware', 'devices': []})
                command.assert_not_called()

                (unrelated / 'modalias').unlink()
                self.assertEqual(hardware.pci_firmware(), {'status': 'unknown', 'devices': []})
                (unrelated / 'driver').symlink_to(root / 'bfa')
                index.unlink()
                report = hardware.pci_firmware()
                self.assertEqual(report['status'], 'unknown')
                self.assertEqual(report['devices'][0]['driver'], 'bfa')
                self.assertEqual(report['devices'][0]['status'], 'driver_bound')

    def test_virtualization_separates_an_unavailable_probe_from_no_detection(self):
        with patch.object(hardware, 'command_result', return_value=None):
            self.assertEqual(hardware.virtualization_evidence(False)['status'], 'unknown')
            self.assertEqual(hardware.virtualization_evidence(True)['status'], 'detected')
        with patch.object(hardware, 'command_result', return_value=SimpleNamespace(returncode=1, stdout='none\n')):
            self.assertEqual(hardware.virtualization_evidence(False)['status'], 'not_detected')
            self.assertEqual(hardware.virtualization_evidence(True)['status'], 'detected')

    def test_kvm_reports_api_version_and_device_errors(self):
        with (patch.object(hardware.os, 'open', return_value=73),
              patch.object(hardware.os, 'close') as close,
              patch.object(hardware.fcntl, 'ioctl', return_value=12) as ioctl):
            self.assertEqual(hardware.kvm_evidence(), {'status': 'api_available', 'api_version': 12})
            ioctl.assert_called_once_with(73, hardware.KVM_GET_API_VERSION)
            close.assert_called_once_with(73)
        with patch.object(hardware.os, 'open', side_effect=PermissionError):
            self.assertEqual(hardware.kvm_evidence()['status'], 'access_denied')


class RecoveryTests(unittest.TestCase):
    def test_diagnostics_detect_devices_without_reporting_identifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            interface = root / "net/private-interface"
            (interface / "wireless").mkdir(parents=True)
            (interface / "operstate").write_text("up")
            (root / "bluetooth/hci0").mkdir(parents=True)
            device = root / "pci/0000:01:00.0"
            device.mkdir(parents=True)
            (device / "class").write_text("0x030000")
            with (patch.object(hardware, "NET", root / "net"),
                  patch.object(hardware, "BLUETOOTH", root / "bluetooth"),
                  patch.object(hardware, "PCI", root / "pci"),
                  patch.object(hardware, "software_requested", return_value=True),
                  patch.object(hardware, "audio_available", return_value=True),
                  patch.object(hardware.shutil, "disk_usage", return_value=SimpleNamespace(free=1024**3))):
                checks = {check["name"]: check for check in hardware.diagnostics()}
            self.assertEqual(checks["Graphics"]["status"], "Software")
            self.assertEqual(checks["Wi-Fi"]["status"], "Link up")
            self.assertEqual(checks["Bluetooth"]["status"], "Detected")
            self.assertEqual(checks["Audio output"]["status"], "Available")
            self.assertEqual(checks["System storage"]["status"], "Low space")
            self.assertEqual(checks["Kernel drivers"]["status"], "Check drivers")
            self.assertEqual(checks["PCI firmware"]["status"], "Unknown")
            self.assertNotIn(interface.name, str(checks))
            self.assertNotIn(device.name, str(checks))

    def test_entry_points_at_matching_saved_images_and_snapshot(self):
        name = 'kazeni-recovery-example'
        entry, images = update.recovery_entry(PRIMARY, UUID, name)
        self.assertIn(f'options root=UUID={UUID} rw rootflags=subvol={name}', entry)
        self.assertEqual(images, ['vmlinuz-linux', 'intel-ucode.img', 'initramfs-linux.img'])
        self.assertIn(f'linux /kazeni-recovery/{name}/vmlinuz-linux', entry)
        self.assertIn(f'initrd /kazeni-recovery/{name}/intel-ucode.img\n'
                      f'initrd /kazeni-recovery/{name}/initramfs-linux.img', entry)

    def test_checkpoint_retains_luks_mapping_for_early_boot(self):
        mapping = 'rd.luks.name=abb15548-4ab8-4e31-b6ab-3376190a92cc=kazeni-root'
        primary = PRIMARY.replace('options ', f'options {mapping} ')
        entry, _ = update.recovery_entry(primary, UUID, 'recovery')
        self.assertIn(f'options {mapping} root=UUID={UUID} rw rootflags=subvol=recovery', entry)

    def test_entry_rejects_mismatched_root_or_image_path(self):
        for changed in (PRIMARY.replace('subvol=@', 'subvol=@home'),
                        PRIMARY.replace('/vmlinuz-linux', '/../vmlinuz-linux')):
            with self.subTest(entry=changed), self.assertRaises(update.UpdateError):
                update.recovery_entry(changed, UUID, 'recovery')

    def test_update_requires_trusted_package_signatures_in_all_repositories(self):
        with patch.object(update, 'output', side_effect=[
            'core\nextra', 'PackageRequired\nPackageTrustedOnly', '', 'PackageOptional\nPackageTrustedOnly',
        ]):
            with self.assertRaisesRegex(update.UpdateError, 'repository extra'):
                update.check_package_signatures()

    def test_existing_pacman_lock_is_preserved(self):
        with tempfile.TemporaryDirectory() as work:
            lock = Path(work) / 'db.lck'
            lock.write_text('existing')
            with patch.object(update, 'DB_LOCK', lock), self.assertRaises(update.UpdateError):
                with update.package_db_lock():
                    self.fail('checkpoint started while pacman holds the database lock')
            self.assertEqual(lock.read_text(), 'existing')

    @contextmanager
    def database(self):
        """A folder of pacman with nothing in it, and its lock."""
        with tempfile.TemporaryDirectory() as work, patch.multiple(
                update, DATABASE=Path(work), DB_LOCK=Path(work) / 'db.lck', UPDATE_LOCK=Path(work) / 'run.lock',
                CACHE=Path(work) / 'cache', installed_root=lambda: UUID):
            update.CACHE.mkdir()
            yield update.DB_LOCK

    def child(self, work):
        """Do the work in a process of its own, which can be killed."""
        process = os.fork()
        if process == 0:
            code = 1
            try:
                sys.stdout = sys.stderr = open(os.devnull, 'w')
                code = work() or 0
            finally:
                os._exit(code)
        return process

    def mark_of_an_ended_run(self):
        """The mark of a process that has ended, whose status nobody has asked for yet. It lives until its mark is read."""
        wait, end = os.pipe()
        process = self.child(lambda: (os.close(end), os.read(wait, 1)) and 0)
        os.close(wait)
        mark = update.lock_mark(process)
        os.close(end)
        self.assertRegex(mark, update.LOCK_MARK)
        return process, mark

    def test_a_kill_at_any_step_leaves_no_lock_or_one_that_the_next_run_removes(self):
        names = ('open', 'write', 'fsync', 'link', 'unlink', 'close')
        left = []
        for step in range(1, 99):
            with self.database() as lock:
                def work():
                    done = 0

                    def counted(function):
                        def call(*args, **options):
                            nonlocal done
                            done += 1
                            if done == step:
                                os.kill(os.getpid(), signal.SIGKILL)
                            return function(*args, **options)
                        return call
                    for name in names:
                        setattr(os, name, counted(getattr(os, name)))
                    with update.package_db_lock():
                        os.close(os.open(os.devnull, os.O_RDONLY))  # The checkpoint and the new lists.
                _, status = os.waitpid(self.child(work), 0)
                left.append(lock.exists())
                if lock.exists():
                    self.assertRegex(lock.read_text(), update.LOCK_MARK)
                with redirect_stdout(io.StringIO()) as output:
                    update.recover_lock()
                self.assertEqual('Its lock is removed' in output.getvalue(), left[-1])
                with update.package_db_lock():
                    self.assertEqual(lock.read_text(), update.lock_mark(os.getpid()))
                self.assertEqual([path.name for path in lock.parent.iterdir()], ['cache'])
            if not os.WIFSIGNALED(status):
                break
        self.assertEqual((os.waitstatus_to_exitcode(status), left[0], left[-1]), (0, False, False))
        self.assertGreater(left.count(True), 2)

    def test_only_an_old_lock_of_the_updater_is_removed(self):
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        ended, mark = self.mark_of_an_ended_run()
        os.waitid(os.P_PID, ended, os.WEXITED | os.WNOWAIT)  # It has ended, but its status is still there.
        self.assertIsNone(update.started(ended))
        os.waitpid(ended, 0)
        start = update.started(os.getpid())
        self.assertEqual(update.lock_mark(os.getpid()), f'kazeni-update {boot} {os.getpid()} {start}\n')
        old = (mark, f'kazeni-update {boot} {os.getpid()} {int(start) - 1}\n',
               f'kazeni-update {UUID} {os.getpid()} {start}\n')
        kept = ('', '\n', '4711', f'kazeni-update {boot} {os.getpid()} {start}\n', mark.rstrip(), mark[:30], mark + mark,
                f'pacman {boot} 1 1\n', 'kazeni-update  1 1\n', '\0' * 80)
        for text in old + kept:
            with self.subTest(text=text), self.database() as lock, redirect_stdout(io.StringIO()):
                lock.write_text(text)
                update.recover_lock()
                self.assertEqual(lock.exists(), text in kept)
                if text in kept:
                    self.assertEqual(lock.read_text(), text)
                    with patch.object(update.time, 'sleep'), self.assertRaisesRegex(update.UpdateError, 'did not finish'):
                        with update.package_db_lock():
                            self.fail('took the lock of another program')
        with self.database() as lock, redirect_stdout(io.StringIO()):
            other = lock.with_name('other')
            other.write_text(mark)
            lock.symlink_to(other)
            update.recover_lock()
            self.assertTrue(lock.is_symlink() and other.exists())
            lock.unlink()
            update.recover_lock()

    def test_two_runs_that_start_together_never_both_have_the_lock(self):
        with self.database() as lock:
            log = lock.with_name('log')

            def checkpoint(_):
                with log.open('a') as stream:
                    stream.write(f'begin {os.getpid()}\n')
                    stream.flush()
                    time.sleep(.02)
                    stream.write(f'end {os.getpid()}\n')
                return 'entry.conf'
            ended, mark = self.mark_of_an_ended_run()
            os.waitpid(ended, 0)
            for _ in range(15):
                lock.write_text(mark)
                begin = time.monotonic() + .02

                def work():
                    while time.monotonic() < begin:
                        pass
                    with patch.object(update, 'create_checkpoint', checkpoint):
                        return update.main(['--checkpoint-only'])
                runs = [self.child(work) for _ in range(4)]
                codes = [os.waitstatus_to_exitcode(os.waitpid(run, 0)[1]) for run in runs]
                self.assertIn(0, codes)
                self.assertFalse(lock.exists())
            lines = log.read_text().splitlines()
            for begin, end in zip(lines[::2], lines[1::2], strict=True):
                self.assertEqual((begin.split()[0], end), ('begin', 'end ' + begin.split()[1]))

    def test_leftovers_go_at_the_start_and_only_with_the_lock_of_the_updates(self):
        with self.database() as lock, patch.object(update, 'create_checkpoint', return_value='entry.conf'):
            local = lock.with_name('local')
            local.mkdir()
            (local / 'record').touch()
            mine, other = update.CACHE / 'kazeni-lists-ab_c1234', update.CACHE / 'pacman'
            for folder in (mine / 'sync', other):
                folder.mkdir(parents=True)
                (folder / 'x').touch()
            (mine / 'local').symlink_to(local)
            link = update.CACHE / 'kazeni-lists-link'
            link.symlink_to(other)
            lock.write_text(f'kazeni-update {UUID} 1 1\n')
            with update.UPDATE_LOCK.open('a') as running, redirect_stderr(io.StringIO()) as output:
                fcntl.flock(running, fcntl.LOCK_EX)
                self.assertEqual(update.main(['--checkpoint-only']), 1)
                self.assertIn('Another Kazeni update is in progress', output.getvalue())
                self.assertTrue(lock.exists() and (mine / 'sync/x').exists())
            with redirect_stdout(io.StringIO()):
                self.assertEqual(update.main(['--checkpoint-only']), 0)
            self.assertFalse(lock.exists() or mine.exists())
            self.assertTrue(link.is_symlink() and (other / 'x').exists() and (local / 'record').exists())

    def test_checkpoint_error_releases_database_lock(self):
        with tempfile.TemporaryDirectory() as work:
            lock = Path(work) / 'db.lck'
            with patch.object(update, 'DB_LOCK', lock), self.assertRaises(RuntimeError):
                with update.package_db_lock():
                    self.assertTrue(lock.is_file())
                    raise RuntimeError('checkpoint failed')
            self.assertFalse(lock.exists())


class GraphicsTests(unittest.TestCase):
    def test_detection_uses_any_accessible_render_node(self):
        with tempfile.TemporaryDirectory() as work:
            drm = Path(work) / 'sys'
            dev = Path(work) / 'dev'
            drm.mkdir()
            dev.mkdir()
            with patch.object(hardware, 'DRM', drm), patch.object(hardware, 'DEV_DRI', dev):
                (drm / 'renderD129').touch()
                self.assertEqual(hardware.graphics_mode(), 'software')
                (dev / 'renderD129').touch()
                self.assertEqual(hardware.graphics_mode(), 'accelerated')

    def test_graphics_boot_override_with_accessible_render_node(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            drm = root / 'sys'
            dev = root / 'dev'
            drm.mkdir()
            dev.mkdir()
            (drm / 'renderD128').touch()
            (dev / 'renderD128').touch()
            cmdline = root / 'cmdline'
            cmdline.write_text('rw kazeni.graphics=software quiet')
            with patch.object(hardware, 'DRM', drm), patch.object(hardware, 'DEV_DRI', dev), \
                    patch.object(hardware, 'KERNEL_CMDLINE', cmdline):
                self.assertEqual(hardware.graphics_mode(), 'software')
                cmdline.write_text('rw quiet')
                self.assertEqual(hardware.graphics_mode(), 'accelerated')

    def test_pci_graphics_driver_detection(self):
        for vendor, name, drivers in (
            ('0x1002', 'AMD', ('amdgpu', 'radeon')),
            ('0x10de', 'NVIDIA', ('nouveau', 'nvidia')),
            ('0x8086', 'Intel', ('i915', 'xe')),
        ):
            with self.subTest(vendor=vendor):
                self.assertEqual(hardware.gpu_vendor(vendor), name)
                self.assertEqual(hardware.gpu_driver_status(vendor, 'vfio-pci'), 'no native graphics driver')
                for driver in drivers:
                    self.assertEqual(hardware.gpu_driver_status(vendor, driver), 'kernel driver active')

    def run_profile(self, graphics, result):
        profile = ROOT / 'iso/airootfs/etc/profile.d/kazeni-live.sh'
        return subprocess.check_output(
            ['bash', '-c', '''
                id() { echo 1000; }
                tty() { echo /dev/tty1; }
                kazeni-hardware() { echo "$GRAPHICS"; }
                systemd-cat() {
                    printf 'attempt=%s\n' "${LIBGL_ALWAYS_SOFTWARE:-0}"
                    if [ "${LIBGL_ALWAYS_SOFTWARE:-0}" = 0 ]; then
                        return "$FIRST_RESULT"
                    fi
                    return 1
                }
                unset WAYLAND_DISPLAY LIBGL_ALWAYS_SOFTWARE
                . "$1"
             ''', 'profile-test', profile],
            text=True, env={**os.environ, 'GRAPHICS': graphics, 'FIRST_RESULT': str(result)},
        )

    def test_failed_accelerated_session_retries_software_once(self):
        self.assertEqual(self.run_profile('accelerated', 1).count('attempt='), 2)
        self.assertIn('attempt=1', self.run_profile('accelerated', 1))

    def test_clean_exit_does_not_restart_the_desktop(self):
        self.assertNotIn('attempt=1', self.run_profile('accelerated', 0))

    def test_no_render_node_starts_in_software_mode(self):
        log = self.run_profile('software', 0)
        self.assertIn('attempt=1', log)
        self.assertNotIn('attempt=0', log)
