#!/usr/bin/env python3
"""Update an installed Kazeni system to pretend next versions and roll it back, in a disposable machine.

The trial installs the image, builds package sources with keys made for this run, and serves them on this computer's
loopback address. Each release names a later day of Arch than the image. The parts of the trial are:

  sources     build two releases, and copies that each have one thing wrong
  install     install the image
  guest-image replace the image for virtual machines
  kernel      go back to an older kernel, stop the next update with Ctrl+C while the boot image is made, and repair that.
              Then boot the recovery entry with the older kernel, show that the Store and the updater change nothing
              there, and start the repaired main system
  restore     update an older Arch, destroy that system, boot the recovery entry and make it the main system with the
              commands of docs/recovery.md
  update      the notice, every refusal before an update, and the update of Arch and Kazeni together
  signed-in   the desktop after it, the Store, a server that mixes two releases, a replaced and a revoked signing key,
              a half finished upload
  recovery    boot the entry from before the update
  mirrors     interrupt the removal of the source, finish it, and follow the current mirrors of Arch
  back        add the source again and go back to the tested set
  key         move the clock to the end of the signing key and past it, and renew the key without a new release

Each part goes on with the disk of the one before, but guest-image, kernel and restore have their own copies of the
installed disk, which are deleted afterwards. It ends with PASS, or with the first step that failed. The screens and
the reports of the machine are in the output directory. The machine needs the internet for the packages of Arch. The
signing key of the second release is valid for 16 days, so finish a trial that you do in parts within two weeks.
"""
import argparse
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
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
echo "packages $(pacman -Q | sha256sum | cut -c1-16)"
echo "lists $(cd /var/lib/pacman/sync; sha256sum *.db* | sha256sum | cut -c1-16)"
echo "servers $(cat /etc/pacman.conf /etc/pacman.d/kazeni.conf /etc/pacman.d/mirrorlist | sha256sum | cut -c1-16)"
echo "unfinished $(ls /var/lib/kazeni | grep -E "^(unfinished|switched.json)$" | tr "\n" " ")"
echo "system-runs $(cat /etc/kazeni-trial 2>/dev/null | wc -l)"
echo "user-runs $(cat /home/tester/kazeni-trial 2>/dev/null | wc -l)"
echo "live $(pacman -Qq kazeni-live 2>/dev/null)"
"""
# The power goes in the middle of `source remove`, in front of the named step of the installed updater.
CUT = r"""
python3 -B - {step} <<'END'
import importlib.machinery, importlib.util, os, signal, sys
loader = importlib.machinery.SourceFileLoader("update", "/usr/local/bin/kazeni-update")
update = importlib.util.module_from_spec(importlib.util.spec_from_loader("update", loader))
loader.exec_module(update)
getattr(update, sys.argv[1])  # The step must exist.
setattr(update, sys.argv[1], lambda *_, **__: os.kill(os.getpid(), signal.SIGKILL))
update.main(["source", "remove"])
END
echo "cut $?"
"""
# Every installed package must have the version of the lists. The list of Kazeni counts before those of Arch.
TESTED = r"""
pacman -Sl kazeni core extra | awk 'NR == FNR { have[$1] = $2; next } !($2 in seen) { seen[$2] = 1
    if ($2 in have) { count++; if (have[$2] != $3) print "different", $2, have[$2], $3 } }
    END { print "compared", count }' <(pacman -Q) -
grep ^Server /etc/pacman.d/mirrorlist
pacman -Q linux hyprland qt6-base quickshell systemd
"""
AS_USER = ("runuser -u tester -- env XDG_RUNTIME_DIR=/run/user/$(id -u tester) "
           "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u tester)/bus ")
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
# Files of Kazeni that no package owns. Programs create the .cache files on every Arch system.
UNOWNED = r"""
pacman -Qlq | sed 's,/$,,' | sort -u > /tmp/owned
find /usr /opt /etc /var/lib/kazeni -xdev -type f -o -xdev -type l | sort > /tmp/present
comm -13 /tmp/owned /tmp/present | grep -E '^/opt/|^/usr/local/|kazeni' | grep -v '[.]cache$'
"""
INSTALLER_FILES = {  # Settings that the installer or the updater wrote for this computer.
    "/etc/kazeni-firewall/settings.json",
    "/etc/kazeni-installed", "/etc/mkinitcpio.conf.d/kazeni.conf", "/etc/sudoers.d/kazeni-admin",
    "/etc/pacman.d/kazeni.conf", "/opt/kazeni/out/guest.iso",
    "/var/lib/kazeni/migrations.json", "/var/lib/kazeni/migrations.lock",
    "/etc/fonts/conf.d/64-kazeni-cjk.conf",  # A link that fontconfig's hook makes once, so that it stays away when it is deleted.
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Server(ThreadingHTTPServer):
    """Serves one repository and the steps to the machine, and takes the reports of the steps."""
    daemon_threads = True

    def __init__(self, output, image, port):
        # The same port in every part, because the installed system remembers the address.
        super().__init__(("127.0.0.1", port), Handler)
        self.address = f"10.0.2.2:{self.server_port}"  # The loopback address of this computer, seen from the machine.
        self.output, self.image, self.repository, self.steps, self.reports = output, image, None, {}, {}
        self.asked = []  # The files of the source that the machine wanted.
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
        elif kind == "kazeni":
            self.server.asked.append(name)
            path = (self.server.repository / name).resolve() if self.server.repository else None
            if path and path.is_relative_to(self.server.repository.resolve()) and path.is_file():
                content = path.read_bytes()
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
    def __init__(self, machine, server, plan):
        self.machine, self.server, self.plan = machine, server, plan
        self.password, self.phrase, self.recovery = plan["secrets"]
        self.add = f"kazeni-update source add http://{server.address}/kazeni"

    def source(self, name):
        return self.plan["work"] / "sources" / name

    def start(self, name, script):
        """Run a script in the open terminal, with the keyboard as its input."""
        server = self.server
        server.started.discard(name)
        server.reports.pop(name, None)
        # The script starts once, also if it was typed twice.
        server.steps[name] = f'[ "$(curl -s http://{server.address}/start/{name})" = go ] || exit\n{script}'
        for _ in range(4):
            self.machine.send(f"clear\ncurl -s {server.address}/step/{name} -o s; bash s\n")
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
        # Use the step's keyboard retries before authentication. The fetched script keeps
        # the sudo prompt text out of the terminal until sudo actually requests the password.
        prompt = "Kazeni trial password for tester"
        ready = f"root ready {secrets.token_hex(16)}"
        self.start(name, f"""rc=$(mktemp) || exit 1
