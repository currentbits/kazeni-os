#!/usr/bin/env python3
"""Exercise the development Setup preview with a provisioned Windows CI image.

Use a trusted 0.59 live ISO and the standard 32 GiB Windows test fixture. No
host block devices, loop mounts or network. QEMU opens the base read-only.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import vm, windows  # noqa: E402

GIB = 1024**3
GUEST = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, "/usr/share/kazeni")
import setup_ui as ui

def counters():
    stats = Path("/sys/class/block/vda/stat").read_text().split()
    return [int(stats[i]) for i in (4, 6, 11, 13)]

before = counters()
app = ui.QApplication([])
window = ui.SetupWindow()
window.show()
window.scan()
end = time.monotonic() + 85
while window.process is not None and time.monotonic() < end:
    app.processEvents()
    time.sleep(.02)
assert window.process is None and len(window.disks) == 1, (window.failure, window.hidden)
disk = window.disks[0]
assert disk["path"] == "/dev/vda" and disk["serial"] == "kazeni-preview"
window.disk.setCurrentIndex(1)
window.alongside.click()
app.processEvents()
assert window.page == "alongside"
reason, existing, proposed = ui.alongside_layout(disk)
labels = "\n".join(label.text() for label in window.form.widget().findChildren(ui.QLabel))
print("Preview", reason or "fits", [p["size"] for p in proposed])
assert len(existing) == 3 and "Windows basic data" in labels, reason
if sys.argv[1] == "full":
    assert "24 GiB" in reason and reason in labels and not proposed
    assert "After" not in labels
else:
    assert not reason and "Kazeni EFI" in labels and "Kazeni system" in labels
    assert [p["size"] for p in proposed] == [2 * 2**30, 30 * 2**30]
    assert proposed[0]["start"] == existing[-1]["start"] + existing[-1]["size"]
    assert window.preview_encrypt.isChecked()
    window.preview_encrypt.click()
window.back.click()
assert window.page == "disk" and not window.disk.currentIndex() and not window.next.isEnabled()
window.disk.setCurrentIndex(1)
window.alongside.click()
window.cancel.click()
app.processEvents()
assert not window.isVisible() and window.operation == "list"
assert before == counters() == [0, 0, 0, 0], (before, counters())
print("KAZENI_PREVIEW_OK", sys.argv[1])
"""


def run(work, *args):
    return subprocess.run(args, cwd=work, check=True, capture_output=True, timeout=60).stdout


def expanded(work, image):
    """Relocate just the GPT on a temporary backing layer, preserving all entries."""
    size = json.loads(run(work, "qemu-img", "info", "-f", "qcow2", "--output=json", image))["virtual-size"]
    if size != 32 * GIB:
        raise ValueError("Expected the 32 GiB Windows test fixture")
    run(work, "qemu-img", "dd", "-f", "qcow2", "-O", "raw", f"if={image}", "of=gpt.raw", "bs=512", "count=34")
    gpt = work / "gpt.raw"
    original = gpt.read_bytes()
    if (original[512:520] != b"EFI PART" or struct.unpack_from("<Q", original, 544)[0] != size // 512 - 1
            or struct.unpack_from("<QII", original, 584) != (2, 128, 128)
            or any(original[1024 + 3 * 128:]) or any(
                not 34 <= start <= end < size // 512 - 33
                for start, end in (struct.unpack_from("<QQ", original, 1056 + i * 128) for i in range(3)))):
        raise ValueError("Unexpected Windows test disk geometry")
    larger = size + 32 * GIB
    with gpt.open("r+b") as sparse:
        sparse.truncate(larger)
    # sgdisk reconstructs the missing backup from the primary in the sparse file.
    sgdisk = shutil.which("sgdisk") or "/usr/sbin/sgdisk"
    run(work, sgdisk, "-e", gpt)
    with gpt.open("rb") as sparse:
        head = sparse.read(34 * 512)
        sparse.seek(-33 * 512, 2)
        tail = sparse.read()
    if head[1024:] != original[1024:] or tail[:-512] != original[1024:]:
        raise RuntimeError("GPT relocation changed Windows partitions")
    (work / "front").write_bytes(head)
    (work / "end").write_bytes(tail)
    run(work, "qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", image, "room.qcow2", str(larger))
    run(work, "qemu-io", "-f", "qcow2", "-c", f"write -s front 0 {len(head)}",
        "-c", f"write -z {size - len(tail)} {len(tail)}",
        "-c", f"write -s end {larger - len(tail)} {len(tail)}", "room.qcow2")
    return work / "room.qcow2"


