#!/usr/bin/env python3
"""Boot two disposable Kazeni hosts around a suspended nested KVM desktop."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni.controller import IMAGE

# Only the disposable outer guest runs this script. It sees a read-only script
# disk and a private ext4 image. The low-space option exports only the ISO.
PAYLOAD = r"""set -eu
exec >/dev/ttyS0 2>&1
disk=/dev/disk/by-id/virtio-kazeni-rehearsal
test -b "$disk"
test "$(blockdev --getsize64 "$disk")" = 9663676416
mount "$disk" /mnt
if ! test -e /mnt/guest.iso; then
    mkdir -p /mnt/media
    modprobe 9pnet_virtio
    mount -t 9p -o ro,trans=virtio,version=9p2000.L,msize=1048576 kazeni-media /mnt/media
    ln -sf media/guest.iso /mnt/guest.iso
fi
if grep -qw svm /proc/cpuinfo; then modprobe kvm_amd; else modprobe kvm_intel; fi
usermod -aG kvm live
chown live:live /mnt
test -s /mnt/guest.iso
test -c /dev/kvm
runuser -u live -- python -u - <<'END'
import json
import os
from pathlib import Path
import subprocess
import sys
import time

base = Path('/mnt')
os.chdir(base)
sys.path.insert(0, '/mnt/app' if Path('app').is_dir() else '/opt/kazeni')
from kazeni.mission import Mission
from kazeni import objective_backlog, objective_queue, objectives, scheduler

boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
print("Outer Linux boot", boot)
repo = base / 'daylight'
proof = base / 'proof'
if not proof.exists():
    subprocess.run(['git', 'init', '-q', repo], check=True)
    subprocess.run(['git', '-C', repo, '-c', 'user.name=Kazeni', '-c', 'user.email=test@example.invalid',
                    'commit', '-qm', 'Start', '--allow-empty'], check=True)
mission = Mission(repo, base / 'guest.iso', base / 'state')
scheduler.set_profile(base / 'state', 'dedicated')


def wait(state):
    last = None
    until = time.monotonic() + 1300
    while time.monotonic() < until:
        status = mission._owner.status(key)
        if last != status['state']:
            print("Trial", status['state'], status.get('waiting'))
            last = status['state']
        if last == state:
            return status
        if last == 'closed' or status.get('suspend_error'):
            break
        time.sleep(1)
    for name in ('worker.log', 'vm/qemu.log', 'vm/serial'):
        path = mission._owner.path(key) / name
        if path.exists():
            print(path.read_text(errors='replace')[-1000:])
    raise RuntimeError(status)


if not proof.exists():
    backlog = objective_backlog.status(mission)
    objective_backlog.update(mission, backlog['revision'], 'pause')
    settings = dict(title='Persist pending work', goal='Check the project', assignments=[],
                    strategy='sequence', minutes=10, turns=6, queue=True, provider='local', model='trial')
    reviewed = objectives.plan(mission, **settings)['token']
    queued = objectives.start(mission, reviewed, **settings)['session']
    assert objectives.detail(mission, queued)['state'] == 'queued'
    key = mission.launch('coding', 'Host reboot', 2700)['id']
    wait('running')
    result = mission.execute(key, 'echo saved > /tmp/tab && cat /proc/sys/kernel/random/boot_id')
    guest = result['output'].strip()
    assert result['exit_code'] == 0 and guest
    mission.suspend(key)
    saved = wait('suspended')
    proof.write_text(json.dumps([boot, key, guest, saved['expires_at'], queued]))
    os.sync()
    print('KAZENI_HOST_SAVED', guest)
else:
    old, key, guest, expiry, queued = json.loads(proof.read_text())
    assert old != boot
    backlog = objective_backlog.status(mission)
    assert backlog['paused'] and [item['session'] for item in backlog['items']] == [queued]
    assert not objective_queue.tick(mission._owner.tasks / 'objectives')
    assert objectives.detail(mission, queued)['state'] == 'queued'
    assert not (mission._owner.tasks / queued).exists()
    objectives.cancel(mission, queued)
    assert objectives.detail(mission, queued)['state'] == 'cancelled'
    assert not objective_backlog.update(mission, objective_backlog.status(mission)['revision'],
                                        'resume')['paused']
    print('KAZENI_HOST_BACKLOG_PASS')
    assert mission._owner.status(key)['state'] == 'suspended'
    mission.suspend(key, resume=True)
    restored = wait('running')
    assert restored['expires_at'] == expiry
    result = mission.execute(key, 'test "$(cat /tmp/tab)" = saved && cat /proc/sys/kernel/random/boot_id')
    assert result['exit_code'] == 0 and result['output'].strip() == guest, result
    mission.finish(key)
    assert wait('closed')['outcome'] == 'success'
    print('KAZENI_HOST_REBOOT_PASS', guest)
