#!/usr/bin/env python3
"""Update an installed Kazeni system to a pretend next version and roll it back, in a disposable machine.

The trial installs the image, builds package repositories with keys made for this run, and serves them on this
computer's loopback address. It has three parts, each on its own copy of the installed disk:

version   shows that bad repositories are refused, updates the system, signs in twice and boots the recovery entry
kernel    goes back to older packages of Arch with an older kernel, stops the next update with Ctrl+C while the boot
          image is made and repairs that. Then it boots the recovery entry with the older kernel, shows that the Store
          and the updater change nothing there, and starts the repaired main system
restore   updates an older Arch, destroys that system, boots the recovery entry and makes it the main system with the
          commands of docs/recovery.md

It ends with PASS, or with the first step that failed. The screens and the reports of the machine are in the output
directory. The machine needs the internet for the packages of Arch.
"""
import argparse
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import guest_image, vm

spec = importlib.util.spec_from_file_location("install_test", ROOT / "scripts/install-test.py")
install_test = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install_test)

SIGNATURES = ("SHA256SUMS", "SHA256SUMS.sig", "build-key.asc")  # What a build puts beside the ISO.
MARK = "Kazeni OS update trial"  # The visible change of the pretend version.
STATE = r"""
echo "version $(pacman -Q kazeni | cut -d' ' -f2) $(pacman -Q kazeni-desktop | cut -d' ' -f2)"
echo "stated $(cat /etc/kazeni-installed) $(. /etc/os-release; echo "$ID $ID_LIKE $VERSION_ID")"
echo "root $(findmnt -no FSROOT /)"
echo "checkpoints $(ls /boot/loader/entries | grep -c kazeni-recovery)"
echo "lists $(cat /var/lib/pacman/sync/kazeni.db* /var/lib/kazeni/source-seen.json 2>/dev/null | sha256sum | cut -c1-16)"
echo "system-runs $(cat /etc/kazeni-trial 2>/dev/null | wc -l)"
echo "user-runs $(cat /home/tester/kazeni-trial 2>/dev/null | wc -l)"
echo "live $(pacman -Qq kazeni-live 2>/dev/null)"
"""
# Files of Kazeni that no package owns. Programs create the .cache files on every Arch system.
BOOT = r"""
kernel=$(pacman -Qlq linux | grep "/vmlinuz$"); version=$(basename "$(dirname "$kernel")")
echo "installed $version"
echo "running $(uname -r)"
cmp -s "$kernel" /boot/vmlinuz-linux && echo "kernel same" || echo "kernel different"
lsinitcpio -l /boot/initramfs-linux.img | grep -q "^usr/lib/modules/$version/" && echo "image fits" || echo "image unfit"
echo "kazeni $(pacman -Q kazeni | cut -d' ' -f2)"
echo "marker $(test -e /var/lib/kazeni/unfinished && echo yes || echo no)"
"""
# An older day of Arch gives the next update something to do. These have few dependencies.
OLDER = "linux git fish nano"
UNOWNED = r"""
pacman -Qlq | sed 's,/$,,' | sort -u > /tmp/owned
find /usr /opt /etc /var/lib/kazeni -xdev -type f -o -xdev -type l | sort > /tmp/present
comm -13 /tmp/owned /tmp/present | grep -E '^/opt/|^/usr/local/|kazeni' | grep -v '[.]cache$'
"""
INSTALLER_FILES = {  # Settings that the installer or the updater wrote for this computer.
    "/etc/kazeni-installed", "/etc/mkinitcpio.conf.d/kazeni.conf", "/etc/sudoers.d/kazeni-admin",
    "/etc/pacman.d/kazeni.conf", "/opt/kazeni/out/guest.iso",
    "/var/lib/kazeni/migrations.json", "/var/lib/kazeni/migrations.lock",
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Server(ThreadingHTTPServer):
    """Serves one repository and the steps to the machine, and takes the reports of the steps."""
    daemon_threads = True

    def __init__(self, output, image):
        super().__init__(("127.0.0.1", 0), Handler)
        self.address = f"10.0.2.2:{self.server_port}"  # The loopback address of this computer, seen from the machine.
        self.output, self.image, self.repository, self.steps, self.reports = output, image, None, {}, {}
        self.started = set()
        self.news = threading.Condition()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def wait(self, name, timeout):
        with self.news:
            require(self.news.wait_for(lambda: name in self.reports, timeout), f"The step {name} did not report")
            return self.reports[name]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        kind, _, name = self.path.strip("/").partition("/")
        content = None
        if kind == "step":
            content = self.server.steps.get(name, "").encode()
        elif kind == "start" and name in self.server.steps:
            with self.server.news:
                content = b"" if name in self.server.started else b"go"
                self.server.started.add(name)
                self.server.news.notify_all()
        elif kind == "kazeni" and self.server.repository and re.fullmatch(r"[A-Za-z0-9._+-]+", name):
            path = self.server.repository / name
            content = path.read_bytes() if path.is_file() else None
        elif kind == "image" and name in SIGNATURES:
            path = self.server.image.with_name(name)
            content = path.read_bytes() if path.is_file() else None
        self.send_response(404 if content is None else 200)
        self.send_header("Content-Length", str(len(content or b"")))
        self.end_headers()
        self.wfile.write(content or b"")

    def do_PUT(self):
        name = self.path.rpartition("/")[2]
        content = self.rfile.read(min(int(self.headers["Content-Length"]), 4 << 20)).decode(errors="replace")
        if name in self.server.steps:
            (self.server.output / f"{name}.txt").write_text(content)
            with self.server.news:
                self.server.reports[name] = content
                self.server.news.notify_all()
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


class Trial:
    def __init__(self, machine, server, new, old):
        self.machine, self.server, self.new, self.old = machine, server, new, old

    def type(self, text):
        """Install-test types only what it needs itself. This adds the characters of the commands here."""
        keys = {":": ("shift", "semicolon"), "|": ("shift", "backslash"), "_": ("shift", "minus"), ";": ("semicolon",)}
        self.machine.send(*[keys.get(part, part) for part in re.split(r"([:|_;])", text) if part])

    def start(self, name, script):
        """Run a script in the open terminal, with the keyboard as its input."""
        server = self.server
        server.started.discard(name)
        server.reports.pop(name, None)
        # The script starts once, also if it was typed twice.
        server.steps[name] = f'[ "$(curl -s http://{server.address}/start/{name})" = go ] || exit\n{script}'
        for _ in range(4):
            self.type(f"clear\ncurl -s {server.address}/step/{name} -o s; bash s\n")
            with server.news:
                if server.news.wait_for(lambda: name in server.started, 15):
                    return
            # A busy machine loses keys.
            self.machine.capture(name)
            self.machine.send(("ctrl", "c"), 1)
        raise RuntimeError(f"The step {name} did not start")

    def step(self, name, script, timeout=60):
        """Run a script in the open terminal, show what it prints and return that."""
        self.start(name, f"{{ {script}\n}} </dev/null 2>&1 | tee /tmp/{name}\n"
                         f"curl -sT /tmp/{name} http://{self.server.address}/report/{name}\n")
        report = self.reported(name, timeout)
        print(name, "reported", flush=True)
        return report

    def reported(self, name, timeout):
        try:
            report = self.server.wait(name, timeout)
            time.sleep(1)
            return report
        finally:
            self.machine.capture(name)  # Also if it did not report, to show where it stopped.

    def state(self, name):
        return self.facts(name, STATE)

    def facts(self, name, script, timeout=60):
        return dict(line.partition(" ")[::2] for line in self.step(name, script, timeout).splitlines())

    def terminal(self, name):
        self.machine.send(("meta_l", "ret"))
        self.machine.expect(name, "Welcome to fish")
        self.machine.send(("meta_l", "f"), 1)

    def become_root(self, name, password):
        self.machine.send("sudo -i\n")
        self.machine.expect(name, "password for tester")
        self.machine.send(password, "\n", 2)

    def refused(self, name, repository, reason, before, *, command="kazeni-update", changes=()):
        """The updater must stop with this reason and leave the system as it was."""
        self.server.repository = repository
        report = self.step(name, f'{command}; echo "status $?"\n{STATE}', 180)
        require("status 1" in report and reason in " ".join(report.split()), f"{name}: expected {reason!r}")
        after = dict(line.partition(" ")[::2] for line in report.split("status 1", 1)[1].strip().splitlines())
        different = {key for key in before if before[key] != after.get(key)}
        # Arch may have published something since the image was built. It does not wait for the source of Kazeni.
        allowed = {*changes, *(["checkpoints"] if "Updates: " in report else [])}
        require(different <= allowed, f"{name}: {different} changed")
        print(name, "refused", flush=True)

    def guest_image(self, installed, before):
        """Replace the image for virtual machines with the same ISO, as if its owner had built it again."""
        iso = f"kazeni-{installed}-x86_64.iso"
        fetch = "; ".join(f"curl -sfO http://{self.server.address}/image/{name}" for name in SIGNATURES)
        folder = f"mkdir -p /var/tmp/image; cd /var/tmp/image; {fetch}"
        report = self.step("guest-image-key", f"{folder}; gpg --show-keys --with-colons build-key.asc")
        fingerprint = re.search(r"^fpr:+([0-9A-F]{40}):", report, re.M)[1]
        command = f"kazeni-update guest-image {iso} --fingerprint"
        copy = f"cd /var/tmp/image; cp --reflink=always /opt/kazeni/out/guest.iso {iso}"
        self.refused("guest-image-wrong-key", None, "The fingerprint is different", before,
                     command=f"{copy}; {command} {'0' * 40}")
        self.refused("guest-image-changed", None, "does not match its checksum", before,
                     command=f"cd /var/tmp/image; printf x | dd of={iso} bs=1 seek=900000000 conv=notrunc status=none; "
                             f"{command} {fingerprint}")
        report = self.step("guest-image-replaced", f'{copy}; {command} {fingerprint}; echo "status $?"; '
                           "kazeni-update status; rm -r /var/tmp/image", 180)
        require("status 0" in report and f"The guest image is now Kazeni {installed}" in report,
                "The image was not replaced")


def sign(key, path):
    subprocess.run(["gpg", "--batch", "--yes", "--local-user", key, "--detach-sign", "--", path], check=True)


def make_key(name):
    subprocess.run(["gpg", "--batch", "--quiet", "--passphrase", "", "--quick-generate-key", f"{name}@localhost",
                    "ed25519", "sign", "1d"], check=True)
    listed = subprocess.check_output(["gpg", "--batch", "--with-colons", "--list-secret-keys", f"{name}@localhost"],
                                     text=True)
    return re.search(r"^fpr:+([0-9A-F]{40}):", listed, re.M)[1]


def change(path, old, new):
    text = path.read_text()
    require(text.count(old) == 1, f"The trial must adapt its change of {path.name}")
    path.write_text(text.replace(old, new))


def pretend(folder, installed, version):
    """Copy the source under another version, with one visible change and three migrations."""
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0")
    for name in filter(None, names):
        source, target = ROOT / name, folder / name
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
    for path in [folder / "packaging/PKGBUILD", *(folder / "kazeni").glob("*.py")]:
        path.write_text(path.read_text().replace(installed, version))
    change(folder / "desktop/system_ui.py", 'self.card(page, "Kazeni OS")', f'self.card(page, "{MARK}")')
    steps = {
        f"system/{version}-01-trial": "echo done >> /etc/kazeni-trial",
        f"user/{version}-01-trial": 'echo done >> "$HOME/kazeni-trial"',
        # Fails until the owner repairs the cause. It must neither block the sign-in nor stay hidden.
        # It takes longer than systemd's own limit for a unit that restarts in a loop.
        f"user/{version}-02-needs-repair": '[[ -e $HOME/repaired ]] || { sleep 4; echo "The trial wants a file."; exit 1; }',
    }
    for name, line in steps.items():
        path = folder / "packaging/migrations" / name
        path.write_text(f"#!/bin/bash\nset -eu\n{line}\n")
        path.chmod(0o755)
    return folder


def build(source, key, target):
    log = target.with_suffix(".log")
    with log.open("w") as stream:
        status = subprocess.run([source / "scripts/build-repository", "--key", key, target], stdout=stream,
                                stderr=subprocess.STDOUT).returncode
    require(status == 0, f"The repository was not built. See {log}")
    return target


def copy(source, target):
    shutil.copytree(source, target, copy_function=os.link)
    return target


def replace_signature(repository, names, key):
    for name in names:
        # The copies are links to the files of the good repository, so never write into one.
        (repository / f"{name}.sig").unlink()
        sign(key, repository / name)


def repositories(folder, installed, new, old, quickshell):
    """Build the good repository, an older version, and copies that each have one thing wrong."""
    key, other = make_key("trial"), make_key("intruder")
    # Compiled once at most. The second build takes it from the first one.
    for job in (new, old):
        (folder / job).mkdir()
    if quickshell:
        for job in (new, old):
            for path in quickshell.glob("quickshell-*.pkg.tar.zst"):
                shutil.copy2(path, folder / job)
                sign(key, folder / job / path.name)  # A build uses only what its own key has signed.
    with ThreadPoolExecutor(2 if quickshell else 1) as pool:
        good, older = pool.map(lambda job: build(pretend(folder / f"source-{job}", installed, job), key, folder / job),
                               (new, old))
    lists = ("kazeni.db", "kazeni.files")
    result = dict(good=good, older=older, key=key)
    result["wrong_key"] = copy(good, folder / "wrong-key")
    replace_signature(result["wrong_key"], lists, other)
    result["bad_list"] = copy(good, folder / "bad-list")
    for name in lists:  # Another list below the old signature.
        (result["bad_list"] / name).unlink()
        shutil.copyfile(older / name, result["bad_list"] / name)
    result["wrong_package"] = copy(good, folder / "wrong-package")
    replace_signature(result["wrong_package"], [path.name for path in good.glob("*.pkg.tar.zst")], other)
    result["replayed"] = copy(good, folder / "replayed")
    time.sleep(2)
    replace_signature(good, lists, key)
    # Signed after everything else, so only its version number gives it away.
    time.sleep(2)
    replace_signature(older, lists, key)
    return result


def before_update(trial, repos, password, phrase, installed):
    machine = trial.machine
    with machine.boot("before"):
        machine.login(password, phrase)
        machine.expect("welcome", "Make Kazeni yours", 90)
        machine.send(("meta_l", "q"), 2)
        trial.terminal("before-terminal")
        # Closing the first-start window does not end it, so it would open again after each sign-in.
        trial.step("skip-first-start", "echo 1 > ~/.local/state/kazeni/welcome-complete")
        report = trial.step("status-without-source", "kazeni-update status; fastfetch; cat /etc/issue")
        require("Kazeni itself is not updated yet" in report, "The status must say that Kazeni is not updated yet")
        trial.become_root("before-sudo", password)
        unowned = set(trial.step("unowned", UNOWNED).split("\n")) - INSTALLER_FILES - {""}
        require(not unowned, f"No package owns {sorted(unowned)}")
        before = trial.state("state-before")
        require(before["version"] == f"{installed}-1 {installed}-1", "The installed version is unexpected")
        require(before["stated"] == f"{installed} kazeni arch {installed}", "The system does not state its version")
        require(before["live"] == "", "The live package is still installed")

        trial.guest_image(installed, before)
        trial.server.repository = repos["good"]
        add = f"kazeni-update source add http://{trial.server.address}/kazeni"
        trial.refused("wrong-fingerprint", repos["good"], "The fingerprint is different", before,
                      command=f"{add} --fingerprint {'0' * 40}")
        trial.start("add-source", f"{add}\n")
        machine.expect("fingerprint", "whoever holds this key")
        machine.send(repos["key"], "\n")
        time.sleep(8)
        machine.capture("source-added")
        report = trial.step("status-with-source", "kazeni-update status")
        require(repos["key"] in report and trial.server.address in report, "The source was not added")

        trial.refused("wrong-key", repos["wrong_key"], "is not signed by the key", before)
        trial.refused("bad-list", repos["bad_list"], "is not signed by the key", before)
        trial.refused("older-version", repos["older"], "The older version was refused", before)
        # The list is right here, so this stops only at the packages.
        trial.refused("wrong-package", repos["wrong_package"], "Its packages could not be fetched, or they were refused",
                      before, command="yes | kazeni-update")

        trial.server.repository = repos["good"]
        # The pointer can cover a line in the middle of the screen, so the end is reported and not read.
        trial.start("updated-to", "kazeni-update; curl -sT /etc/kazeni-installed "
                    f"http://{trial.server.address}/report/updated-to\n")
        machine.expect("update-question", "Proceed with installation", 180)
        machine.send("\n")
        require(trial.reported("updated-to", 600).strip() == trial.new, "The update did not finish")
        after = trial.state("state-after")
        require(after["version"] == f"{trial.new}-1 {trial.new}-1", "The new version is not installed")
        require(after["stated"] == f"{trial.new} kazeni arch {trial.new}", "The system does not state the new version")
        require(after["system-runs"] == "1", "The migration of the system did not run once")
        errors = trial.step("desktop-after", "runuser -u tester -- env XDG_RUNTIME_DIR=/run/user/$(id -u tester) "
                                             "hyprctl --instance 0 configerrors")
        require("error" not in errors.casefold() and "cannot" not in errors, "The running desktop shows errors")
        report = trial.step("shell-after", "runuser -u tester -- env XDG_RUNTIME_DIR=/run/user/$(id -u tester) "
                                           "qs -p /usr/share/kazeni/quickshell/shell.qml log --any-display | grep -c 'Configuration Loaded'")
        require(report.strip() == "1", "The running shell loaded the new files, or its log is missing")
        machine.send("sync\nsystemctl poweroff\n")
        machine.guest.wait(timeout=60)


def after_update(trial, repos, password, phrase):
    machine = trial.machine
    with machine.boot("updated"):
        machine.login(password, phrase)
        # The pop-up lasts a few seconds. The bell in the bar keeps the message.
        time.sleep(25)
        machine.send(("meta_l", "n"))
        try:
            machine.expect("notice", "Kazeni update failed", 60)
        except RuntimeError:
            machine.send(("esc",), 1, ("meta_l", "ret"), 4)
            trial.step("journal", "systemctl --user --no-pager --failed; journalctl -b --no-pager | tail -n 2000")
            raise
        machine.send(("esc",), 1)
        trial.terminal("updated-terminal")
        trial.step("identity", "fastfetch; kazeni doctor; bootctl list --no-pager")
        report = trial.step("store-refuses", "kazeni-store-action plan remove kazeni")
        require('"error"' in report and '"packages"' not in report, "The Store must not remove Kazeni")
        report = trial.step("repaired", 'echo "attempts $(journalctl -b --no-pager | grep -c "needs-repair failed")"; '
                            "touch ~/repaired; kazeni-migrate user; kazeni-migrate user; "
                            "cat ~/.local/state/kazeni/migrations.json")
        require("attempts 1\n" in report, "The failed migration must run once at a sign-in")
        require('"failed": null' in report, "The repaired migration did not finish")
        machine.send("clear\nkazeni-settings\n", 5, ("meta_l", "f"), 1, ("end",))
        machine.expect("settings-updated", MARK)
        machine.send(("meta_l", "q"), 2)
        machine.send("clear\nkazeni-store\n", 6, ("meta_l", "f"), 2, ("end",), 3)
        machine.capture("store-updated")
        machine.send(("meta_l", "q"), 2)
        trial.become_root("updated-sudo", password)
        state = trial.state("state-updated")
        require(state["stated"].split()[0] == trial.new, "The new version did not survive the reboot")
        require((state["system-runs"], state["user-runs"]) == ("1", "1"), "A migration did not run exactly once")
        trial.refused("replayed-list", repos["replayed"], "The older one was refused", state)
        trial.server.repository = repos["good"]
        report = trial.step("nothing-waiting", "kazeni-update; ls /boot/loader/entries", 180)
        require("No updates are waiting" in report, "The second update must find nothing")
        names = " ".join(path.name for path in repos["good"].iterdir())
        report = trial.step("local-source", "mkdir /root/stick; cd /root/stick; for name in " + names + "; do curl -sfO "
                            f"http://{trial.server.address}/kazeni/$name; done; kazeni-update source add /root/stick; "
                            "rm -r /root/stick; kazeni-update; kazeni-update status", 180)
        require("already trusts the key" in report and "No updates are waiting" in report
                and "copied to this computer" in report, "The local source does not work")
        trial.step("choose-recovery", "cd /boot/loader/entries; "
                                      "bootctl set-oneshot $(ls kazeni-recovery*.conf | tail -1); bootctl list --no-pager")
        machine.send("sync\nsystemctl poweroff\n")
        machine.guest.wait(timeout=60)


def rolled_back(trial, password, recovery, installed):
    machine = trial.machine
    with machine.boot("recovery"):
        machine.login(password, recovery)
        time.sleep(18)
        trial.terminal("recovery-terminal")
        state = trial.state("state-recovery")
        require(state["root"].startswith("/kazeni-recovery-"), "This is not the recovery system")
        require(state["version"] == f"{installed}-1 {installed}-1", "The previous version is not back")
        require(state["stated"] == f"{installed} kazeni arch {installed}", "The system states another version")
        require(state["system-runs"] == "0" and state["user-runs"] == "1", "The rollback kept or lost the wrong files")
        machine.send("clear\nkazeni-settings\n", 5, ("meta_l", "f"), 1, ("end",), 4)
        machine.capture("settings-recovery")
        machine.send(("meta_l", "q"), 1)


def started(trial, name, password, phrase, first=False):
    trial.machine.login(password, phrase)
    if first:
        trial.machine.expect(f"{name}-welcome", "Make Kazeni yours", 120)
        trial.machine.send(("meta_l", "q"), 2)
    else:
        time.sleep(15)
    trial.terminal(f"{name}-terminal")
    trial.become_root(f"{name}-sudo", password)


def off(machine):
    machine.send("sync\nsystemctl poweroff\n")
    machine.guest.wait(timeout=90)


def older_arch(trial, password, phrase):
    machine = trial.machine
    day = date.today() - timedelta(days=21)
    with machine.boot("older"):
        started(trial, "older", password, phrase, first=True)
        trial.step("skip-first-start", "echo 1 > /home/tester/.local/state/kazeni/welcome-complete")
        report = trial.facts("older-arch", f"""cp /etc/pacman.d/mirrorlist /root/mirrorlist
echo 'Server = https://archive.archlinux.org/repos/{day:%Y/%m/%d}/$repo/os/$arch' > /etc/pacman.d/mirrorlist
date +%T; pacman -Syy --noconfirm --noprogressbar && pacman -S --noconfirm --noprogressbar {OLDER}; date +%T
cp /root/mirrorlist /etc/pacman.d/mirrorlist
{BOOT}""", 420)
        require(report["installed"] != report["running"], f"Arch of {day} has the same kernel. Choose another day")
        require((report["kernel"], report["image"]) == ("same", "fits"), "The older kernel was not installed")
        off(machine)
    return report["installed"]


def kernel_update(trial, repos, password, phrase, older):
    machine, server = trial.machine, trial.server
    server.repository = repos["good"]
    with machine.boot("kernel"):
        started(trial, "kernel", password, phrase)
        report = trial.step("kernel-source", f"kazeni-update source add http://{server.address}/kazeni --fingerprint "
                            f"{repos['key']}; kazeni-store-action plan install tree\n{BOOT}", 60)
        require(f"running {older}" in report, "The older kernel does not run")
        # The Store must work before the first update from a new source. It may only refuse because updates wait.
        require("could not find database" not in report, "The Store fails right after source add")

        server.steps["making-image"] = ""
        watcher = (f"until pgrep -f bin/mkinitcpio; do sleep .1; done; sleep 1; systemd-inhibit --list --no-pager > /tmp/held; "
                   f"curl -sT /tmp/held http://{server.address}/report/making-image")
        trial.start("kernel-update", f"({watcher}) >/dev/null 2>&1 &\nkazeni-update\n")
        machine.expect("kernel-question", "Proceed with installation", 180)
        machine.send("\n")
        inhibited = trial.reported("making-image", 420)
        machine.send(("ctrl", "c"))
        require("Packages are being changed" in inhibited, "Sleep and shutdown were not held off")
        machine.expect("kernel-interrupted", "Repair it now", 120)
        machine.send("n\n", 1)
        report = trial.step("kernel-advice", f"kazeni-update --checkpoint-only; kazeni-update status\n{BOOT}", 60)
        flat = " ".join(report.split())
        require("marker yes" in report and "Do not restart this computer" in flat and "Reboot before" not in flat,
                "The advice about the interrupted update is wrong")
        require("image unfit" in report, "The trial interrupted the boot image too late")
        trial.start("repaired", f"kazeni-update; curl -sT /etc/kazeni-installed http://{server.address}/report/repaired\n")
        machine.expect("repair-offered", "Repair it now", 60)
        machine.send("\n")
        machine.expect("repair-question", "Proceed with installation", 60)
        machine.send("\n")
        require(trial.reported("repaired", 420).strip() == trial.new, "The repaired system has another version")
        report = trial.facts("kernel-repaired", BOOT)
        require(report["installed"] != older and report["marker"] == "no"
                and (report["kernel"], report["image"]) == ("same", "fits"), f"The repair is not complete: {report}")
        trial.step("choose-old-kernel", "cd /boot/loader/entries; bootctl set-oneshot $(ls kazeni-recovery*.conf | tail -1)")
        off(machine)
    return report["installed"]


def recovery_changes_nothing(trial, password, recovery, older, newer):
    """The recovery system has the older kernel, but it shares /boot with the main system, which needs the newer one."""
    machine = trial.machine
    files = "(cd /boot; find . -type f ! -name '*random-seed*' | sort | xargs -d '\\n' sha256sum) | sha256sum | cut -c1-16"
    with machine.boot("recovery-store"):
        started(trial, "recovery-store", password, recovery)
        trial.server.repository = None
        report = trial.step("recovery-refuses", f"""echo "root $(findmnt -no FSROOT /)"
echo "running $(uname -r)"; pacman -Q linux; ls -l /boot; echo "before $({files})"
kazeni-store-action plan install tree
for command in "kazeni-store-action install tree" "kazeni-store-action remove nano" "kazeni-update" "kazeni-update --checkpoint-only"; do
    yes | $command; echo "refused ${{PIPESTATUS[1]}}"
done
pacman -Q tree; pacman -Q nano; echo "after $({files})"; test -e /var/lib/kazeni/unfinished && echo marked""", 120)
        flat = " ".join(report.split())
        require("root /kazeni-recovery-" in report and f"running {older}" in report, "This is not the recovery system")
        require(flat.count("This is a recovery system") == 5 and flat.count("choose Kazeni in the boot menu") == 5
                and "refused 0" not in report and "marked" not in report, "Something did not refuse")
        before, after = (re.search(rf"^{word} (\w+)$", report, re.M)[1] for word in ("before", "after"))
        require(before == after, "The files of the main system in /boot were changed")
        require("package 'tree' was not found" in report and "package 'nano' was not found" not in report,
                "A package was changed")
        off(machine)
    print(f"The recovery system with {older} left /boot with {newer} alone", flush=True)


def repaired_start(trial, password, phrase, kernel):
    with trial.machine.boot("repaired"):
        started(trial, "repaired", password, phrase)
        report = trial.facts("repaired-state", f"{BOOT}\necho \"mounted $(findmnt -no FSTYPE /boot)\"\n"
                             "echo \"failed-units $(systemctl --failed --no-legend --plain | wc -l)\"")
        require(report["running"] == kernel and report["mounted"] == "vfat", f"The new kernel does not run: {report}")
        # Every package, because one that always looks damaged would make the updater repair it for ever.
        report = trial.step("damaged-packages", """python3 -IB - <<'END'
from importlib.machinery import SourceFileLoader
from types import ModuleType
update = ModuleType('update')
SourceFileLoader('update', '/usr/local/bin/kazeni-update').exec_module(update)
print('damaged', update.damaged_packages(list(update.installed_packages())))
END""", 240)
        require("damaged []" in report, "Complete packages look damaged")
        report = trial.step("repaired-nothing", "kazeni-update", 180)
        require("No updates are waiting" in report, "The repaired system still has something to do")


def trial_version(trial, repos, password, phrase, recovery, installed):
    before_update(trial, repos, password, phrase, installed)
    after_update(trial, repos, password, phrase)
    rolled_back(trial, password, recovery, installed)


def trial_kernel(trial, repos, password, phrase, recovery, installed):
    older = older_arch(trial, password, phrase)
    newer = kernel_update(trial, repos, password, phrase, older)
    recovery_changes_nothing(trial, password, recovery, older, newer)
    repaired_start(trial, password, phrase, newer)
    print(f"The kernel went from {older} to {newer}", flush=True)


def written(heading):
    """The commands below a heading of docs/recovery.md, one text for each block."""
    text = (ROOT / "docs/recovery.md").read_text().partition(f"\n### {heading}\n")[2].partition("\n## ")[0].partition("\n### ")[0]
    blocks = [re.sub(r"(?m)^   ", "", block) for block in re.findall(r"(?ms)^ *```sh\n(.*?)^ *```$", text)]
    require(blocks, f"docs/recovery.md has no commands for {heading!r}")
    return blocks


def trial_restore(trial, repos, password, phrase, recovery, installed):
    machine = trial.machine
    older = older_arch(trial, password, phrase)
    root, where, restore = written("Make a recovery system the main one")
    points, remove_point, remove_old = written("Remove what you no longer need")
    require(root == "sudo -i\n", "The trial gets its root shell in the written way")
    with machine.boot("destroyed"):
        started(trial, "destroyed", password, phrase)
        report = trial.facts("updated-arch", f"yes | kazeni-update\n{BOOT}", 900)
        newer = report["installed"]
        require(newer != older and report["image"] == "fits", "The trial needs a newer kernel")
        trial.step("destroy", """echo kept > /home/tester/after-update; echo gone > /etc/after-update
cd /boot/loader/entries; bootctl set-oneshot $(ls kazeni-recovery*.conf | tail -1)
head -c 1000000 /boot/initramfs-linux.img > /root/cut; cp /root/cut /boot/initramfs-linux.img
rm -r /usr/lib/systemd /usr/lib/modules; sync""")
        machine.guest.terminate()  # It cannot shut down any more.
        machine.guest.wait(timeout=60)
    with machine.boot("recovery-restore"):
        started(trial, "recovery-restore", password, recovery)
        report = trial.step("restore", f"{where}\n{restore}", 120)
        require(report.startswith("/kazeni-recovery-") and "Done. Restart and choose Kazeni." in report, "A written step failed")
        off(machine)
    with machine.boot("restored"):
        started(trial, "restored", password, phrase)
        report = trial.facts("restored-state", f'{BOOT}\necho "root $(findmnt -no FSROOT /)"\necho "home $(cat /home/tester/after-update)"\n'
                             'echo "etc $(cat /etc/after-update 2>&1 | grep -c gone)"\n'
                             'echo "failed-units $(systemctl --failed --no-legend --plain | wc -l)"')
        require((report["root"], report["running"], report["kernel"], report["image"]) == ("/@", older, "same", "fits"),
                f"The recovery system is not the main one: {report}")
        require((report["home"], report["etc"], report["failed-units"]) == ("kept", "0", "0"), f"Something else is wrong: {report}")
        report = trial.facts("restored-update", f"yes | kazeni-update\n{BOOT}", 900)
        require(report["installed"] == newer and (report["kernel"], report["image"], report["marker"]) == ("same", "fits", "no"),
                f"The restored system does not update: {report}")
        off(machine)
    with machine.boot("restored-updated"):
        started(trial, "restored-updated", password, phrase)
        example = re.compile(r"(?m)^point=.*$")
        require(len(example.findall(remove_point)) == 1, "The written steps name no recovery point")
        report = trial.step("remove-old", f"uname -r; {points}{remove_old}"
                            f"{example.sub('point=$(ls /boot/kazeni-recovery | head -1)', remove_point)}"
                            "ls /boot/kazeni-recovery | wc -l; ls /boot/loader/entries | grep -c kazeni-recovery; btrfs subvolume list / "
                            "| grep -c 'path kazeni-recovery-[^/]*$'; btrfs subvolume list / | grep -c broken; kazeni-update", 240)
        require(report.startswith(newer) and "\n1\n1\n1\n0\n" in report and "No updates are waiting" in report,
                "The restored system or the removal is wrong")
        off(machine)


PARTS = {"version": trial_version, "kernel": trial_kernel, "restore": trial_restore}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--part", choices=PARTS, help="only this part of the trial")
    parser.add_argument("--quickshell", type=Path, metavar="DIRECTORY",
                        help="an earlier package source, to use its Quickshell instead of compiling it for some minutes")
    parser.add_argument("--disk", type=Path, metavar="DIRECTORY",
                        help="keep the installed disk here, and use it again instead of a new installation")
    args = parser.parse_args()
    output, image = args.output.resolve(), args.image.resolve(strict=True)
    installed = guest_image.check(image)["version"]
    vm.find_firmware()  # Fail before the slow steps.
    major, minor, patch = map(int, installed.split("."))
    new, old = f"{major}.{minor}.{patch + 1}", f"{major}.{max(minor - 1, 0)}.9"
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="kazeni-update-", dir=output) as temporary:
        path = Path(temporary)
        # A keyring of this run. Its short path keeps the socket of gpg-agent within its limit.
        with tempfile.TemporaryDirectory(prefix="kazeni-keys-") as keys:
            os.environ["GNUPGHOME"] = keys
            try:
                repos = repositories(path, installed, new, old, args.quickshell)
            finally:
                subprocess.run(["gpgconf", "--kill", "gpg-agent"], check=False)
        print("Repositories are ready", flush=True)

        base = (args.disk or path / "installed").resolve()
        secrets = base / "secrets.json"  # The random passwords of this disposable disk.
        machine = install_test.Console(base, output)
        if not secrets.exists():
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
            subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "target.qcow2", "32G"], cwd=base, check=True)
            answers = install_test.install(machine, image)
            secrets.touch(mode=0o600)
            secrets.write_text(json.dumps(answers))
        password, phrase, recovery = json.loads(secrets.read_text())
        machine.network = "user,model=virtio-net-pci"
        server = Server(output, image)
        for name in [args.part] if args.part else PARTS:
            machine.path = path / f"machine-{name}"
            machine.path.mkdir()
            subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", base / "target.qcow2",
                            "target.qcow2"], cwd=machine.path, check=True)
            PARTS[name](Trial(machine, server, new, old), repos, password, phrase, recovery, installed)
            shutil.rmtree(machine.path)  # Some GiB.
            print(f"The part {name} passed", flush=True)
    print(f"PASS: {installed} was updated to {new} in every part that was tried: {', '.join([args.part] if args.part else PARTS)}.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"FAIL: {error}")