trap 'rm -f -- "$rc"' EXIT
cat > "$rc" <<'END'
[ ! -r ~/.bashrc ] || . ~/.bashrc
kazeni_trial_ready() {{
    unset PROMPT_COMMAND
    [ "$(id -u)" = 0 ] || return
    # Long updates can outlast the desktop's idle lock.
    pkill -x hypridle
    curl -fsS --max-time 10 -X PUT --data-binary '{ready}' http://{self.server.address}/report/{name}
}}
PROMPT_COMMAND=kazeni_trial_ready
END
sudo -k -p '{prompt}: ' -i -- bash --rcfile "$rc" -i
""")
        self.machine.expect(name, prompt)
        self.machine.send(password, "\n")
        # A dropped key can leave sudo waiting or return us to tester. In either
        # case stop without sending more keys or capturing a potentially echoed secret.
        failure = f"{name}: sudo did not confirm an interactive root shell after password entry"
        try:
            report = self.server.wait(name, 90)
        except RuntimeError as error:
            raise RuntimeError(failure) from error
        require(report == ready, failure)

    def refused(self, name, repository, reason, before, *, command="kazeni-update", changes=(), timeout=180):
        """The updater must stop with this reason and leave the system as it was."""
        self.server.repository = repository and self.source(repository)
        report = self.step(name, f'{command}; echo "status $?"\n{STATE}', timeout)
        require("status 1" in report and reason in " ".join(report.split()), f"{name}: expected {reason!r}")
        after = dict(line.partition(" ")[::2] for line in report.split("status 1", 1)[1].strip().splitlines())
        different = {key for key in before if before[key] != after.get(key)}
        require(different <= set(changes), f"{name}: {different} changed")
        print(name, "refused", flush=True)
        return after

    def tested(self, name, arch):
        """Everything is exactly as in the release, and pacman stays there."""
        report = self.step(name, TESTED + 'pacman -Syu --noconfirm | tail -n 2; echo "status $?"', 120)
        compared = int(re.search(r"^compared (\d+)", report, re.M)[1])
        require("different" not in report and compared > 400, f"{name}: the packages are not the tested ones")
        require(f"/repos/{arch.replace('-', '/')}/" in report, f"{name}: the servers are not those of {arch}")
        require("there is nothing to do" in report, f"{name}: a manual pacman -Syu would leave the tested set")

    def update(self, name, version, timeout=1200):
        """Update as a person does, with pacman's question."""
        # The pointer can cover a line in the middle of the screen, so the end is reported and not read.
        self.start(name, f"kazeni-update; curl -sT /etc/kazeni-installed http://{self.server.address}/report/{name}\n")
        self.machine.expect(f"{name}-question", "Proceed with installation", 240)
        self.machine.send("\n")
        require(self.reported(name, timeout).strip() == version, "The update did not finish")

    def clock(self, moment):
        """Set the clock of the machine. It is right again after a restart, because the machine starts with this one's."""
        return f"timedatectl set-ntp false; date --utc --set=@{moment}; "

    def look(self):
        """The daily check, now. Its timer waits up to an hour, and a clock that moves can start it too, so that the limit of
        four starts in twelve hours would be reached."""
        return f"{AS_USER} systemctl --user reset-failed kazeni-update-check; {AS_USER} systemctl --user start kazeni-update-check"

    def click_mark(self, frame):
        """Find the mark of an urgent release in the bar by its colour, and click on it."""
        from PIL import Image

        screen = Image.open(frame).convert("RGB")
        warn = 0xF2, 0xCF, 0x7E
        spots = [x for x in range(screen.width) for y in range(30)
                 if max(abs(a - b) for a, b in zip(screen.getpixel((x, y)), warn)) < 24]
        require(spots, "The bar has no mark of an urgent release")
        move = f"hl.dsp.cursor.move({{ x = {(spots[0] + spots[-1]) // 2}, y = 17 }})"
        self.step("pointer", f"(sleep 5; {AS_USER} hyprctl --instance 0 dispatch '{move}') >/dev/null 2>&1 &")
        self.machine.send(("meta_l", "2"), 7)
        with vm.monitor(self.machine.path) as stream:
            for down in (True, False):
                vm.qmp_command(stream, "input-send-event", events=[dict(type="btn", data=dict(down=down, button="left"))])
                time.sleep(.2)

    def off(self):
        self.machine.send("sync\nsystemctl poweroff\n")
        self.machine.guest.wait(timeout=90)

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


class Keys:
    """The main key, as on the owner's offline computer, and a build computer that only gets signing keys."""

    def __init__(self, folder):
        self.main, self.build = folder / "main", folder / "build"

    def gpg(self, home, *args, data=None):
        return subprocess.run(["gpg", "--homedir", home, "--batch", "--yes", "--quiet", "--pinentry-mode", "loopback",
                               "--passphrase", "", *args], check=True, stdout=subprocess.PIPE, input=data).stdout

    def listed(self, home):
        return [line.split(":")[9] for line in self.gpg(home, "--with-colons", "--list-keys").decode().splitlines()
                if line.startswith("fpr:")]

    def create(self, home, name):
        home.mkdir(mode=0o700, parents=True)
        self.gpg(home, "--quick-generate-key", f"{name} (TEST ONLY)", "ed25519", "cert", "never")
        self.fingerprint = self.listed(home)[0]

    def add_signing_key(self, days=30):
        self.gpg(self.main, "--quick-add-key", self.fingerprint, "ed25519", "sign", f"{days}d")
        signer = self.listed(self.main)[-1]
        self.build.mkdir(mode=0o700, exist_ok=True)
        self.gpg(self.build, "--import", data=self.gpg(self.main, "--export-secret-subkeys", f"{signer}!"))
        return signer

    def revoke(self, number):
        subprocess.run(["gpg", "--homedir", self.main, "--no-tty", "--quiet", "--pinentry-mode", "loopback", "--passphrase",
                        "", "--command-fd", "0", "--edit-key", self.fingerprint], check=True, stdout=subprocess.DEVNULL,
                       input=f"key {number}\nrevkey\ny\n0\n\ny\nsave\n".encode())
        self.gpg(self.build, "--import", data=self.gpg(self.main, "--export"))


