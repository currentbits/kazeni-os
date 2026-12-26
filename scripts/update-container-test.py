#!/usr/bin/env python3
"""Interrupt and mislead the real updater and the real pacman, in disposable containers.

Each trial gets its own container of the pinned Arch image. Small pretend packages take the place of Arch and
Kazeni, so the trials need the internet only for a few tools. Checkpoints need a real installation: `make
update-live-test` tries those, a real kernel update and the start of a repaired system.

Run it with `make update-container-test`. It ends with PASS, or with the first trial that failed.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
UPDATE, STORE = "/usr/local/bin/kazeni-update", "/usr/local/bin/kazeni-store-action"
WORK, ARCH, KAZENI = Path("/root/trial"), Path("/srv/arch"), Path("/srv/kazeni")
MARKER, LOCK = Path("/var/lib/kazeni/unfinished"), Path("/var/lib/pacman/db.lck")
PACKAGES = ("la", "lb", "lc")
FIRST = ("linux", "1-1")  # The kernel that most trials keep.
latest = 0  # The version that the pretend Arch offers.
MENU = "kazeni-recovery-trial.conf"
ROOT_FILE = Path("/root/root-system")  # Which system findmnt reports.
RECORDS = Path("/var/lib/kazeni/records")


# On this computer -----------------------------------------------------------

def build_image(engine):
    """The pinned image with the tools of the trials. It is made once, and only its name is kept."""
    image = re.search(r"^image=(\S+)$", (ROOT / "scripts/build-iso").read_text(), re.M)[1]
    steps = (f"FROM {image}\nRUN echo 'Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch' > /etc/pacman.d/mirrorlist "
             "&& pacman -Syu --noconfirm --needed python mkinitcpio sudo >/dev/null && rm -f /var/cache/pacman/pkg/*\n")
    built = subprocess.run([engine, "build", "--quiet", "-"], input=steps, stdout=subprocess.PIPE, text=True, check=True)
    return built.stdout.split()[-1]


def start(engine, image, trial):
    return subprocess.run([engine, "run", "--rm", "--init", "--mount", f"type=bind,src={ROOT},dst=/src,readonly", image,
                           "python", "-B", f"/src/scripts/{Path(__file__).name}", trial],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


# In the container -----------------------------------------------------------

def run(*command, **options):
    return subprocess.run([str(part) for part in command], check=True, capture_output=True, text=True, **options).stdout


def require(condition, message, output=""):
    if not condition:
        raise RuntimeError(f"{message}\n{output}")


def gpg(*args, home="/root/keys"):
    return run("gpg", "--homedir", home, "--batch", "--quiet", "--yes", "--passphrase", "", "--pinentry-mode", "loopback", *args)


def fingerprints(name, home="/root/keys"):
    return re.findall(r"^fpr:+([0-9A-F]{40}):", gpg("--with-colons", "--list-keys", name, home=home), re.M)


def package(name, version, files, target, key, depends=()):
    """Write a package without makepkg. The mtree file is what pacman -Qkk compares."""
    folder = WORK / "build"
    shutil.rmtree(folder, ignore_errors=True)
    for path, content in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_bytes(content)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".PKGINFO").write_text(f"pkgname = {name}\npkgbase = {name}\npkgver = {version}\npkgdesc = trial\nurl = -\n"
                                     "builddate = 1\npackager = trial\nsize = 1\narch = any\n"
                                     + "".join(f"depend = {item}\n" for item in depends))
    names = [".PKGINFO", *sorted(path.name for path in folder.iterdir() if path.name[0] != ".")]
    run("bsdtar", "-czf", ".MTREE", "--format=mtree", "--uid", "0", "--gid", "0",
        "--options=!all,use-set,type,uid,gid,mode,time,size,sha256,link", *names, cwd=folder)
    path = target / f"{name}-{version}-any.pkg.tar.zst"
    run("bsdtar", "--zstd", "--uid", "0", "--gid", "0", "-cf", path, ".MTREE", *names, cwd=folder)
    gpg("--local-user", key, "--detach-sign", path)


def many_files(name, version, count):
    """Enough files that a trial can stop pacman between the first and the last one."""
    return {f"usr/share/{name}/{index}": f"{name} {version} {index}\n".encode() * 200 for index in range(count)}


def kernel(version, name="linux"):
    """What mkinitcpio reads of a kernel: its version, at the place that the header names."""
    image = bytearray(4096)
    image[514:518] = b"HdrS"
    image[526:528] = (1024).to_bytes(2, "little")
    text = f"7.{version}.0-trial (trial@trial) #1\0".encode()
    image[1536:1536 + len(text)] = text
    folder = f"usr/lib/modules/7.{version}.0-trial"
    return {f"{folder}/vmlinuz": bytes(image), f"{folder}/pkgbase": f"{name}\n".encode(), f"{folder}/modules.order": b"",
            f"{folder}/modules.builtin": b"", f"{folder}/modules.builtin.modinfo": b""}


def publish(folder, name, key):
    for path in folder.glob(f"{name}.*"):
        path.unlink()
    run("repo-add", "--quiet", folder / f"{name}.db.tar.gz", *sorted(folder.glob("*.zst")))
    for kind in ("db", "files"):
        (folder / f"{name}.{kind}").unlink()
        (folder / f"{name}.{kind}.tar.gz").rename(folder / f"{name}.{kind}")
    if key:
        for kind in ("db", "files"):
            gpg("--local-user", key, "--detach-sign", folder / f"{name}.{kind}")


def arch(version, *more):
    """Let the pretend Arch offer one version of its packages. ``more`` has (name, version, files)."""
    global latest
    latest = version
    shutil.rmtree(ARCH, ignore_errors=True)
    ARCH.mkdir(parents=True)
    for name in PACKAGES:
        package(name, f"{version}-1", many_files(name, version, 4000 if name == "la" else 10), ARCH, "arch")
    for row in more:
        package(*row, ARCH, "arch")
    publish(ARCH, "core", None)
    for path in list(ARCH.glob("core.*")):
        shutil.copy(path, path.with_name(path.name.replace("core", "extra")))


def kazeni(version, key="kazeni", *more, main="kazeni"):
    """Publish a pretend Kazeni, signed with one key of the owner."""
    shutil.rmtree(KAZENI, ignore_errors=True)
    KAZENI.mkdir(parents=True)
    for name in ("kazeni", "kazeni-desktop"):
        package(name, version, {f"usr/share/{name}/version": version.encode()}, KAZENI, key)
    for row in more:
        package(*row, KAZENI, key)
    publish(KAZENI, "kazeni", key)
    show_key(main)


def show_key(main="kazeni"):
    (KAZENI / "kazeni.asc").write_text(gpg("--armor", "--export-options", "export-minimal", "--export", main))


def hook(name, command, target):
    folder = Path("/etc/pacman.d/hooks")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.hook").write_text(
        f"[Trigger]\nType = Path\nOperation = Install\nOperation = Upgrade\nTarget = {target}\n"
        f"[Action]\nDescription = {name}...\nWhen = PostTransaction\nExec = {command}\n")


def terminal(command, *replies, timeout=120):
    """Run a command in a terminal of its own. Each reply is (text to wait for, keys or a function).

    A function gets the process and the terminal, and can close the terminal by returning True."""
    pid, screen = pty.fork()
    if pid == 0:
        os.execvp(command[0], command)
    output, position, replies, end, closed = "", 0, list(replies), time.monotonic() + timeout, False
    while True:
        require(time.monotonic() < end, f"{command} waits for ever. Not seen: {replies[:1]}", output)
        if not closed and select.select([screen], [], [], 0.05)[0]:
            try:
                output += os.read(screen, 65536).decode(errors="replace")
            except OSError:
                break
        if closed:
            break
        if replies and (found := output.find(replies[0][0], position)) >= 0:
            position = found + len(replies[0][0])
            keys = replies.pop(0)[1]
            if callable(keys):
                closed = bool(keys(pid))
                if closed:
                    os.close(screen)
            else:
                if keys != "\x03":
                    time.sleep(0.3)  # Pacman drops what was typed before its question is complete.
                os.write(screen, keys.encode())
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    if not closed:
        os.close(screen)
    require(not replies, f"{command} never said {[text for text, _ in replies]}", output)
    return status, output.replace("\r\n", "\n")


YES = ("Proceed with installation? [Y/n]", "\n")


def update(*replies, status=0, says=(), **options):
    ended, output = terminal([UPDATE], *replies, **options)
    require(ended == status, f"The updater ended with {ended}, not {status}", output)
    for text in says:
        require(text in " ".join(output.split()), f"Missing: {text}", output)
    return output


def newer(*more):
    arch(latest + 1, (*FIRST, kernel(1)), *more)


def whole(version=None):
    """The packages of the pretend Arch are complete, and nothing is left behind."""
    version = version or latest
    listed = dict(line.split() for line in run("pacman", "-Q").splitlines())
    require(all(listed[name] == f"{version}-1" for name in PACKAGES), "Another version is installed", str(listed))
    result = subprocess.run(["pacman", "-Qkk", *PACKAGES], capture_output=True, text=True)
    require(result.returncode == 0, "A package is not complete", result.stdout + result.stderr)
    require(not MARKER.exists() and not LOCK.exists(), "The marker or the lock is still there")


def boots(version):
    require(Path("/boot/vmlinuz-linux").read_bytes() == Path(f"/usr/lib/modules/7.{version}.0-trial/vmlinuz").read_bytes(),
            "The kernel in /boot is not the installed one")
    require(f"usr/lib/modules/7.{version}.0-trial/" in run("lsinitcpio", "-l", "/boot/initramfs-linux.img"),
            "The boot image is for another kernel")


def store(action, *names):
    result = json.loads(subprocess.run([STORE, "plan", action, *names], capture_output=True, text=True).stdout)
    return result.get("error") or [item["name"] for item in result["packages"]]


def prepare():
    """An installed system, as far as the updater can see. Only the checkpoint and the disks are pretended."""
    for path in ("/root/keys", "/root/trial"):
        Path(path).mkdir(mode=0o700)
    for name in ("arch", "kazeni"):
        gpg("--quick-generate-key", f"{name}@localhost", "ed25519", "sign", "1d")
    text = Path("/src/desktop/kazeni-update").read_text()
    mark = "\nif __name__ == '__main__':\n"
    require(text.count(mark) == 1, "The updater has another end")
    text = text.replace(mark, f"\ncreate_checkpoint = lambda _: {MENU!r}\nFETCH_SECONDS, PACKAGE_SECONDS = 5, 6\n{mark}")
    text = text.replace("Path('/sys/firmware/efi')", "Path('/root')")
    Path(UPDATE).write_text(text)
    ROOT_FILE.write_text("btrfs /@ 00000000-0000-0000-0000-000000000000\n")
    Path("/usr/local/bin/findmnt").write_text(f'#!/bin/bash\n[[ ${{!#}} == /boot ]] && echo vfat || cat {ROOT_FILE}\n')
    os.chmod("/usr/local/bin/findmnt", 0o755)
    Path("/boot/loader/entries").mkdir(parents=True)
    Path("/boot/loader/entries", MENU).touch()
    for name in ("kazeni-migrate", "kazeni-store-action"):
        shutil.copy(f"/src/desktop/{name}", f"/usr/local/bin/{name}")
    for name in ("kazeni-update", "kazeni-migrate", "kazeni-store-action"):
        os.chmod(f"/usr/local/bin/{name}", 0o755)
    shutil.copytree("/src/kazeni", "/opt/kazeni/kazeni")
    Path("/opt/kazeni/out").mkdir()
    release = Path("/src/packaging/system/etc/os-release").read_text().replace("@VERSION@", "0.51.0")
    Path("/etc/os-release").unlink()  # A link to the file of Arch.
    Path("/etc/os-release").write_text(release)
    Path("/etc/kazeni-installed").write_text("0.51.0\n")
    Path("/etc/mkinitcpio.conf.d").mkdir(exist_ok=True)
    Path("/etc/mkinitcpio.conf.d/trial.conf").write_text("HOOKS=(base)\n")
    run("pacman-key", "--init")
    (WORK / "arch.asc").write_text(gpg("--armor", "--export", "arch"))
    run("pacman-key", "--add", WORK / "arch.asc")
    run("pacman-key", "--lsign-key", fingerprints("arch")[0])
    # The image leaves out manuals and translations, and says so here.
    kept = "".join(line for line in Path("/etc/pacman.conf").read_text().splitlines(True) if line.startswith("NoExtract"))
    Path("/etc/pacman.conf").write_text(f"[options]\n{kept}Architecture = auto\nDisableSandbox\nSigLevel = Required DatabaseOptional\n"
                                        f"[core]\nServer = file://{ARCH}\n[extra]\nServer = file://{ARCH}\n")
    kazeni("0.51.0-1")
    arch(1, ("linux", "1-1", kernel(1)))
    for path in Path("/var/lib/pacman/sync").iterdir():
        path.unlink()
    run("pacman", "-Sy", "--noconfirm", *PACKAGES, "linux")
    run("pacman", "-Udd", "--noconfirm", *KAZENI.glob("*.zst"),  # Their key is not trusted yet.
        "--config", "/dev/stdin", input="[options]\nArchitecture = auto\nDisableSandbox\nLocalFileSigLevel = Never\n")
    boots(1)


def kill(_=None):
    """The power is cut."""
    subprocess.run(["pkill", "-KILL", "-f", "^pacman|kazeni-(update|store-action)"], check=False)


def interrupted():
    """Ctrl+C while packages are installed"""
    arch(2)
    output = update(YES, ("upgrading la", "\x03"), ("[Y/n]", "n\n"), status=1,
                    says=("Pacman was interrupted", "Nothing was repaired", "Do not restart", MENU))
    require("upgrading lc" not in output, "Pacman was not interrupted in time", output)
    status, output = terminal([UPDATE, "--checkpoint-only"])
    require(status == 1 and "would save an incomplete system" in output, "A checkpoint was offered", output)
    require("did not finish" in store("install", "la"), "The Store must refuse")
    update(("Repair it now? [Y/n]", "\n"), YES, says=("Repaired.",))
    whole(2)


def second_attempt():
    """Pacman was killed, and its owner tried it again before the updater"""
    arch(2)
    hook("80-seen", "/bin/touch /root/seen", "usr/share/la/*")
    terminal(["pacman", "-Syu"], YES, ("Arming", kill))
    Path("/root/seen").unlink(missing_ok=True)
    require(LOCK.exists(), "Pacman was not killed in time")
    Path("/usr/share/lb/3").write_text("")  # A power cut can do this.
    again = subprocess.run(["pacman", "-Syu", "--noconfirm"], capture_output=True, text=True)
    require("unable to lock database" in again.stderr, "The second attempt should have failed", again.stderr)
    update((QUESTION, "\n"), YES, says=("These packages are not complete: lb", "Repaired."))
    whole(2)
    require(Path("/root/seen").exists(), "The last steps did not run again")


def killed_when(name, ready):
    """The power is cut while pacman unpacks a package, as soon as ``ready`` says so."""
    def wait(_):
        end = time.monotonic() + 60
        while not ready() and time.monotonic() < end:
            time.sleep(0.001)
        kill()
    terminal([UPDATE], YES, (f"upgrading {name}", wait))
    require(MARKER.exists() and LOCK.exists(), "Pacman was not killed in time")


def special_names():
    """Files with unusual names, such as those of systemd, are replaced after a kill too"""
    names = ("system-systemd\\x2dcryptsetup.slice", "with space", "of,comma", "f\u00fcr", "a[b]*", "tab\there", "\\", "!no", "#no")
    # The archive has /opt before /usr, so pacman is still busy when these files are there.
    files = {f"opt/{folder}/{name}": b"x" for name in names for folder in ("zz", "z [1]")}
    newer(("special", "1-1", {}))
    run("pacman", "-Syu", "--noconfirm", "special")
    newer(("special", "2-1", files | many_files("special", 2, 4000)))
    killed_when("special", lambda: all(Path("/", name).exists() for name in files))
    mine = Path("/opt/zz/mine")
    mine.write_text("mine")
    update((QUESTION, "\n"), YES, says=("These packages are not complete: special", "Repaired."))
    whole()
    require(installed("special") == "2-1" and mine.read_text() == "mine", "The package is not back, or a foreign file is gone")
    run("pacman", "-Qkk", "special")


def many_begun_files():
    """A killed package with more files than fit into one command"""
    folder, count = "usr/share/icons/huge", 9000
    files = {f"{folder}/{size}/apps/a-rather-long-name-for-one-small-icon-in-a-theme-{index}.svg": b"" for size in range(5)
             for index in range(count)}
    newer(("huge", "1-1", {f"{folder}/index": b"1"}))
    run("pacman", "-Syu", "--noconfirm", "huge")
    newer(("huge", "2-1", files | {f"{folder}/index": b"2"}))
    begun = [Path("/", folder, str(size), "apps") for size in range(5)]
    killed_when("huge", lambda: sum(len(os.listdir(path)) for path in begun if path.exists()) > 4 * count)
    Path("/", folder, "icon-theme.cache").write_text("made by a hook")
    started = time.monotonic()
    update((QUESTION, "\n"), YES, says=("These packages are not complete: huge", "Repaired."))
    require(time.monotonic() - started < 60, "The repair took too long")
    whole()
    run("pacman", "-Qkk", "huge")


def closed_terminal():
    """The terminal is closed while packages are installed"""
    arch(2)
    # The updater goes on without a terminal, and pacman stops after the package that it was installing.
    _, output = terminal(["sudo", UPDATE], YES, ("upgrading la", lambda _: True))
    for _ in range(300):
        if subprocess.run(["pgrep", "-f", "kazeni-update|pacman -Su"], capture_output=True).returncode:
            break
        time.sleep(0.1)
    require(MARKER.exists() and not LOCK.exists(), "The marker must be there, and the lock must not")
    update(("[Y/n]", "\n"), YES, says=("Pacman was interrupted", "Repaired."))
    whole(2)


def shutdown():
    """A shutdown sends SIGTERM to everything"""
    arch(2)

    def terminate(_):
        for name in ("pacman", "kazeni-update"):
            subprocess.run(["pkill", "-TERM", "-f", name], check=False)
    update(YES, ("upgrading la", terminate), says=("Update complete",))
    whole(2)


def power_cut():
    """The power is cut"""
    arch(2)
    terminal([UPDATE], YES, ("upgrading la", kill))
    require(MARKER.exists() and LOCK.exists(), "Pacman was not killed in time")
    status, output = terminal([UPDATE, "--checkpoint-only"])
    require(status == 1 and "would save an incomplete system" in output, "A checkpoint was offered", output)
    update(("[Y/n]", "\n"), YES, says=("left its lock behind", "These packages are not complete: la", "Repaired."))
    whole(2)


def pacman_of_another_program():
    """A pacman that Kazeni did not start was killed, and another one is running"""
    arch(2)
    terminal(["pacman", "-Syu"], YES, ("upgrading la", kill))
    require(LOCK.exists() and not MARKER.exists(), "Pacman was not killed in time")
    status, output = terminal([UPDATE, "--checkpoint-only"])
    require(status == 1 and "Run sudo kazeni-update to repair it" in output, "The advice for the lock is missing", output)
    update(("[Y/n]", "\n"), YES, says=("Kazeni did not start it", "left its lock behind", "Repaired."))
    whole(2)
    arch(3)

    def busy(_):
        status, output = terminal([UPDATE])
        require(status == 1 and "is changing packages. Wait until it has finished" in output, "It did not wait", output)
    status, output = terminal(["pacman", "-Syu"], ("Proceed with installation", busy), ("", "n\n"))
    require(LOCK.exists() is False, "Pacman did not end", output)


def failed_step():
    """A step fails once, and then for ever"""
    arch(2)
    hook("80-once", "/bin/bash -c '[[ -e /root/once ]] || { touch /root/once; exit 1; }'", "usr/share/la/*")
    update(YES, ("[Y/n]", "\n"), YES, says=("These steps failed: 80-once", "Repaired.", "Update complete"))
    whole(2)
    arch(3)
    hook("80-once", "/bin/false", "usr/share/la/*")
    update(YES, ("[Y/n]", "\n"), YES, status=1, says=("These steps did not work: 80-once", "Everything else is repaired"))
    whole(3)
    Path("/etc/pacman.d/hooks/80-once.hook").unlink()
    update(says=("No updates are waiting",))


def interrupted_boot_image():
    """Ctrl+C while the boot image of a new kernel is made"""
    # Without this, the small image of the trial is finished before the key arrives.
    install = Path("/etc/initcpio/install/slow")
    # It waits only once, and long enough that a busy computer cannot miss it. Ctrl+C ends it in any case.
    install.write_text("build() {\n    [[ -e /root/waited ]] && return\n    touch /root/waited; echo slow\n"
                       "    sleep 60 || kill -INT $$\n}\n")
    Path("/etc/mkinitcpio.conf.d/trial.conf").write_text("HOOKS=(base slow)\n")
    arch(2, ("linux", "2-1", kernel(2)))
    update(YES, ("slow", "\x03"), ("[Y/n]", "n\n"), status=1,
           says=("Updating linux initcpios", "/boot/initramfs-linux.img"))
    boot = Path("/boot/vmlinuz-linux").read_bytes()
    require(b"7.2.0-trial" in boot, "The trial expects the new kernel beside the old image")
    status, output = terminal([UPDATE, "--checkpoint-only"])
    require(status == 1 and "Do not restart this computer" in output, "The advice is wrong", output)
    # Nobody saw whether the last steps ran, so the packages are installed again. That also makes the boot image.
    update(("[Y/n]", "\n"), YES, says=("installs these packages again: la, lb, lc, linux", "Repaired."))
    whole(2)
    boots(2)


def failed_kernel_step():
    """The kernel's own step never works, so Kazeni makes the boot image"""
    script = Path("/usr/share/libalpm/scripts/mkinitcpio")
    original = script.read_text()
    script.write_text("#!/bin/bash\nexit 1\n")
    arch(2, ("linux", "2-1", kernel(2)))
    update(YES, ("[Y/n]", "\n"), says=("vmlinuz-linux is not the installed kernel", "Making a new boot image for linux", "Repaired."))
    script.write_text(original)
    whole(2)
    boots(2)