def payload(case):
    lines = ["set -eu", "exec >/dev/ttyS0 2>&1", "udevadm settle"]
    for src, dst in (("iso/airootfs/usr/local/bin/kazeni-install", "/usr/local/bin/kazeni-install"),
                     ("desktop/setup_ui.py", "/usr/share/kazeni/setup_ui.py")):
        digest = hashlib.sha256((ROOT / src).read_bytes()).hexdigest()
        lines.append(f"echo '{digest}  {dst}' | sha256sum -c -")
    lines.extend(["runuser -u live -- env HOME=/home/live QT_QPA_PLATFORM=offscreen "
                  f"python -I -u - {case} <<'CHECK'", GUEST, "CHECK", "exit 0", ""])
    data = "\n".join(lines).encode()
    return data + b"\n" * (-len(data) % 512)


def overlay(work, base, template):
    shutil.copyfile(template, work / "vars.fd")
    run(work, "qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", base, "disk.qcow2")


def preview(work, image, case, options, code, log):
    (work / "payload").write_bytes(payload(case))
    append = (options + ' console=ttyS0,115200 systemd.run="/usr/bin/bash /dev/disk/by-id/virtio-kazeni-script"'
              ' systemd.run_success_action=poweroff systemd.run_failure_action=poweroff')
    print(f"Testing {case}. See {log}", flush=True)
    with log.open("xb") as serial:
        subprocess.run([
            "qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "2", "-m", "2560M",
            "-no-user-config", "-nodefaults", "-serial", "stdio", "-display", "none", "-nic", "none", "-no-reboot",
            "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={vm.drive_file(code)}",
            "-drive", "if=pflash,unit=1,format=raw,file=vars.fd",
            "-kernel", "boot/vmlinuz-linux", "-initrd", "boot/initramfs-linux.img", "-append", append,
            "-drive", f"file={vm.drive_file(image)},format=raw,media=cdrom,readonly=on",
            "-drive", "file=disk.qcow2,format=qcow2,if=none,id=target",
            "-device", "virtio-blk-pci,drive=target,serial=kazeni-preview",
            "-drive", "file=payload,format=raw,if=none,id=script,readonly=on",
            "-device", "virtio-blk-pci,drive=script,serial=kazeni-script",
            "-device", "virtio-rng-pci"], check=True, cwd=work, stdout=serial, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, timeout=300)
    extents = json.loads(run(work, "qemu-img", "map", "-f", "qcow2", "--output=json", "disk.qcow2"))
    if not extents or any(e["depth"] == 0 and e["present"] for e in extents):
        raise RuntimeError("A preview layer has guest data or zero extents")
    if f"KAZENI_PREVIEW_OK {case}".encode() not in log.read_bytes():
        raise RuntimeError(f"Preview failed. See {log}")
    print(f"{case} passed with no writes or discards and an empty overlay", flush=True)


def boot_windows(work, code):
    print("Checking Windows boot on a fresh layer over the preview disk", flush=True)
    guest = subprocess.Popen(windows.arguments(code, False), cwd=work, stdin=subprocess.DEVNULL)
    deadline = time.monotonic() + 300

    def check():
        if guest.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("Windows did not start")

    try:
        while not (work / "qga").exists():
            check()
            time.sleep(.1)
        with vm.channel(work, "qga") as sock:
            agent = windows.Agent(sock, check)
            windows.handshake(agent)
            print(windows.inspect(agent)["platform"], "booted")
    finally:
        vm.stop(guest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path)
    parser.add_argument("windows", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    iso, base = args.iso.resolve(strict=True), args.windows.resolve(strict=True)
    if not iso.is_file():
        parser.error("Use a regular live ISO file")
    windows.check_image(base)
    code, template = vm.find_firmware()
    args.output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=args.output.resolve()) as directory:
        work = Path(directory)
        run(work, "xorriso", "-osirrox", "on", "-indev", iso,
            "-extract", "/kazeni/boot/x86_64", "boot", "-extract", "/loader/entries", "entries")
        options = next(line[8:] for file in sorted((work / "entries").glob("*.conf"))
                       for line in file.read_text().splitlines() if line.startswith("options "))
        for case, parent in (("full", base), ("room", expanded(work, base))):
            overlay(work, parent, template)
            preview(work, iso, case, options, code, args.output / f"{case}.log")
            (work / "disk.qcow2").rename(work / f"{case}-checked.qcow2")
        overlay(work, work / "room-checked.qcow2", template)
        boot_windows(work, code)


if __name__ == "__main__":
    # Let subprocess and temporary directory cleanup run on job cancellation.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()