def change(path, old, new):
    text = path.read_text()
    require(text.count(old) == 1, f"The trial must adapt its change of {path.name}")
    path.write_text(text.replace(old, new))


def pretend(folder, installed, version, arch, first):
    """Copy the source under another version and day of Arch. The first one has a visible change and three migrations."""
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0")
    for name in filter(None, names):
        source, target = ROOT / name, folder / name
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
    for path in [folder / "packaging/PKGBUILD", *(folder / "kazeni").glob("*.py")]:
        path.write_text(path.read_text().replace(installed, version))
    (folder / "packaging/arch-date").write_text(arch + "\n")
    change(folder / "desktop/system_ui.py", 'self.card(page, "Kazeni OS")', f'self.card(page, "{MARK}")')
    steps = {
        f"system/{version}-01-trial": "echo done >> /etc/kazeni-trial",
        f"user/{version}-01-trial": 'echo done >> "$HOME/kazeni-trial"',
        # Fails until the owner repairs the cause. It must neither block the sign-in nor stay hidden.
        f"user/{version}-02-needs-repair": '[[ -e $HOME/repaired ]] || { echo "The trial wants a file."; exit 1; }',
    }
    for name, line in steps.items() if first else ():
        path = folder / "packaging/migrations" / name
        path.write_text(f"#!/bin/bash\nset -eu\n{line}\n")
        path.chmod(0o755)
    # build-repository takes only what is committed.
    for command in (("init", "-q"), ("add", "-A"), ("-c", "user.name=trial", "-c", "user.email=trial@localhost", "commit",
                                                    "-qm", version)):
        subprocess.run(["git", "-C", folder, *command], check=True)
    return folder


def build(source, keys, target, *flags):
    log = target.with_suffix(".log")
    with log.open("w") as stream:
        status = subprocess.run([source / "scripts/build-repository", "--test", *flags, "--key", keys.fingerprint, target],
                                stdout=stream, stderr=subprocess.STDOUT, env=dict(os.environ, GNUPGHOME=keys.build)).returncode
    require(status == 0, f"The source was not built. See {log}")
    shutil.rmtree(source)


def copy(source, target):
    shutil.copytree(source, target, copy_function=os.link)
    return target


def replace(path, content):
    """The copies are links to the files of the good source, so never write into one."""
    path.unlink()
    path.write_bytes(content)


def restate(source, target, keys, home, signer, key=None, **changes):
    """A copy of a source whose release says something else."""
    row = json.loads((source / "release.json").read_text())
    words = json.loads(row["statement"])
    for name, value in changes.items():
        words["databases"].update({name: value}) if name in words["databases"] else words.update({name: value})
    row["statement"] = json.dumps(words)
    row["signature"] = keys.gpg(home, "--local-user", f"{signer}!", "--armor", "--detach-sign",
                                data=row["statement"].encode()).decode()
    row["key"] = key or row["key"]
    replace(copy(source, target) / "release.json", json.dumps(row).encode())


def signing_end(keys, signer):
    """When a signing key ends, from the list of the build computer."""
    rows = [line.split(":") for line in keys.gpg(keys.build, "--with-colons", "--list-keys").decode().splitlines()]
    return next(int(rows[index - 1][6]) for index, row in enumerate(rows) if row[0] == "fpr" and row[9] == signer)


def sources(plan, quickshell):
    """Build two good sources, and copies that each have one thing wrong."""
    folder, keys, intruder = plan["work"] / "sources", Keys(plan["work"] / "keys"), Keys(plan["work"] / "keys/intruder")
    folder.mkdir()
    keys.create(keys.main, "Kazeni trial")
    first = keys.add_signing_key()
    intruder.create(intruder.main, "Intruder")
    stranger = intruder.add_signing_key()
    stolen = keys.gpg(keys.main, "--export-secret-subkeys", f"{first}!")
    plan["key"] = keys.fingerprint
    good, new, next_one, arch = folder / "good", plan["new"], plan["next"], plan["arch"]
    if quickshell:  # The same package from an earlier source, instead of compiling it for some minutes.
        (good / "0.0.0-0").mkdir(parents=True)
        for path in quickshell.glob("quickshell-*.pkg.tar.zst"):
            path = shutil.copy2(path, good / "0.0.0-0")
            keys.gpg(keys.build, "--local-user", f"{first}!", "--detach-sign", path)  # A build uses only what its key signed.
    build(pretend(folder / "source", plan["installed"], new, arch, True), keys, good, "--urgent")
    shutil.rmtree(good / "0.0.0-0", ignore_errors=True)
    old_key = json.loads((good / "release.json").read_text())["key"]
    place = f"{new}-1"

    restate(good, folder / "other-key", intruder, intruder.build, stranger, intruder.gpg(intruder.main, "--armor", "--export")
            .decode())
    restate(good, folder / "forged", intruder, intruder.build, stranger)
    changed = json.loads((good / "release.json").read_text())
    changed["statement"] = changed["statement"].replace(arch, plan["day"])
    replace(copy(good, folder / "changed") / "release.json", json.dumps(changed).encode())
    now = int(time.time())
    restate(good, folder / "older-kazeni", keys, keys.build, first, version="0.1.0-1", published=now)
    restate(good, folder / "other-arch-list", keys, keys.build, first, core="0" * 64)
    # The list is complete and signed, but it is not the one of this release.
    restate(good, folder / "other-list", keys, keys.build, first, kazeni="0" * 64)
    (copy(good, folder / "no-list") / place / "kazeni.db").unlink()
    (copy(good, folder / "no-package") / place / f"kazeni-desktop-{place}-x86_64.pkg.tar.zst").unlink()
    for path in (copy(good, folder / "wrong-package") / place).glob("kazeni-*.pkg.tar.zst"):
        replace(path.with_name(path.name + ".sig"), intruder.gpg(intruder.build, "--detach-sign", "--output", "-", path))

    # The second release has another signing key, and the first key is revoked.
    copy(good, folder / "good-2")
    time.sleep(2)
    # Computers warn 14 days before the end. The last part moves the clock there, and the certificates of the archive of
    # Arch must still be valid then.
    second = keys.add_signing_key(16)
    plan["ends"] = signing_end(keys, second)
    keys.revoke(1)
    # A build does not believe the revoked key either, and would compile Quickshell once more.
    for path in (folder / "good-2" / place).glob("quickshell-*.pkg.tar.zst"):
        replace(path.with_name(path.name + ".sig"),
                keys.gpg(keys.build, "--local-user", f"{second}!", "--detach-sign", "--output", "-", path))
    build(pretend(folder / "source", plan["installed"], next_one, arch, False), keys, folder / "good-2")
    good, place = folder / "good-2", f"{next_one}-1"
    (copy(good, folder / "no-list-2") / place / "kazeni.db").unlink()
    (copy(good, folder / "no-package-2") / place / f"kazeni-desktop-{place}-x86_64.pkg.tar.zst").unlink()
    now = int(time.time())
    restate(good, folder / "earlier-day", keys, keys.build, second, arch=plan["day"], published=now)
    restate(good, folder / "replayed", keys, keys.build, second, published=now - 86400)
    # GnuPG itself refuses to sign with a revoked key, but a thief has a copy that does not know about it.
    thief = plan["work"] / "keys/thief"
    thief.mkdir(mode=0o700)
    keys.gpg(thief, "--import", data=stolen)
    restate(good, folder / "revoked", keys, thief, first, old_key, published=now, version="9.0.0-1")
    # The first release says what it always said, but its folder has the second one, signed with the stolen first key.
    mixed = copy(folder / "good", folder / "mixed") / f"{new}-1"
    shutil.rmtree(mixed)
    copy(good / place, mixed)
    for path in mixed.glob("*.sig"):
        replace(path, keys.gpg(thief, "--local-user", f"{first}!", "--detach-sign", "--output", "-", path.with_suffix("")))

    # The second key gets a later end, without a new release.
    keys.gpg(keys.main, "--quick-set-expire", keys.fingerprint, "90d", second)
    renewed = plan["work"] / "keys/renewed.asc"
    renewed.write_bytes(keys.gpg(keys.main, "--armor", "--export", keys.fingerprint))
    subprocess.run([sys.executable, ROOT / "scripts/package_source.py", "publish-key", renewed, copy(good, folder / "renewed")],
                   check=True, stdout=subprocess.DEVNULL)
    for home in (keys.main, keys.build, intruder.main, intruder.build, thief):
        subprocess.run(["gpgconf", "--homedir", home, "--kill", "gpg-agent"], check=False)