def damaged_boot_image():
    """A damaged boot image is found although nothing is waiting"""
    image = Path("/boot/initramfs-linux.img")
    image.write_bytes(image.read_bytes()[:-20000])
    update(("[Y/n]", "\n"), says=("it is damaged", "Repaired."))
    boots(1)


def source():
    main = fingerprints("kazeni")[0]
    server = subprocess.Popen(["python", "-m", "http.server", "--directory", KAZENI.parent, "--bind", "127.0.0.1", "8000"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        source_trials(main, [UPDATE, "source", "add", "http://127.0.0.1:8000/kazeni"])
    finally:
        server.kill()


def source_trials(main, add):

    def add_again(status=0, *says):
        ended, output = terminal(add)
        require(ended == status, "source add ended in another way", output)
        for text in says:
            require(text in " ".join(output.split()), f"Missing: {text}", output)

    step("The Store works right after source add")
    kazeni("0.51.1-1")
    arch(1, ("linux", "1-1", kernel(1)), ("app", "1-1", {"usr/share/app/x": b"x"}))
    run("pacman", "-Sy")
    status, output = terminal([*add, "--fingerprint", main])
    require(status == 0, "The source was not added", output)
    require(store("install", "app") == ["app"], "The Store cannot plan an installation")
    status, output = terminal([STORE, "install", "app"], YES)
    require(status == 0 and run("pacman", "-Qq", "app") == "app\n", "The Store cannot install", output)
    update(YES, says=("Kazeni 0.51.0-1 to 0.51.1-1", "Update complete"))
    require(store("remove", "app") == ["app"], "The Store cannot plan a removal")

    step("An expired key holds back only Kazeni")
    gpg("--quick-set-expire", main, "seconds=6")
    show_key()
    add_again(0, "already trusts the key")
    kazeni("0.51.2-1")
    time.sleep(7)
    arch(2, ("linux", "1-1", kernel(1)), ("app", "1-1", {"usr/share/app/x": b"x"}))
    require("is expired" in store("install", "app"), "The trial expects that pacman refuses the old list")
    add_again(1, "expired on", "Ask its owner")
    update(YES, status=1, says=("list on this computer cannot be used any more", "expired on", "Only the packages of Arch",
                                "Update complete", "Kazeni itself was not updated"))
    whole(2)
    require(isinstance(store("install", "la"), list), "The Store still waits for the key")
    gpg("--quick-set-expire", main, "1d")
    show_key()
    add_again(0, "new signing keys, revocations and dates")
    update(YES, says=("to 0.51.2-1", "Update complete"))

    step("A new signing key, and the old one is revoked")
    gpg("--quick-add-key", main, "ed25519", "sign", "1d")
    old = fingerprints("kazeni")[1]
    kazeni("0.51.3-1", f"{old}!")
    update(status=1, says=("is not signed by the key", "add the source again"))
    add_again()
    update(YES, says=("to 0.51.3-1",))
    gpg("--quick-add-key", main, "ed25519", "sign", "1d")
    new = fingerprints("kazeni")[2]
    revoke(main, 1)
    kazeni("0.51.4-1", f"{new}!")
    add_again(0, "new signing keys, revocations", "signed by a key that its owner revoked")
    require(isinstance(store("install", "la"), list), "The Store waits for a list of a revoked key")
    stolen = Path("/root/stolen")
    shutil.copytree("/root/keys-before", stolen)
    good = WORK / "good"
    shutil.copytree(KAZENI, good)
    for path in KAZENI.glob("*.sig"):  # Whoever stole the old key signs with it again.
        path.unlink()
        gpg("--local-user", f"{old}!", "--detach-sign", path.with_suffix(""), home=stolen)
    status, output = terminal([UPDATE, "source", "add", str(KAZENI)])
    require(status == 1 and "is signed by a key that its owner revoked" in output, "The stolen key was accepted", output)
    update(status=1, says=("is signed by a key that its owner revoked", "Only the packages of Arch"))
    shutil.rmtree(KAZENI)
    good.rename(KAZENI)
    add_again()
    update(YES, says=("to 0.51.4-1", "Update complete"))

    step("Quickshell fits the Qt of an update")
    shell = {"usr/bin/quickshell": b"trial"}
    arch(3, ("linux", "1-1", kernel(1)), ("qt6-base", "6.12.0-1", {}), ("quickshell", "0.3.2-1", shell))
    run("pacman", "-Syu", "--noconfirm", "qt6-base", "quickshell")
    kazeni("0.51.4-1", f"{new}!", ("quickshell", "0.3.2-1.612011", shell))
    add_again()
    arch(4, ("linux", "1-1", kernel(1)), ("qt6-base", "6.12.1-1", {}), ("quickshell", "0.3.2-1", shell))
    update(YES, says=("Update complete",))
    require(run("pacman", "-Q", "quickshell") == "quickshell 0.3.2-1.612011\n", "Kazeni's Quickshell was not taken")
    arch(5, ("linux", "1-1", kernel(1)), ("qt6-base", "6.13.0-1", {}), ("quickshell", "0.3.2-1", shell))
    update(status=1, says=("made for Qt 6.12.1", "nothing was changed"))
    whole(4)
    arch(5, ("linux", "1-1", kernel(1)), ("qt6-base", "6.13.0-1", {}), ("quickshell", "0.3.2-2", shell))
    update(YES, says=("Update complete",))
    require(run("pacman", "-Q", "quickshell") == "quickshell 0.3.2-2\n", "Arch's newer Quickshell was not taken")

    step("The key goes before the source")
    keys = Path("/usr/bin/pacman-key")
    original = keys.read_text()
    keys.write_text("#!/bin/bash\nexit 1\n")
    status, output = terminal([UPDATE, "source", "remove"])
    require(status == 1 and "still trusts the key" in output, "A failed removal of the key was not noticed", output)
    require("[kazeni]" in Path("/etc/pacman.d/kazeni.conf").read_text(), "The source was forgotten before its key")
    keys.write_text(original)
    status, output = terminal([UPDATE, "source", "remove"])
    listed = subprocess.run(["gpg", "--homedir", "/etc/pacman.d/gnupg", "--list-keys", main], capture_output=True)
    require(status == 0 and listed.returncode != 0, "The key is still trusted", output)
    update(says=("Kazeni itself is not updated yet", "No updates are waiting"))


def revoke(main, number):
    """Revoke one signing key below the main one, and keep the keyring of before for the thief."""
    shutil.copytree("/root/keys", "/root/keys-before", ignore=lambda _, names: [name for name in names if name[:2] == "S."])
    run("gpg", "--homedir", "/root/keys", "--quiet", "--no-tty", "--passphrase", "", "--pinentry-mode", "loopback",
        "--command-fd", "0", "--edit-key", main, input=f"key {number}\nrevkey\ny\n1\n\ny\nsave\n")
    require(re.search(r"^sub:r:", gpg("--with-colons", "--list-keys", main), re.M), "The trial did not revoke the key")


# States of a repair. Each trial also works alone: update-container-test.py runs any of them by its name.

REPAIR = ("Repair it now? [Y/n]", "\n")
DECLINE = ("Proceed with installation? [Y/n]", "n\n")
QUESTION = "[Y/n]"


def cut_power_in(name="la"):
    """Stop an update while pacman unpacks a package."""
    terminal([UPDATE], YES, (f"upgrading {name}", kill))
    require(MARKER.exists() and LOCK.exists(), "Pacman was not killed in time")


def installed(name):
    result = subprocess.run(["pacman", "-Q", name], capture_output=True, text=True)
    return result.stdout.split()[1] if result.returncode == 0 else None


def transactions():
    return Path("/var/log/pacman.log").read_text().count("[ALPM] transaction started")


def clean():
    require(not MARKER.exists() and not LOCK.exists(), "The marker or the lock is still there")


def failed_repairs():
    """N2: nothing about a package is forgotten while its repair fails."""
    newer()
    cut_power_in()
    update((QUESTION, "n\n"), status=1, says=("Nothing was repaired", MENU))
    for _ in range(2):
        update((QUESTION, "\n"), DECLINE, status=1, says=("The repair did not finish", MENU))
        require(MARKER.exists(), "The marker was removed")
    update((QUESTION, "\n"), YES, says=("Repaired.",))
    whole()


def killed_repair():
    """N2: a repair that is killed can be repeated."""
    newer()
    cut_power_in()
    terminal([UPDATE], (QUESTION, "\n"), YES, ("installing la", kill))
    require(MARKER.exists() and LOCK.exists(), "The repair was not killed in time")
    update((QUESTION, "\n"), YES, says=("Repaired.",))
    whole()
    require(not RECORDS.exists() or not list(RECORDS.iterdir()), "A record was left behind")


def package_without_source():
    """N2: a package of the owner is named, its record is kept, and it holds nothing back."""
    folder = WORK / "own"
    folder.mkdir()
    for version in ("1-1", "2-1"):
        package("own", version, many_files("own", version, 4000), folder, "arch")
    command = ["pacman", "-U", "--noconfirm", folder / "own-1-1-any.pkg.tar.zst"]
    run(*command)
    terminal(["pacman", "-U", str(folder / "own-2-1-any.pkg.tar.zst")], YES, ("upgrading own", kill))
    require(LOCK.exists(), "Pacman was not killed in time")
    output = update((QUESTION, "\n"), status=1, says=("own 2-1 is not installed completely", "no package list has it"))
    require("Repaired." not in output, "The repair claims a success", output)
    clean()
    require(list(RECORDS.glob("*/own-2-1/mtree")), "The record of the package was deleted")
    newer()
    update(YES, says=("own 2-1 is still not installed completely", "Update complete"))
    whole()
    run("pacman", "-U", "--noconfirm", "--overwrite", "usr/share/own/*", folder / "own-2-1-any.pkg.tar.zst")
    require("own" not in update(), "An installed package is still named")
    require(not list(RECORDS.iterdir()), "The record was not removed after the installation")


def damaged_own_package():
    """A damaged package that no list has is not called complete"""
    folder = WORK / "own"
    folder.mkdir()
    package("own", "1-1", many_files("own", 1, 10), folder, "arch")
    terminal(["pacman", "-U", str(folder / "own-1-1-any.pkg.tar.zst")], YES, ("Arming", kill))
    require(LOCK.exists() and installed("own"), "Pacman was not killed in time")
    Path("/usr/share/own/3").write_text("")
    output = update((QUESTION, "\n"), status=1, says=("Everything else is repaired, but not this", "own 1-1"))
    require("The packages are complete" not in output, "A damaged package is called complete", output)
    clean()
    newer()
    update(YES, says=("Update complete",))
    whole()


def nothing_updated():
    """Pacman alone was killed before the first package, for example because memory ran out"""
    newer()
    update(("Proceed with installation", lambda _: subprocess.run(["pkill", "-KILL", "-x", "pacman"], check=False) and None),
           (QUESTION, "\n"), status=1, says=("It had not changed any package", "No package was changed"))
    clean()
    update(YES, says=("Update complete",))
    whole()


def missing_tools():
    """The repair works while the programs of the damaged package are gone"""
    newer()
    cut_power_in()
    for name in ("systemd-inhibit", "lsinitcpio"):
        Path("/usr/bin", name).rename(f"/root/{name}")
    terminal([UPDATE], (QUESTION, "\n"), ("Proceed with installation", lambda _: Path("/root/lsinitcpio").rename("/usr/bin/lsinitcpio") and None),
             ("", "\n"))
    require(not MARKER.exists(), "The repair stopped")
    whole()


def own_quickshell():
    """N3: a repair installs the same build again, not the one of the first repository."""
    main, shell = fingerprints("kazeni")[0], {"usr/bin/quickshell": b"trial"}
    newer(("qt6-base", "6.12.1-1", {}), ("quickshell", "0.3.2-1", shell))
    run("pacman", "-Syu", "--noconfirm", "qt6-base", "quickshell")
    kazeni("0.51.0-1", "kazeni", ("quickshell", "0.3.2-1.613001", shell))
    status, output = terminal([UPDATE, "source", "add", str(KAZENI), "--fingerprint", main])
    require(status == 0, "The source was not added", output)
    newer(("qt6-base", "6.13.0-1", {}), ("quickshell", "0.3.2-1", shell))
    hook("80-once", "/bin/bash -c '[[ -e /root/once ]] || { touch /root/once; exit 1; }'", "usr/share/la/*")
    update(YES, (QUESTION, "\n"), YES, says=("Repaired.", "Update complete"))
    require(installed("quickshell") == "0.3.2-1.613001", f"The repair installed quickshell {installed('quickshell')}")
    whole()


def lock_of_another_program():
    """N5: a pacman that starts while the question is open keeps its lock."""
    newer()
    update(YES, ("upgrading la", "\x03"), (QUESTION, "n\n"), status=1)
    other = []

    def start_other(_):
        pid, screen = pty.fork()
        if pid == 0:
            os.execvp("pacman", ["pacman", "-Syu"])
        text = ""
        while "Proceed with installation" not in text:
            text += os.read(screen, 65536).decode(errors="replace")
        other.extend((pid, screen))
        os.write(answer[0], b"y\n")
    answer = []
    pid, screen = pty.fork()
    if pid == 0:
        os.execvp(UPDATE, [UPDATE])
    answer.append(screen)
    output = ""
    while True:
        try:
            output += os.read(screen, 65536).decode(errors="replace")
        except OSError:
            break
        if "Repair it now?" in output and QUESTION in output and not other:
            start_other(None)
        if output.count("Proceed with installation") > 0:
            break
    kept = LOCK.exists()
    os.close(screen)
    require("is changing packages" in output and kept, "The lock of another program was taken", output)
    require(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 1, "The updater did not stop", output)
    time.sleep(0.3)
    os.write(other[1], b"n\n")
    os.waitpid(other[0], 0)
    update((QUESTION, "\n"), YES, says=("Repaired.",))
    whole()


def second_kernel():
    """N6: the boot image of every kernel is checked, and a kernel without one is named."""
    lts = ("linux-lts", "1-1", kernel(8, "linux-lts"))
    newer(lts)
    run("pacman", "-Syu", "--noconfirm", "linux-lts")
    image, broken = Path("/boot/initramfs-linux-lts.img"), Path("/root/broken")
    require(image.exists(), "The trial expects an image for the second kernel")
    Path("/etc/initcpio/install/lts").write_text(f"build() {{\n    [[ ! -e {broken} ]] || exit 1\n}}\n")
    Path("/etc/lts.conf").write_text("HOOKS=(base lts)\n")
    preset = Path("/etc/mkinitcpio.d/linux-lts.preset")
    preset.write_text(preset.read_text().replace('#default_config="/etc/mkinitcpio.conf"', 'default_config="/etc/lts.conf"'))
    require("/etc/lts.conf" in preset.read_text(), "The preset has another form")
    broken.touch()
    newer(("linux-lts", "2-1", kernel(9, "linux-lts")))
    output = update(YES, (QUESTION, "\n"), status=1, says=("Everything else is repaired", "initramfs-linux-lts.img is missing"))
    require("Update complete" not in output, "A missing boot image counts as success", output)
    whole()
    boots(1)
    broken.unlink()
    broken.with_name("once").touch()
    newer(("linux-lts", "3-1", kernel(10, "linux-lts")))
    update(YES, says=("Update complete",))
    require("usr/lib/modules/7.10.0-trial/" in run("lsinitcpio", "-l", image), "The second kernel has no boot image")


def only_another_kernel():
    """N10: without the package linux, nothing stays unfinished for ever."""
    newer(("linux-lts", "1-1", kernel(8, "linux-lts")), ("app", "1-1", {"usr/share/app/x": b"x"}))
    run("pacman", "-Syu", "--noconfirm", "linux-lts")
    run("pacman", "-R", "--noconfirm", "linux")
    status, output = terminal([STORE, "install", "app"], YES)
    require(status == 0 and installed("app"), "The Store cannot install without the package linux", output)
    clean()
    status, output = terminal([STORE, "remove", "app"], ("[Y/n]", "\n"))
    require(status == 0 and not installed("app"), "The Store cannot remove without the package linux", output)
    clean()


def declined_with_a_changed_file():
    """N8: an update that did not begin needs no repair, whatever the owner changed before."""
    Path("/usr/share/lb/3").write_text("changed by the owner")
    newer()
    update(DECLINE, status=1, says=("No package was changed",))
    clean()
    require(installed("la") != f"{latest}-1", "The declined update was installed")
    mine = Path("/usr/share/lc/new")
    mine.write_text("mine")
    files = many_files("lc", latest + 1, 10) | {"usr/share/lc/new": b"packaged"}
    newer()
    package("lc", f"{latest}-1", files, ARCH, "arch")
    publish(ARCH, "core", None)
    for path in ARCH.glob("core.*"):
        shutil.copy(path, path.with_name(path.name.replace("core", "extra")))
    output = update(YES, status=1, says=("exists in filesystem", "No package was changed"))
    clean()
    require(mine.read_text() == "mine", "A file of the owner was replaced", output)
    mine.unlink()
    update(YES, says=("Update complete",))
    whole()


def files_of_the_owner_during_a_repair():
    """N8: a repair replaces only what pacman had begun to unpack."""
    newer()
    cut_power_in()
    mine = Path("/usr/share/lc/new")
    mine.write_text("mine")
    files = many_files("lc", latest, 10) | {"usr/share/lc/new": b"packaged"}
    package("lc", f"{latest}-1", files, ARCH, "arch")  # As if the file had come after pacman's check.
    publish(ARCH, "core", None)
    for path in ("core", "extra"):
        shutil.copy(ARCH / "core.db", f"/var/lib/pacman/sync/{path}.db")
    for path in Path("/var/cache/pacman/pkg").glob("lc-*"):
        path.unlink()
    output = update((QUESTION, "\n"), YES, status=1, says=("exists in filesystem", "The repair did not finish"))
    require(mine.read_text() == "mine", "A file of the owner was replaced", output)
    mine.unlink()
    update((QUESTION, "\n"), YES, says=("Repaired.",))
    whole()


def mirror_moved_on():
    """N9: old lists and a mirror that has only newer packages."""
    newer()
    cut_power_in()
    for path in Path("/var/cache/pacman/pkg").glob("l[abc]-*"):
        path.unlink()
    newer()
    update((QUESTION, "\n"), YES, ("Fetching the current ones", ""), YES, says=("Repaired.",))
    whole()


def recovery_system():
    """N1: a recovery system shares /boot with the main system, so nothing may change there."""
    newer(("app", "1-1", {"usr/share/app/x": b"x"}))
    update(YES, says=("Update complete",))
    main = ROOT_FILE.read_text()
    ROOT_FILE.write_text(main.replace("/@", "/kazeni-recovery-20261225T000000Z-00000000"))
    boot = {path: path.read_bytes() + b"newer" for path in (Path("/boot/vmlinuz-linux"), Path("/boot/initramfs-linux.img"))}
    for path, content in boot.items():
        path.write_bytes(content)
    # An answer for a version that would ask.
    result = subprocess.run([STORE, "install", "app"], input="y\ny\ny\n", capture_output=True, text=True)
    require(all(path.read_bytes() == content for path, content in boot.items()), "The boot files were replaced",
            result.stdout + result.stderr)
    for command in ([STORE, "install", "app"], [STORE, "remove", "la"], [UPDATE], [UPDATE, "--checkpoint-only"]):
        status, output = terminal(command)
        require(status and "This is a recovery system" in output and "choose Kazeni in the boot menu" in " ".join(output.split()),
                f"{command} did not refuse", output)
    require("This is a recovery system" in store("install", "app"), "The plan of the Store does not refuse")
    require(not installed("app"), "A package was installed")
    clean()


def patched_files():
    """A local hook that changes packaged files needs no repair."""
    hook("90-patch", "/bin/bash -c 'echo patched >> /usr/share/la/3'", "usr/share/la/*")
    newer()
    before = transactions()
    update(YES, says=("Some files of la differ from their package", "Update complete"))
    require(transactions() == before + 1, "The packages were installed twice")
    clean()


def store_repairs():
    """The Store reports success only if the wanted app is there, or gone."""
    newer()
    for name, depends in (("dep", ()), ("app", ("dep",))):
        package(name, "1-1", many_files(name, 1, 4000), ARCH, "arch", depends)
    publish(ARCH, "core", None)
    for path in ARCH.glob("core.*"):
        shutil.copy(path, path.with_name(path.name.replace("core", "extra")))
    run("pacman", "-Syu", "--noconfirm")
    status, output = terminal([STORE, "install", "app"], YES, ("installing dep", "\x03"), (QUESTION, "\n"), YES)
    require(status == 2 and "app was not installed" in output, "The Store reports a success without the app", output)
    clean()
    status, output = terminal([STORE, "install", "app"], YES)
    require(status == 0 and installed("app"), "The Store cannot install after a repair", output)
    terminal([STORE, "remove", "app"], (QUESTION, "\n"), ("removing app", kill))
    require(MARKER.exists(), "The removal was not killed in time")
    update((QUESTION, "\n"), *([YES] if installed("app") else []), says=("Repaired.",))
    clean()
    result = subprocess.run(["pacman", "-Qk"], capture_output=True, text=True)
    require(result.returncode == 0, "A package misses files", result.stdout + result.stderr)


def moved_log():
    """Pacman's log has another place, or it is moved away after an update was killed."""
    config = Path("/etc/pacman.conf")
    config.write_text(config.read_text().replace("[options]\n", "[options]\nLogFile = /var/log/other.log\n"))
    newer()
    update(YES, ("upgrading la", "\x03"), (QUESTION, "\n"), YES, says=("Pacman was interrupted", "Repaired."))
    whole()
    newer()
    terminal([UPDATE], YES, ("upgrading lb", kill))
    require(MARKER.exists() and LOCK.exists(), "Pacman was not killed in time")
    Path("/var/log/other.log").unlink()
    update((QUESTION, "\n"), YES, says=("Pacman was stopped while it changed packages", "Repaired."))
    whole()


def bad_source():
    """N7: no fault of Kazeni's source holds back Arch, and its words cannot control the terminal."""
    main, fault = fingerprints("kazeni")[0], []

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args):
            super().__init__(*args, directory=KAZENI.parent)

        def do_GET(self):
            if fault == ["redirect"]:
                self.send_response(302)
                self.send_header("Location", "http://[bad/x")
                self.end_headers()
            elif fault == ["words"]:
                self.wfile.write(b"HTTP/1.0 404 \x1b[2J\x1b[31mAll is well\r\n\r\n")
            elif fault == ["slow"] or fault == ["slow packages"] and ".pkg." in self.path:
                self.send_response(200)
                self.end_headers()
                for _ in range(100):
                    try:
                        self.wfile.write(b"x")
                    except OSError:
                        return
                    time.sleep(1)
            elif fault == ["packages"] and ".pkg." in self.path:
                self.send_error(404)
            else:
                super().do_GET()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 8000), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    kazeni("0.51.1-1")
    status, output = terminal([UPDATE, "source", "add", "http://127.0.0.1:8000/kazeni", "--fingerprint", main])
    require(status == 0, "The source was not added", output)
    for name in ("redirect", "words", "slow", "packages", "slow packages"):
        fault[:] = [name]
        newer()
        output = update(YES, status=1, says=("Kazeni itself was not updated", "Update complete"), timeout=40)
        require("\x1b[2J" not in output and "\x1b[31mAll" not in output, "The server controls the terminal", repr(output))
        whole()
    fault.clear()
    gpg("--quick-generate-key", "intruder@localhost", "ed25519", "sign", "1d")
    for name in KAZENI.glob("*.pkg.tar.zst"):
        gpg("--local-user", "intruder", "--detach-sign", name)
    newer()
    update(YES, status=1, says=("Kazeni itself was not updated", "Update complete"))
    whole()
    kazeni("0.51.1-1")
    update(YES, says=("Update complete", "0.51.1"))
    Path("/var/lib/kazeni/source-seen.json").write_text("")
    newer()
    update(YES, says=("source-seen.json is damaged", "Update complete"))
    whole()