END
sync
exit 0
"""


def exercise(image, work, output, checkout, share_iso, scratch, memory):
    disk = work / "disk"
    disk.mkdir()
    if checkout:
        shutil.copytree(ROOT / "kazeni", disk / "app/kazeni", ignore=shutil.ignore_patterns("__pycache__"))
    media = []
    if share_iso:
        # A fresh directory containing just one hard link, never the build
        # directory, repository or project state. The outer guest can only read.
        (work / "media").mkdir()
        try:
            os.link(image, work / "media/guest.iso")
        except PermissionError as exc:
            raise PermissionError("--share-iso requires a personal copy of the ISO you can hard-link") from exc
        media = ["-virtfs", "local,path=media,mount_tag=kazeni-media,security_model=none,readonly=on"]
    else:
        shutil.copyfile(image, disk / "guest.iso")
    drive = scratch / "trial.raw"
    with drive.open("xb") as file:
        file.truncate(9 * 1024**3)
    subprocess.run([shutil.which("mkfs.ext4") or "/usr/sbin/mkfs.ext4", "-F", "-q", "-d", "disk",
                    drive], check=True, cwd=work)
    shutil.rmtree(disk)
    (work / "payload").write_bytes(PAYLOAD.encode().ljust(16384, b"\0"))
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", image,
                    "-extract", "/kazeni/boot/x86_64", "boot", "-extract", "/loader/entries", "entries"],
                   check=True, cwd=work)
    options = next(line[8:] for file in sorted((work / "entries").glob("*.conf"))
                   for line in file.read_text().splitlines() if line.startswith("options "))
    append = (options + ' console=ttyS0,115200 systemd.run="/usr/bin/bash /dev/disk/by-id/virtio-kazeni-script"'
              ' systemd.run_success_action=poweroff systemd.run_failure_action=poweroff')
    for stage, marker in (("first", "KAZENI_HOST_SAVED"), ("second", "KAZENI_HOST_REBOOT_PASS")):
        log = output / (stage + ".log")
        print(f"Starting host boot {stage}. Serial output in {log}", flush=True)
        with log.open("xb") as serial:
            # A host without swap needs 5 GiB available to start the inner desktop.
            # File-backed RAM allows reclaim on small hosts. Never reuse this
            # memory across boots. Only trial.raw can carry the guest state.
            subprocess.run([
                "qemu-system-x86_64", "-machine", "q35,accel=kvm,memory-backend=hostmem",
                "-object", "memory-backend-file,id=hostmem,size=6656M,share=on,mem-path="
                + str(memory / "memory.bin").replace(",", ",,"),
                "-cpu", "host", "-smp", "4", "-m", "6656M", "-no-user-config", "-nodefaults",
                "-serial", "stdio", "-display", "none", "-nic", "none", "-no-reboot",
                "-kernel", "boot/vmlinuz-linux", "-initrd", "boot/initramfs-linux.img", "-append", append,
                "-drive", "file=" + str(image).replace(",", ",,") + ",format=raw,media=cdrom,readonly=on",
                "-drive", "file=payload,format=raw,if=none,id=script,readonly=on",
                "-device", "virtio-blk-pci,drive=script,serial=kazeni-script",
                "-drive", "file=" + str(drive).replace(",", ",,") + ",format=raw,if=none,id=scratch",
                "-device", "virtio-blk-pci,drive=scratch,serial=kazeni-rehearsal",
                "-device", "virtio-rng-pci", *media], check=True, timeout=1600, cwd=work,
                stdout=serial, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        (memory / "memory.bin").unlink()
        if marker.encode() not in log.read_bytes():
            raise RuntimeError(f"Missing {marker}. See {log}")
        print(marker, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=IMAGE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--checkout", action="store_true", help="Stage the local controller instead of the ISO copy")
    parser.add_argument("--share-iso", action="store_true",
                        help="Save disk space by exposing only the ISO read-only over virtio-9p")
    parser.add_argument("--scratch-dir", type=Path, help="Parent directory for the temporary ext4 image")
    parser.add_argument("--memory-dir", type=Path, help="Parent directory for the temporary guest RAM file")
    args = parser.parse_args()
    args.output.mkdir(mode=0o700, parents=True)
    with tempfile.TemporaryDirectory(dir=args.output) as tmp, \
            tempfile.TemporaryDirectory(dir=args.scratch_dir or args.output) as scratch, \
            tempfile.TemporaryDirectory(dir=args.memory_dir or args.output) as memory:
        exercise(args.image.resolve(strict=True), Path(tmp), args.output, args.checkout, args.share_iso,
                 Path(scratch).resolve(), Path(memory).resolve())