def replaced_image(trial):
    machine = trial.machine
    with machine.boot("guest-image"):
        machine.login(trial.password, trial.phrase)
        machine.expect("welcome", "Make Kazeni yours", 90)
        machine.send(("meta_l", "q"), 2)
        trial.terminal("guest-image-terminal")
        trial.become_root("guest-image-sudo", trial.password)
        trial.guest_image(trial.plan["installed"], trial.state("state-guest-image"))


def started(trial, name, first=False, phrase=None):
    trial.machine.login(trial.password, phrase or trial.phrase)
    if first:
        trial.machine.expect(f"{name}-welcome", "Make Kazeni yours", 120)
        trial.machine.send(("meta_l", "q"), 2)
    else:
        time.sleep(15)
    trial.terminal(f"{name}-terminal")
    trial.become_root(f"{name}-sudo", trial.password)


def older_arch(trial):
    machine = trial.machine
    day = date.fromisoformat(trial.plan["day"]) - timedelta(days=21)
    with machine.boot("older"):
        started(trial, "older", first=True)
        trial.step("skip-first-start", "echo 1 > /home/tester/.local/state/kazeni/welcome-complete")
        report = trial.facts("older-arch", f"""cp /etc/pacman.d/mirrorlist /root/mirrorlist
echo 'Server = https://archive.archlinux.org/repos/{day:%Y/%m/%d}/$repo/os/$arch' > /etc/pacman.d/mirrorlist
date +%T; pacman -Syy --noconfirm --noprogressbar && pacman -S --noconfirm --noprogressbar {OLDER}; date +%T
cp /root/mirrorlist /etc/pacman.d/mirrorlist
{BOOT}""", 1200)
        require(report["installed"] != report["running"], f"Arch of {day} has the same kernel. Choose another day")
        require((report["kernel"], report["image"]) == ("same", "fits"), "The older kernel was not installed")
        trial.off()
    return report["installed"]


def kernel_update(trial, older):
    machine, server, plan = trial.machine, trial.server, trial.plan
    server.repository = trial.source("good")
    with machine.boot("kernel"):
        started(trial, "kernel")
        report = trial.step("kernel-source", f"{trial.add} --fingerprint {plan['key']}; "
                            f"kazeni-store-action plan install tree\n{BOOT}", 60)
        require(f"running {older}" in report, "The older kernel does not run")
        # The Store must work before the first update from a new source. It may only refuse because updates wait.
        require("could not find database" not in report, "The Store fails right after source add")

        server.steps["making-image"] = ""
        watcher = (f"until pgrep -f bin/mkinitcpio; do sleep .1; done; sleep 1; systemd-inhibit --list --no-pager > /tmp/held; "
                   f"curl -sT /tmp/held http://{server.address}/report/making-image")
        trial.start("kernel-update", f"({watcher}) >/dev/null 2>&1 &\nkazeni-update\n")
        machine.expect("kernel-question", "Proceed with installation", 180)
        machine.send("\n")
        inhibited = trial.reported("making-image", 1200)
        machine.send(("ctrl", "c"))
        require("Packages are being changed" in inhibited, "Sleep and shutdown were not held off")
        machine.expect("kernel-interrupted", "Repair it now", 120)
        machine.send("n\n", 1)
        report = trial.step("kernel-advice", f"kazeni-update --checkpoint-only; kazeni-update status\n{BOOT}", 60)
        flat = " ".join(report.split())
        require("marker yes" in report and "Do not restart this computer" in flat and "Reboot before" not in flat,
                "The advice about the interrupted update is wrong")
        require("image unfit" in report, "The trial interrupted the boot image too late")
        trial.start("kernel-repair", "kazeni-update; curl -sT /etc/kazeni-installed "
                    f"http://{server.address}/report/kernel-repair\n")
        machine.expect("repair-offered", "Repair it now", 60)
        machine.send("\n")
        machine.expect("repair-question", "Proceed with installation", 60)
        machine.send("\n")
        require(trial.reported("kernel-repair", 1200).strip() == plan["new"], "The repaired system has another version")
        report = trial.facts("kernel-repaired", BOOT)
        require(report["installed"] != older and report["marker"] == "no"
                and (report["kernel"], report["image"]) == ("same", "fits"), f"The repair is not complete: {report}")
        trial.step("choose-old-kernel", "cd /boot/loader/entries; bootctl set-oneshot $(ls kazeni-recovery*.conf | tail -1)")
        trial.off()
    return report["installed"]