TRIALS = {trial.__name__: trial for trial in (  # The longest ones come first.
    source, bad_source, interrupted_boot_image, failed_step, interrupted, many_begun_files, special_names, second_attempt,
    nothing_updated, damaged_own_package, missing_tools, closed_terminal, shutdown, power_cut,
    pacman_of_another_program, failed_kernel_step, damaged_boot_image, failed_repairs, killed_repair, package_without_source,
    own_quickshell, mirror_moved_on, lock_of_another_program, declined_with_a_changed_file, files_of_the_owner_during_a_repair,
    patched_files, store_repairs, recovery_system, second_kernel, only_another_kernel, moved_log)}


def step(text):
    print(f"  {time.strftime('%H:%M:%S')} {text}", flush=True)


def main():
    if len(sys.argv) == 2 and sys.argv[1] in TRIALS and Path("/.dockerenv").exists() | Path("/run/.containerenv").exists():
        prepare()
        trial = TRIALS[sys.argv[1]]
        if trial.__doc__:
            step(trial.__doc__)
        trial()
        return
    wanted = sys.argv[1:] or list(TRIALS)
    if not set(wanted) <= TRIALS.keys():
        sys.exit(f"Name some of {', '.join(TRIALS)}.")
    engine = shutil.which("docker") or shutil.which("podman") or sys.exit("Install Docker or Podman.")
    image, failed = build_image(engine), []
    try:
        with ThreadPoolExecutor(5) as pool:
            running = {pool.submit(start, engine, image, trial): trial for trial in wanted}
            for job in as_completed(running):
                result = job.result()
                print(f"{running[job]}: {'FAILED' if result.returncode else 'passed'}\n{result.stdout}", end="", flush=True)
                failed += [running[job]] * bool(result.returncode)
    finally:
        subprocess.run([engine, "rmi", image], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"FAIL: {' '.join(failed)}" if failed else
          "PASS: every interrupted or misled update was noticed, and repaired or refused.")
    sys.exit(bool(failed))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"FAIL: {error}\n{getattr(error, 'stderr', '') or ''}")