def recovery_changes_nothing(trial, older, newer):
    """The recovery system has the older kernel, but it shares /boot with the main system, which needs the newer one."""
    machine = trial.machine
    files = "(cd /boot; find . -type f ! -name '*random-seed*' | sort | xargs -d '\\n' sha256sum) | sha256sum | cut -c1-16"
    with machine.boot("recovery-store"):
        started(trial, "recovery-store", phrase=trial.recovery)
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
        trial.off()
    print(f"The recovery system with {older} left /boot with {newer} alone", flush=True)


def repaired_start(trial, kernel):
    with trial.machine.boot("repaired"):
        started(trial, "repaired")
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
        trial.server.repository = trial.source("good")
        report = trial.step("repaired-nothing", "kazeni-update; kazeni-update status", 180)
        require("No updates are waiting" in report and "did not finish" not in report,
                "The repaired system still has something to do")
        trial.tested("tested-set-repaired", trial.plan["arch"])


def kernel(trial):
    older = older_arch(trial)
    newer = kernel_update(trial, older)
    recovery_changes_nothing(trial, older, newer)
    repaired_start(trial, newer)
    print(f"The kernel went from {older} to {newer}", flush=True)


def written(heading):
    """The commands below a heading of docs/recovery.md, one text for each block."""
    text = (ROOT / "docs/recovery.md").read_text().partition(f"\n### {heading}\n")[2].partition("\n## ")[0].partition("\n### ")[0]
    blocks = [re.sub(r"(?m)^   ", "", block) for block in re.findall(r"(?ms)^ *```sh\n(.*?)^ *```$", text)]
    require(blocks, f"docs/recovery.md has no commands for {heading!r}")
    return blocks


def restore(trial):
    machine = trial.machine
    older = older_arch(trial)
    root, where, commands = written("Make a recovery system the main one")
    points, remove_point, remove_old = written("Remove what you no longer need")
    require(root == "sudo -i\n", "The trial gets its root shell in the written way")
    with machine.boot("destroyed"):
        started(trial, "destroyed")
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
        started(trial, "recovery-restore", phrase=trial.recovery)
        report = trial.step("restore", f"{where}\n{commands}", 120)
        require(report.startswith("/kazeni-recovery-") and "Done. Restart and choose Kazeni." in report, "A written step failed")
        trial.off()
    with machine.boot("restored"):
        started(trial, "restored")
        report = trial.facts("restored-state", f'{BOOT}\necho "root $(findmnt -no FSROOT /)"\necho "home $(cat /home/tester/after-update)"\n'
                             'echo "etc $(cat /etc/after-update 2>&1 | grep -c gone)"\n'
                             'echo "failed-units $(systemctl --failed --no-legend --plain | wc -l)"')
        require((report["root"], report["running"], report["kernel"], report["image"]) == ("/@", older, "same", "fits"),
                f"The recovery system is not the main one: {report}")
        require((report["home"], report["etc"], report["failed-units"]) == ("kept", "0", "0"), f"Something else is wrong: {report}")
        report = trial.facts("restored-update", f"yes | kazeni-update\n{BOOT}", 900)
        require(report["installed"] == newer and (report["kernel"], report["image"], report["marker"]) == ("same", "fits", "no"),
                f"The restored system does not update: {report}")
        trial.off()
    with machine.boot("restored-updated"):
        started(trial, "restored-updated")
        example = re.compile(r"(?m)^point=.*$")
        require(len(example.findall(remove_point)) == 1, "The written steps name no recovery point")
        report = trial.step("remove-old", f"uname -r; {points}{remove_old}"
                            f"{example.sub('point=$(ls /boot/kazeni-recovery | head -1)', remove_point)}"
                            "ls /boot/kazeni-recovery | wc -l; ls /boot/loader/entries | grep -c kazeni-recovery; btrfs subvolume list / "
                            "| grep -c 'path kazeni-recovery-[^/]*$'; btrfs subvolume list / | grep -c broken; kazeni-update", 240)
        require(report.startswith(newer) and "\n1\n1\n1\n0\n" in report and "No updates are waiting" in report,
                "The restored system or the removal is wrong")
        trial.off()


def update(trial):
    machine, plan, installed = trial.machine, trial.plan, trial.plan["installed"]
    with machine.boot("before"):
        machine.login(trial.password, trial.phrase)
        machine.expect("welcome", "Make Kazeni yours", 90)
        machine.send(("meta_l", "q"), 2)
        trial.terminal("before-terminal")
        # Closing the first-start window does not end it, so it would open again after each sign-in.
        trial.step("skip-first-start", "echo 1 > ~/.local/state/kazeni/welcome-complete")
        report = trial.step("status-without-source", "kazeni-update status; kazeni-update check; fastfetch; cat /etc/issue; "
                            "systemctl --user list-timers --no-pager")
        require("Kazeni itself is not updated yet" in report, "The status must say that Kazeni is not updated yet")
        require("kazeni-update-check.timer" in report, "The timer of the daily check does not run")
        trial.become_root("before-sudo", trial.password)
        unowned = set(trial.step("unowned", UNOWNED).split("\n")) - INSTALLER_FILES - {""}
        require(not unowned, f"No package owns {sorted(unowned)}")
        before = trial.state("state-before")
        require(before["version"] == f"{installed}-1 {installed}-1", "The installed version is unexpected")
        require(before["stated"] == f"{installed} kazeni arch {installed}", "The system does not state its version")
        require(before["live"] == "", "The live package is still installed")
        report = trial.step("check-without-source", f"{trial.look()}; ls /home/tester/.local/state/kazeni")
        require("update-check" not in report, "The daily check must do nothing without a source")

        trial.refused("wrong-fingerprint", "good", "The fingerprint is different", before,
                      command=f"{trial.add} --fingerprint {'0' * 40}")
        trial.start("add-source", f"{trial.add}\n")
        machine.expect("fingerprint", "whoever holds this key")
        machine.send(plan["key"], "\n")
        time.sleep(8)
        machine.capture("source-added")
        report = trial.step("status-with-source", "kazeni-update status; cat /etc/pacman.d/mirrorlist")
        require(plan["key"] in report and trial.server.address in report, "The source was not added")
        require("/repos/" not in report, "Adding a source must not move the system yet")
        before = trial.state("state-with-source")

        # The notice, on a desktop that is not covered by a window.
        trial.step("look-soon", f"(sleep 6; {trial.look()}) >/dev/null 2>&1 &")
        machine.send(("meta_l", "2"), 9)
        machine.capture("notice-banner")
        # The banner lasts a few seconds. The notification centre keeps the message.
        machine.send(("meta_l", "n"))
        machine.expect("notice", "comes with the tested Arch packages", 40)  # OCR loses a dot of the version.
        machine.send(("esc",), 2)
        frame = machine.capture("mark-in-the-bar")
        machine.send(("meta_l", "1"), 1)
        trial.click_mark(frame)
        machine.send(8, ("meta_l", "f"))
        machine.expect("settings-by-click", "urgent update is ready", 30)  # OCR can lose the space before it.
        machine.send(("meta_l", "q"), 1, ("meta_l", "spc"), 2, "new release", 2)
        machine.capture("launcher-update")
        machine.send("\n", 6, ("meta_l", "f"), 2)
        machine.capture("settings-ready")
        machine.send(("meta_l", "q"), 1, ("meta_l", "1"), 1)
        report = trial.step("check-again", f"{trial.look()}; cat /home/tester/.local/state/kazeni/update-check.json; "
                            f"{AS_USER} kazeni-update status; journalctl -b _SYSTEMD_USER_UNIT=kazeni-update-check.service "
                            "--no-pager | tail -n 5")
        require("An urgent update is ready" in report, "The status must say that an urgent update is ready")
        trial.server.repository = None
        report = trial.step("check-failed", f"{trial.look()}; {AS_USER} kazeni-update status; "
                            f"{AS_USER} systemctl --user stop kazeni-update-check")
        require("The last check on" in report and "failed" in report, "The status must show a failed check")

        place = f"{plan['new']}-1"
        # All of them stop before the checkpoint. The list of Arch comes last, because the packages of Kazeni are right
        # there. The computer keeps them, and would not ask for them again.
        for name, reason in (
                ("other-key", "shows another main key"), ("forged", "is not signed by the key"),
                ("changed", "is not signed by the key"), ("older-kazeni", "The older version was refused"),
                ("other-list", "The package list kazeni is not the one that this release names"),
                ("no-list", f"did not give {place}/kazeni.db. It answered with the code 404"),
                ("no-package", f"did not give {place}/kazeni-desktop-{place}-x86_64.pkg.tar.zst. It answered with the code 404"),
                ("wrong-package", ".pkg.tar.zst is not signed by the key"),
                ("other-arch-list", "The package list core is not the one that this release names")):
            trial.refused(name, name, reason, before)

        trial.server.repository = trial.source("good")
        trial.update("updated", plan["new"])
        after = trial.state("state-after")
        require(after["version"] == f"{plan['new']}-1 {plan['new']}-1", "The new version is not installed")
        require(after["stated"] == f"{plan['new']} kazeni arch {plan['new']}", "The system does not state the new version")
        require(after["system-runs"] == "1", "The migration of the system did not run once")
        trial.tested("tested-set", plan["arch"])
        errors = trial.step("desktop-after", AS_USER + "hyprctl --instance 0 configerrors")
        require("error" not in errors.casefold() and "cannot" not in errors, "The running desktop shows errors")
        report = trial.step("shell-after", f"{AS_USER} qs -p /usr/share/kazeni/quickshell/shell.qml log --any-display "
                                           "| grep -c 'Configuration Loaded'")
        require(report.strip() == "1", "The running shell loaded the new files, or its log is missing")
        machine.send(("meta_l", "2"), 2)
        machine.capture("mark-gone")
        machine.send(("meta_l", "1"), 1)
        trial.off()


def signed_in(trial):
    machine, plan = trial.machine, trial.plan
    with machine.boot("updated"):
        machine.login(trial.password, trial.phrase)
        # The pop-up lasts a few seconds. The bell in the bar keeps the message.
        time.sleep(25)
        machine.capture("desktop-updated")
        machine.send(("meta_l", "n"))
        try:
            machine.expect("migration-notice", "Kazeni update failed", 60)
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
        machine.send("clear\nkazeni-settings updates\n", 5, ("meta_l", "f"), 1)
        machine.expect("settings-updated", "update trial")  # The end of MARK. OCR can lose the space before "OS".
        machine.send(("meta_l", "q"), 2)
        machine.send("clear\nkazeni-store\n", 6, ("meta_l", "f"), 2, ("end",), 3)
        machine.capture("store-updated")
        machine.send(("meta_l", "q"), 2)
        trial.become_root("updated-sudo", trial.password)
        trial.server.repository = trial.source("good")
        state = trial.state("state-updated")
        require(state["stated"].split()[0] == plan["new"], "The new version did not survive the reboot")
        require((state["system-runs"], state["user-runs"]) == ("1", "1"), "A migration did not run exactly once")
        trial.tested("tested-set-again", plan["arch"])
        # The app, its version and its server are those of the tested day.
        report = trial.step("store-installs", "yes | kazeni-store-action install tree; pacman -Q tree; "
                            "pacman -Sl extra | grep ' tree '; pacman -Sp ripgrep")
        version = re.search(r"^tree (\S+)$", report, re.M)
        require(version and f"extra tree {version[1]} [installed]" in report
                and f"/repos/{plan['arch'].replace('-', '/')}/" in report, "The Store did not use the tested set")
        state = trial.state("state-store")
        report = trial.step("nothing-waiting", "kazeni-update; ls /boot/loader/entries", 180)
        require("No updates are waiting" in report, "The second update must find nothing")

        # Somebody with a stolen key serves the next release in the folder of this one. Pacman must not even ask.
        trial.server.repository = trial.source("mixed")
        trial.server.asked.clear()
        trial.tested("mixed-by-hand", plan["arch"])
        require(not trial.server.asked, f"Pacman asked the source for {trial.server.asked}")
        report = trial.step("mixed-update", "kazeni-update", 180)
        before, state = state, trial.state("state-mixed")
        require("No updates are waiting" in report and before["packages"] == state["packages"],
                "The mixed source changed the computer")

        # A new signing key and the revocation of the first one arrive with an upload that is not finished.
        # The computer takes over the news, and the Store goes on with what is here.
        place = f"{plan['next']}-1"
        state = trial.refused("no-list-2", "no-list-2", f"did not give {place}/kazeni.db. It answered with the code 404", state)
        report = trial.step("store-after-news", "ls /var/lib/pacman/sync; yes | kazeni-store-action install ripgrep; "
                                                "pacman -Q ripgrep")
        require("kazeni.db" in report and re.search(r"^ripgrep \d", report, re.M), "The Store does not work after a revocation")
        state = trial.state("state-after-news")
        state = trial.refused("no-package-2", "no-package-2", f"kazeni-desktop-{place}-x86_64.pkg.tar.zst. It answered with the "
                              "code 404", state)
        trial.refused("revoked", "revoked", "signed by a key that its owner revoked", state)
        trial.refused("earlier-day", "earlier-day", "The earlier date was refused", state)
        trial.refused("replayed", "replayed", "The older one was refused", state)
        trial.server.repository = trial.source("good-2")
        trial.update("next-release", plan["next"])
        report = trial.step("new-key", f"gpg --homedir /etc/pacman.d/gnupg --list-options show-unusable-subkeys --list-keys "
                            f"{plan['key']}; kazeni-update status; pacman -Sl kazeni")
        require("revoked:" in report and f"kazeni {plan['next']}-1 [installed]" in report,
                "Pacman does not know the new and the revoked key")

        good = trial.source("good-2")
        names = " ".join(path.name for path in (good / place).iterdir() if "source" not in path.name)
        address = f"http://{trial.server.address}/kazeni"
        report = trial.step("local-source", f"mkdir -p /root/stick/{place}; cd /root/stick; curl -sfO {address}/release.json; "
                            f"cd {place}; for name in {names}; do curl -sfO {address}/{place}/$name; done; cd /; "
                            "kazeni-update source add /root/stick; rm -r /root/stick; kazeni-update; kazeni-update status", 180)
        require("already trusts the key" in report and "No updates are waiting" in report
                and "copied to this computer" in report, "The local source does not work")
        trial.step("choose-recovery", "cd /boot/loader/entries; "
                                      "bootctl set-oneshot $(ls kazeni-recovery*.conf | head -1); bootctl list --no-pager")
        trial.off()


def rolled_back(trial):
    machine, installed = trial.machine, trial.plan["installed"]
    with machine.boot("recovery"):
        machine.login(trial.password, trial.recovery)
        time.sleep(18)
        trial.terminal("recovery-terminal")
        state = trial.state("state-recovery")
        require(state["root"].startswith("/kazeni-recovery-"), "This is not the recovery system")
        require(state["version"] == f"{installed}-1 {installed}-1", "The previous version is not back")
        require(state["stated"] == f"{installed} kazeni arch {installed}", "The system states another version")
        require(state["system-runs"] == "0" and state["user-runs"] == "1", "The rollback kept or lost the wrong files")
        require(state["unfinished"] == "", "The checkpoint was saved in the middle of an update")
        report = trial.step("recovery-packages", "uname -r; pacman -Q linux; pacman -Qkq linux && echo complete")
        require("complete" in report, "The kernel of the recovery system is not complete")
        machine.send("clear\nkazeni-settings updates\n", 5, ("meta_l", "f"), 1)
        machine.capture("settings-recovery")
        machine.send(("meta_l", "q"), 1)


def mirrors(trial):
    """Without a source, the computer gets what is new in Arch today."""
    machine, plan = trial.machine, trial.plan
    with machine.boot("mirrors"):
        machine.login(trial.password, trial.phrase)
        time.sleep(18)
        trial.terminal("mirrors-terminal")
        trial.become_root("mirrors-sudo", trial.password)
        # At every moment the computer follows either the release or Arch itself, never one day of Arch without a source.
        for step in ("distrust", "set_source", "rmtree"):
            cut = CUT if step != "rmtree" else CUT.replace("update, sys.argv[1]", "update.shutil, sys.argv[1]")
            report = trial.step(f"removal-cut-{step}", cut.format(step=step) + "cat /etc/pacman.d/mirrorlist\n"
                                "kazeni-update status\npacman -Sy >/dev/null; echo \"pacman $?\"")
            require("cut 137" in report, "The removal was not interrupted")
            require("/repos/" not in report and "pacman 0" in report, "An interrupted removal keeps one day of Arch")
            require("The removal of the package source was interrupted" in report, "The status does not tell it")
        report = trial.step("source-removed", "kazeni-update source remove; find /var/lib/kazeni; "
                                              "cat /etc/pacman.d/mirrorlist; kazeni-update status")
        require("/repos/" not in report and ".asc" not in report and ".pkg.tar" not in report
                and "no package source" in report, "The source was not removed")
        report = trial.step("current-arch", "yes | kazeni-update | tail -n 25; pacman -Qu; pacman -Q linux systemd", 1200)
        require("Update complete" in report, "The update from the mirrors did not finish")
        trial.off()


def back(trial):
    machine, plan = trial.machine, trial.plan
    with machine.boot("current"):
        machine.login(trial.password, trial.phrase)
        time.sleep(18)
        machine.capture("desktop-current")
        trial.terminal("current-terminal")
        trial.become_root("current-sudo", trial.password)
        trial.server.repository = trial.source("good-2")
        report = trial.step("source-again", f"{trial.add} --fingerprint {plan['key']}")
        require("Run sudo kazeni-update" in report, "The source was not added")
        trial.update("back", plan["next"])
        trial.tested("tested-set-back", plan["arch"])
        trial.off()
    with machine.boot("tested"):
        machine.login(trial.password, trial.phrase)
        time.sleep(18)
        machine.capture("desktop-back")
        trial.terminal("back-terminal")
        report = trial.step("back-status", "kazeni-update check; uname -r; pacman -Q linux; hyprctl configerrors")
        require("This was the newest release" in report, "The status after going back is wrong")
        machine.send("clear\nkazeni-settings updates\n", 5, ("meta_l", "f"), 2)
        machine.capture("settings-back")
        machine.send(("meta_l", "q"), 1)


def key_ends(trial):
    """The signing key of the installed release ends. Its owner is late, and then renews it without a new release."""
    machine, plan = trial.machine, trial.plan
    with machine.boot("key"):
        machine.login(trial.password, trial.phrase)
        time.sleep(18)
        trial.terminal("key-terminal")
        trial.become_root("key-sudo", trial.password)
        trial.server.repository = trial.source("good-2")
        looked = f"{trial.look()}; {AS_USER} kazeni-update status"
        report = trial.step("key-ends-soon", trial.clock(plan["ends"] - 10 * 86400) + looked)
        require("can check new releases until" in report and "kazeni-update source remove" in report,
                "The status must say in time when the key ends")
        machine.send(("meta_l", "2"), 2, ("meta_l", "n"))
        machine.expect("key-notice", "check new releases until", 40)
        machine.send(("esc",), 1, ("meta_l", "1"), 1)

        # Past the end there are no new releases, but the computer is as useful as before.
        report = trial.step("key-ended", trial.clock(plan["ends"] + 3600) + looked)
        require("accepts no new release now" in report, "The status must say that the key ended")
        state = trial.refused("after-the-end", "good-2", "by a key that expired on", trial.state("state-key-ended"))
        trial.tested("tested-set-after-the-end", plan["arch"])
        report = trial.step("store-after-the-end", "yes | kazeni-store-action install fd; pacman -Q fd", 120)
        require(re.search(r"^fd \d", report, re.M), "The Store does not work after the end of the key")
        state = trial.state("state-after-store")

        trial.server.repository = trial.source("renewed")
        report = trial.step("key-renewed", looked)
        require("has news about its key" in report and "Install updates now" in report,
                "The status must say that the renewed key waits")
        # The terminal belongs to root here, and root has no screen.
        opened = 'hl.dsp.exec_cmd("kazeni-settings updates")'
        trial.step("open-settings", f"{AS_USER} hyprctl --instance 0 dispatch '{opened}'")
        machine.send(5, ("meta_l", "f"), 1)
        machine.expect("settings-key", "news about its key", 30)
        machine.send(("meta_l", "q"), 2)
        report = trial.step("key-taken-over", f"kazeni-update; {looked}; {STATE}", 180)
        require("No updates are waiting" in report and "This was the newest release" in report
                and "about its key. Install" not in report and "accepts no new release" not in report,
                "The renewed key was not taken over")
        after = dict(line.partition(" ")[::2] for line in report.splitlines())
        require(all(after.get(name) == state[name] for name in ("version", "packages", "checkpoints", "servers")),
                "The renewal changed more than the key")
        trial.tested("tested-set-renewed", plan["arch"])


ASIDE = {"guest-image": replaced_image, "kernel": kernel, "restore": restore}  # No later part needs their disks.
PARTS = {**ASIDE, "update": update, "signed-in": signed_in, "recovery": rolled_back, "mirrors": mirrors, "back": back,
         "key": key_ends}


def prepare(image, work):
    """What stays the same in all parts."""
    installed = guest_image.check(image)["version"]
    major, minor, patch = map(int, installed.split("."))
    day = date.fromisoformat((ROOT / "packaging/arch-date").read_text().strip())
    # The archive is complete two days later at the latest.
    arch = min(day + timedelta(days=7), date.today() - timedelta(days=2))
    require(arch > day, "The trial needs an image that is a few days older than today")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as free:
        port = free.server_port
    return dict(installed=installed, new=f"{major}.{minor}.{patch + 1}", next=f"{major}.{minor}.{patch + 2}",
                day=str(day), arch=str(arch), port=port, done=[])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work", type=Path, metavar="DIRECTORY",
                        help="keep the sources and disks here, and go on after the last part that passed")
    parser.add_argument("--only", choices=("sources", "install", *PARTS), help="only this part, and those that it needs")
    parser.add_argument("--quickshell", type=Path, metavar="DIRECTORY",
                        help="a version's directory in an earlier source, to use its Quickshell instead of compiling it")
    args = parser.parse_args()
    output, image = args.output.resolve(), args.image.resolve(strict=True)
    vm.find_firmware()  # Fail before the slow steps.
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    work = (args.work or output / "work").resolve()
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    notes = work / "trial.json"  # Also the random passwords of this disposable machine.
    plan = json.loads(notes.read_text()) if notes.exists() else prepare(image, work)
    plan["work"] = work
    before = None
    for part in ("sources", "install", *PARTS):
        if args.only and part in ASIDE and part != args.only:
            continue
        disk = work / part
        if part not in plan["done"]:
            began = time.monotonic()
            shutil.rmtree(disk, ignore_errors=True)
            if part == "sources":
                sources(plan, args.quickshell)
            else:
                disk.mkdir(mode=0o700)
                machine = install_test.Console(disk, output)
                if part == "install":
                    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "target.qcow2", "32G"], cwd=disk, check=True)
                    plan["secrets"] = install_test.install(machine, image)
                else:
                    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", before / "target.qcow2",
                                    "target.qcow2"], cwd=disk, check=True)
                    if (before / "vars.fd").exists():  # Holds the choice of the recovery entry.
                        shutil.copy2(before / "vars.fd", disk / "vars.fd")
                    machine.network = "user,model=virtio-net-pci"
                    with Server(output, image, plan["port"]) as server:
                        PARTS[part](Trial(machine, server, plan))
                        server.shutdown()
                if part in ASIDE:  # Some GiB.
                    shutil.rmtree(disk)
            plan["done"].append(part)
            notes.touch(mode=0o600)
            notes.write_text(json.dumps({name: value for name, value in plan.items() if name != "work"}))
            print(f"{part} passed after {time.monotonic() - began:.0f} s", flush=True)
        if part == args.only:
            return
        if part not in ASIDE:
            before = disk
    if not args.work:
        shutil.rmtree(work)
    print(f"PASS: {plan['installed']} was updated to {plan['next']} with the packages of {plan['arch']}, rolled back, moved to "
          "the mirrors of Arch and brought back. Bad sources were refused, a signing key ended and was renewed, an "
          "interrupted kernel was repaired, and a recovery system became the main one.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"FAIL: {error}")
