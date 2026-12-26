"""Check whether this computer can build and run Kazeni OS. It changes nothing and uses no network.

The check needs only the Python standard library. It also starts on an older Python, so that it can
say that Python is too old. For that reason this file avoids newer syntax.
"""
import argparse
import fcntl
import importlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import textwrap

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024 ** 3
PYTHON = (3, 11)
QEMU = (7, 1)  # The first version whose screendump command writes PNG files.
PYSIDE = (6, 8)
KVM_GET_API_VERSION = 0xAE00  # From linux/kvm.h. It does not create a virtual machine.
# A build of 0.49.1 used up to 9.1 GiB for the container and the finished ISO together, on top of the base image.
BUILD_DISK, ISO_DISK = 12, 2
WINDOWS_MEMORY, WINDOWS_DISK = 5, 20  # What windows_setup needs to build an image.
SYSTEM_PATH = os.defpath  # Kazeni starts QEMU and bubblewrap only from the system directories.

DEVICES = {
    "boot": ("virtio-vga", "virtio-tablet-pci", "virtio-rng-pci"),
    "agents": ("virtio-vga", "virtio-rng-pci", "virtio-blk-pci", "virtio-serial-pci", "virtserialport",
               "qemu-xhci", "usb-tablet"),
    "windows": ("VGA", "ide-hd", "nvme", "virtio-serial-pci", "virtserialport", "qemu-xhci", "usb-tablet")}
GOALS = (("build", "Build the ISO"), ("boot", "Boot the live desktop in a window or test"),
         ("agents", "Run isolated agents"), ("ci", "Run Linux CI"), ("mission", "Run Mission Control"),
         ("windows", "Run Windows CI"))
WANTED = {name: tuple(goal for goal, _ in GOALS if goal in names.split()) for name, names in {
    "every": "build boot agents ci mission windows", "vm": "boot agents ci windows", "guests": "agents ci windows"}.items()}

# Package names were checked by installing them in Arch, Debian 12 and 13, Ubuntu 24.04 and Fedora 45.
PACKAGES = {
    "python": ("python", "python3", "python3"),
    "yaml": ("python-yaml", "python3-yaml", "python3-pyyaml"),
    "venv": ("python", "python3-venv", "python3"),
    "git": ("git", "git", "git"),
    "jq": ("jq", "jq", "jq"),
    "make": ("make", "make", "make"),
    "docker": ("docker", "docker.io", "moby-engine docker-cli"),
    "qemu": ("qemu-desktop", "qemu-system-x86", "qemu-system-x86"),
    "gtk": ("qemu-ui-gtk", "qemu-system-gui", "qemu-ui-gtk"),
    "qemu-img": ("qemu-img", "qemu-utils", "qemu-img"),
    "firmware": ("edk2-ovmf", "ovmf", "edk2-ovmf"),
    "bubblewrap": ("bubblewrap", "bubblewrap", "bubblewrap"),
    "xorriso": ("libisoburn", "xorriso", "xorriso"),
    "gl": ("libglvnd", "libgl1 libegl1", "libglvnd-glx libglvnd-egl"),
    "xcb": ("xcb-util-cursor", "libxcb-cursor0", "xcb-util-cursor")}
FAMILIES = ("arch", "debian", "fedora")
INSTALL = {"arch": "sudo pacman -S --needed", "debian": "sudo apt install", "fedora": "sudo dnf install"}


def family():
    """Return arch, debian or fedora, or None, and the system's own name."""
    fields = {}
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            text = Path(path).read_text(errors="replace")
        except OSError:
            continue
        fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        break
    fields = {key: value.strip("\"'") for key, value in fields.items()}
    # Systems like RHEL say that they resemble Fedora, but they have other QEMU packages.
    ids = [fields.get("ID", "")] + [name for name in fields.get("ID_LIKE", "").split() if name != "fedora"]
    return next((name for name in ids if name in FAMILIES), None), fields.get("PRETTY_NAME") or "an unknown system"


def run(command, **options):
    """Return (exit status, output) of a short local command, or (None, why it did not run)."""
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15,
                              **(options if "input" in options else dict(options, stdin=subprocess.DEVNULL)))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    return done.returncode, done.stdout.decode(errors="replace").strip()


def version(text):
    """The first dotted number in a text as a tuple, or None."""
    match = re.search(r"\d+(?:\.\d+)+", text or "")
    return tuple(map(int, match.group().split("."))) if match else None


def size(count):
    return "{:.1f} GiB".format(count / GIB)


def nearest(path):
    return next(parent for parent in (path, *path.parents) if parent.exists())


def free(path):
    """Free bytes for the file system that holds a path, which need not exist yet."""
    try:
        return shutil.disk_usage(nearest(path)).free
    except OSError:
        return None


class Report:
    def __init__(self):
        self.checks = []

    def add(self, name, title, state, detail, goals, fix=None, packages=()):
        """``state`` is ok, note or problem. A problem stops the named goals, a note does not."""
        self.checks.append(dict(id=name, title=title, state=state, detail=detail, goals=list(goals),
                                fix=fix, packages=[packages] if isinstance(packages, str) else list(packages)))


class Doctor(Report):
    def __init__(self, root=ROOT):
        super().__init__()
        self.root = Path(root)
        self.source = (self.root / "scripts/build-iso").is_file()  # An installed system has no build scripts.
        self.modules = {}
        if sys.version_info >= PYTHON:
            for name in ("controller", "vm", "confine", "scheduler", "host_pressure", "guest_image"):
                self.modules[name] = importlib.import_module("kazeni." + name)
        self.image = self.modules["controller"].IMAGE if self.modules else None
        self.yaml = importlib.util.find_spec("yaml") is not None

    def everything(self):
        for check in (self.system, self.python, self.tools, self.processor, self.kvm, self.qemu, self.firmware,
                      self.sandbox, self.memory, self.disk, self.docker, self.guest_image,
                      self.mission, self.windows):
            check()
        return self

    def system(self):
        machine = platform.machine()
        good = sys.platform.startswith("linux") and machine in ("x86_64", "AMD64")
        self.add("architecture", "Computer", "ok" if good else "problem", "{} on {}".format(platform.system(), machine),
                 WANTED["every"], None if good else "Kazeni OS needs Linux on an x86-64 processor. "
                 "ARM and other processors are not supported.")

    def python(self):
        now = ".".join(map(str, sys.version_info[:3]))
        good = sys.version_info >= PYTHON
        self.add("python", "Python", "ok" if good else "problem", "Python " + now, WANTED["every"],
                 None if good else "Install Python 3.11 or later, for example from a newer release of your system. "
                 "Some checks below are skipped until then.", () if good else "python")
        self.add("yaml", "PyYAML", "ok" if self.yaml else "problem",
                 "installed" if self.yaml else "This Python has no PyYAML. The kazeni command needs it.", WANTED["guests"],
                 None if self.yaml else "Install the package.", () if self.yaml else "yaml")

    def tools(self):
        for name, goals, use in (("git", ("build", "agents", "ci", "windows", "mission"), "Agents and CI work on Git commits."),
                                 ("make", ("build",), "The build and test commands use it.")):
            found = shutil.which(name)
            if name == "make" and not self.source:
                continue
            self.add(name, name.capitalize(), "ok" if found else "problem", "installed" if found else
                     "{} is not installed. {}".format(name, use), goals, None if found else "Install the package.",
                     () if found else name)
        if not shutil.which("jq") and self.source:
            self.add("jq", "jq", "note", "jq is not installed. Some tests in make test are skipped without it.", ("build",),
                     "Install the package if you want to run every test.", "jq")
        if self.source and not (self.root / ".git").exists():
            self.add("checkout", "Source", "note", "This copy of the source is not a Git repository.", ("agents", "ci"),
                     "Use git clone instead of a downloaded archive. The first agent and CI run in the README need it.")

    def processor(self):
        try:
            text = Path("/proc/cpuinfo").read_text(errors="replace")
        except OSError:
            text = ""
        flags = set(next((line.split(":", 1)[1].split() for line in text.splitlines() if line.startswith("flags")), ()))
        name = "Intel VT-x" if "vmx" in flags else "AMD-V" if "svm" in flags else None
        inside = " inside a virtual machine" if "hypervisor" in flags else ""
        fix = ("Turn on nested virtualization for this virtual machine on its host." if inside else
               "Turn on virtualization in the firmware settings. It is called VT-x, AMD-V or SVM there.")
        self.add("virtualization", "CPU virtualization", "ok" if name else "problem",
                 name + inside if name else "The processor does not offer it" + inside + ".", WANTED["guests"],
                 None if name else fix)
        try:
            threads = len(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            threads = os.cpu_count() or 1
        self.add("threads", "CPU threads", "ok" if threads >= 2 else "problem", str(threads), WANTED["guests"],
                 None if threads >= 2 else "A guest needs two CPU threads.")

    def kvm(self):
        path, state, fix, detail = "/dev/kvm", "problem", None, ""
        if not os.path.exists(path):
            detail = "/dev/kvm does not exist."
            fix = ("Turn on virtualization first, then load the module with sudo modprobe kvm_intel or "
                   "sudo modprobe kvm_amd. A container needs the option --device /dev/kvm.")
        elif not os.access(path, os.R_OK | os.W_OK):
            detail = "You may not use /dev/kvm."
            fix = ("Run sudo usermod -aG kvm \"$USER\", then sign out and in again. "
                   "Members of this group can start virtual machines.")
        else:
            try:
                handle = os.open(path, os.O_RDWR | os.O_CLOEXEC)
                try:
                    answer = fcntl.ioctl(handle, KVM_GET_API_VERSION)
                finally:
                    os.close(handle)
                state, detail = ("ok", "available") if answer == 12 else ("problem", "KVM reports an unknown version.")
            except OSError as exc:
                detail = "/dev/kvm does not work: {}.".format(exc.strerror)
        if state == "problem" and fix is None:
            fix = "Restart the computer. Then check that no other program blocks KVM."
        self.add("kvm", "KVM", state, detail, WANTED["guests"], fix)
        if state == "problem":
            self.add("emulation", "Desktop without KVM", "note", "The desktop can start without KVM, but very slowly.",
                     ("boot",), "Fix KVM first. For a slow test, see the section Boot and use in docs/live.md.")

    def qemu(self):
        name = "qemu-system-x86_64"
        path = shutil.which(name, path=SYSTEM_PATH)
        if path is None:
            other = shutil.which(name)
            self.add("qemu", "QEMU", "problem", "{} is not in {}.".format(name, SYSTEM_PATH.replace(":", " or "))
                     + (" The one in {} cannot be used.".format(tilde(other)) if other else ""), WANTED["vm"],
                     "Install the package.", ("qemu", "gtk"))
            return
        _, text = run([path, "--version"])
        found = version(text)
        if found is None or found < QEMU:
            self.add("qemu", "QEMU", "problem", "Version {} is too old.".format(".".join(map(str, found)))
                     if found else "QEMU does not start: {}".format(text[:200]), WANTED["vm"],
                     "Install QEMU {}.{} or later.".format(*QEMU))
            return
        self.add("qemu", "QEMU", "ok", "version " + ".".join(map(str, found)), WANTED["vm"])
        _, listed = run([path, "-device", "help"])
        known = set(re.findall(r'name "([^"]+)"', listed))
        for goal, names in DEVICES.items():
            if missing := [device for device in names if device not in known]:
                self.add("devices-" + goal, "QEMU devices", "problem", "QEMU has no {}.".format(", ".join(missing)),
                         (goal,), "Install the complete QEMU package. A minimal one lacks these parts.", "qemu")
        if "kvm" not in run([path, "-accel", "help"])[1].split():
            self.add("accelerator", "QEMU with KVM", "problem", "This QEMU was built without KVM.", WANTED["guests"],
                     "Install QEMU from your system's own packages.", "qemu")
        if self.modules:
            # This starts QEMU without a machine, processor or memory. It quits at once.
            status, text = run([path, *self.modules["confine"].FILTER, "-machine", "none", "-display", "none",
                                "-monitor", "stdio"], input=b"quit\n")
            if status != 0:
                self.add("filter", "QEMU system call filter", "problem", "QEMU cannot limit itself: {}".format(
                    text.splitlines()[-1][:200] if text else "no message"), WANTED["guests"],
                    "Install QEMU from your system's own packages. Kazeni does not start guests without the filter.", "qemu")
        window = "gtk" in run([path, "-display", "help"])[1].split()
        screen = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
        if window and screen:
            self.add("window", "Guest window", "ok", "QEMU can open a window", ("boot",))
        else:
            self.add("window", "Guest window", "note", "QEMU has no GTK window support." if not window else
                     "There is no graphical session here.", ("boot",), "Without it make live does not work. "
                     "make boot-test does, and saves pictures of the desktop.", () if window else "gtk")

    def firmware(self):
        if not self.modules:
            return
        try:
            pair = self.modules["vm"].find_firmware()
        except ValueError as exc:
            chosen = os.environ.get("OVMF_CODE") or os.environ.get("OVMF_VARS")
            self.add("firmware", "UEFI firmware", "problem", str(exc) + "." if chosen else "No OVMF files were found.",
                     WANTED["vm"],
                     "Correct OVMF_CODE and OVMF_VARS, or unset both." if chosen else
                     "Install the package. For files in another place, set OVMF_CODE and OVMF_VARS to their paths.",
                     () if chosen else "firmware")
            return
        unreadable = [tilde(path) for path in pair if not os.access(path, os.R_OK)]
        self.add("firmware", "UEFI firmware", "problem" if unreadable else "ok",
                 "You may not read {}.".format(" and ".join(unreadable)) if unreadable
                 else " and ".join(map(tilde, pair)), WANTED["vm"],
                 "Give your account permission to read the files." if unreadable else None)

    def sandbox(self):
        if not self.modules:
            return
        fix, packages = None, ()
        if self.modules["confine"].bubblewrap():
            state, detail = "ok", "Guests without a window run in their own namespaces"
        elif not shutil.which("bwrap", path=SYSTEM_PATH):
            state, detail = "note", "bubblewrap is not installed. Guests start with less protection around QEMU."
            fix, packages = "Install the package.", "bubblewrap"
        else:
            state, detail = "note", ("The system does not let bubblewrap create namespaces. "
                                     "Guests start with less protection around QEMU.")
            fix = ("Ubuntu blocks this with AppArmor unless a profile allows bwrap. A container usually blocks it too. "
                   "See docs/isolation-review.md for what the namespaces protect.")
        self.add("bubblewrap", "Isolation of QEMU", state, detail, WANTED["guests"], fix, packages)

    def memory(self):
        if not self.modules:
            return
        scheduler = self.modules["scheduler"]
        observation = self.modules["host_pressure"].sample()
        total, now = scheduler.total_mib(), scheduler.available_mib(observation)
        spare = scheduler.HEADROOM_MIB * (1 if observation.swap_mib and observation.swap_free_mib != 0 else 2)
        group = scheduler.cgroup()
        if group and group["memory_mib"] is not None:
            total = min(total, group["memory_mib"])
        need = scheduler.VM_MIB + spare
        detail = "{:.1f} GiB, {:.1f} GiB free now".format(total / 1024, now / 1024)
        if total < need:
            state, fix = "problem", "A guest needs 3 GiB, and {} GiB must stay free beside it.".format(spare // 1024)
        elif now < need:
            state, fix = "note", ("A guest starts only when {} GiB is free. Close other programs, or it will wait."
                                  .format(need // 1024))
        else:
            slots = min(scheduler.budget(observation=observation)["vms"], len(os.sched_getaffinity(0)) // 2 or 1)
            state, fix = "ok", None
            detail += ", enough for {} guest{} at a time".format(slots, "" if slots == 1 else "s")
        self.add("memory", "Memory", state, detail, WANTED["guests"], fix)
        if total < scheduler.VM_MIB or now < scheduler.VM_MIB:
            self.add("memory-boot", "Memory for the desktop", "problem" if total < scheduler.VM_MIB else "note",
                     detail, ("boot",), "The live desktop uses 3 GiB. Close other programs first.")

    def disk(self):
        if not self.modules:
            return
        pressure = self.modules["host_pressure"]
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kazeni"
        if not os.access(nearest(state), os.W_OK | os.X_OK):
            self.add("state", "Working files", "problem", "You may not write to {}.".format(tilde(state)), WANTED["guests"],
                     "Kazeni keeps its guests there. Correct the permissions, or set XDG_STATE_HOME to another directory.")
        space = free(state)
        if space is None:
            self.add("disk", "Disk space", "note", "Unknown for {}.".format(tilde(state)), WANTED["guests"])
            return
        agent, job = pressure.DISK_FLOOR_MIB // 1024, pressure.CI_FLOOR_MIB // 1024
        enough = space >= job * GIB
        self.add("disk", "Disk space for guests", "ok" if enough else "problem",
                 "{} free for {}".format(size(space), tilde(state)), ("agents", "ci") if space < agent * GIB else ("ci",),
                 None if enough else
                 "An agent needs {} GiB free and a Linux CI job {} GiB. Free some space, or set XDG_STATE_HOME to a "
                 "directory on a larger disk.".format(agent, job))

    def docker(self):
        if not self.source:
            self.add("docker", "ISO build", "note", "An installed Kazeni does not contain the build scripts.", (),
                     "To build an image, use a copy of the source.")
            return
        goals, path = ("build",), shutil.which("docker")
        if path is None:
            self.add("docker", "Docker", "problem", "Docker is not installed.", goals,
                     "Install it, then run sudo systemctl enable --now docker.", "docker")
            return self.build_space(None)
        if "podman" in run([path, "--version"])[1].lower():
            self.add("docker", "Docker", "problem", "The docker command here is Podman.", goals,
                     "The build script needs Docker itself.", "docker")
            return self.build_space(None)
        host = os.environ.get("DOCKER_HOST") or run([path, "context", "inspect", "--format",
                                                    "{{.Endpoints.docker.Host}}"])[1].splitlines()[-1:]
        host = host if isinstance(host, str) else "".join(host)
        if not host.startswith("unix://"):  # Asking it would use the network.
            self.add("docker", "Docker", "problem", "Docker is set to use another computer.", goals,
                     "The build needs a local Docker. Choose one with docker context use default, or unset DOCKER_HOST.")
            return self.build_space(None)
        status, text = run([path, "info", "--format", "{{json .SecurityOptions}}\t{{.DockerRootDir}}\t{{.ServerVersion}}"])
        fields = text.splitlines()[-1].split("\t") if text else []
        if status != 0 or len(fields) != 3 or not fields[2]:
            denied = "permission denied" in text.lower()
            self.add("docker", "Docker", "problem", "You may not use Docker." if denied else "Docker does not answer.",
                     goals, "Run sudo usermod -aG docker \"$USER\", then sign out and in again. Members of this group "
                     "have full control of the computer." if denied else "Run sudo systemctl enable --now docker.")
            return self.build_space(None)
        if "rootless" in fields[0]:
            self.add("docker", "Docker", "problem", "Docker runs without root rights.", goals,
                     "The build mounts file systems, so it needs the normal Docker service.")
        else:
            self.add("docker", "Docker", "ok", "version " + fields[2], goals)
        self.build_space(Path(fields[1]))

    def build_space(self, store):
        """The container works in Docker's own directory. The finished ISO goes to out/."""
        needs = {}
        for path, need in ((store or Path("/var/lib/docker"), BUILD_DISK), (self.root / "out", ISO_DISK)):
            try:
                needs.setdefault(os.stat(nearest(path)).st_dev, [path, 0])[1] += need
            except OSError:
                continue
        for path, need in needs.values():
            space = free(path)
            if space is None:
                continue
            good = space >= need * GIB
            self.add("build-disk", "Disk space for the build", "ok" if good else "problem",
                     "{} free for {}".format(size(space), tilde(path)), ("build",),
                     None if good else "A build needs about {} GiB there while it runs.".format(need))

    def mission(self):
        goals, python = ("mission",), self.root / "out/mission-venv/bin/python"
        chosen = python if self.source and os.access(python, os.X_OK) else Path(sys.executable)
        code = ("import yaml, PySide6, PySide6.QtWidgets, PySide6.QtNetwork\nprint('PySide6', PySide6.__version__)")
        status, text = run([str(chosen), "-c", code], cwd="/")
        last = text.splitlines()[-1] if text else ""
        found = version(last) if status == 0 else None
        if found and found >= PYSIDE:
            self.add("pyside", "Qt for Python", "ok", last, goals)
        elif status == 0 or "No module named" in last or not text:
            detail = last + " is too old." if found else "PySide6 or PyYAML is not installed for {}.".format(tilde(chosen))
            venv = importlib.util.find_spec("ensurepip") is not None
            self.add("pyside", "Qt for Python", "problem", detail, goals, "Run make mission-setup. It downloads PySide6 "
                     "into out/mission-venv." if self.source else "Install PySide6 6.8 or later.",
                     () if venv or not self.source else "venv")
        else:  # Qt is there, but a system library is not.
            self.add("pyside", "Qt for Python", "problem", "Qt does not start: " + last[-200:], goals,
                     "Install the system library that is named here.",
                     "gl" if re.search(r"lib(E?GL)\.so", last) else ())
        if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
            self.add("session", "Graphical session", "note", "There is none here.", goals,
                     "Start Mission Control from a desktop session on this computer. The commands work without one.")
        elif not os.environ.get("WAYLAND_DISPLAY"):
            from ctypes.util import find_library
            if not find_library("xcb-cursor"):
                self.add("xcb", "Qt on X11", "problem", "Qt needs the xcb-cursor library on X11.", goals,
                         "Install the package.", "xcb")

    def guest_image(self):
        if not self.modules or not (self.image and self.image.is_file()):
            return  # The summary says whether an image was built.
        try:
            image = self.modules["guest_image"].check(self.image)
        except (OSError, ValueError) as exc:
            self.add("guest-image", "Guest image", "problem", str(exc), ("agents", "ci"),
                     "Build an image with make iso." if self.source else
                     "Build an ISO on a computer that you trust, then run sudo kazeni-update guest-image ISO.")
            return
        self.add("guest-image", "Guest image", "ok", "Kazeni {version}, built {built}, guest protocol {protocol}".format(**image),
                 ("agents", "ci"))

    def windows(self):
        goals = ("windows",)
        if not shutil.which("qemu-img"):
            self.add("qemu-img", "qemu-img", "problem", "qemu-img is not installed.", goals, "Install the package.", "qemu-img")
        image, detail = None, "No Windows image is registered."
        if override := os.environ.get("KAZENI_WINDOWS_IMAGE"):
            image = Path(override).is_file()
            detail = "KAZENI_WINDOWS_IMAGE names {}.".format("an image" if image else "a missing file")
        elif self.yaml and self.modules:
            try:
                rows = importlib.import_module("kazeni.windows_images").listing(
                    Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kazeni")
            except FileNotFoundError:
                rows = []  # Kazeni has not run here yet.
            except (OSError, ValueError) as exc:
                rows, detail = [], "{}.".format(exc)
            if row := next((row for row in rows if row["active"]), None):
                image = row["state"] not in ("missing", "changed", "expired")
                detail = "{} is {}.".format(row["name"], row["state"])
        if image:
            self.add("windows-image", "Windows image", "ok", detail, goals)
        else:
            command = "python3 -m kazeni ci images setup" if self.source else "kazeni ci images setup"
            self.add("windows-image", "Windows image", "problem", detail, goals,
                     "Kazeni does not include Windows. With your own Windows Server and virtio-win ISO files, run {}. "
                     "See docs/windows.md.".format(command))
            if not shutil.which("xorriso"):
                self.add("xorriso", "xorriso", "problem", "xorriso is not installed. Building an image needs it.", goals,
                         "Install the package.", "xorriso")
        if not self.modules:
            return
        needed = self.modules["host_pressure"].WINDOWS_FLOOR_MIB // 1024
        home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        use = "A Windows job needs {} GiB free.".format(needed)
        if not image:
            needed, home = WINDOWS_DISK, Path.home()
            use = "Building an image needs {} GiB of free disk space and {} GiB of free memory.".format(
                WINDOWS_DISK, WINDOWS_MEMORY)
        space = free(home)
        now = self.modules["scheduler"].available_mib() / 1024
        if space is not None and space < needed * GIB:
            self.add("windows-disk", "Disk space for Windows", "problem", size(space) + " free", goals, use)
        if now < WINDOWS_MEMORY:
            self.add("windows-memory", "Memory for Windows", "note", "{:.1f} GiB free now".format(now), goals,
                     use if not image else "A Windows guest needs 4 GiB, and some must stay free beside it.")


def tilde(path):
    """Shorten the home directory. A report that is shared then does not show the account name."""
    home = Path.home()
    for text, start in ((str(path), str(home)), (os.path.realpath(path), os.path.realpath(home))):
        if start != "/" and (text + "/").startswith(start + "/"):
            return "~" + text[len(start):]
    return str(path)


def install(names, system):
    """The command that installs missing packages here, or None."""
    if not names or system is None:
        return None
    column = FAMILIES.index(system)
    wanted = dict.fromkeys(word for name in names for word in PACKAGES[name][column].split())
    return "{} {}".format(INSTALL[system], " ".join(wanted))


def examine(root=ROOT):
    """Run every check and return the whole report as plain data."""
    system, title = family()
    doctor = Doctor(root).everything()
    goals = []
    for name, label in GOALS:
        if name == "build" and not doctor.source:
            continue
        own = [check for check in doctor.checks if name in check["goals"]]
        blocked = [check["id"] for check in own if check["state"] == "problem"]
        notes = [check["id"] for check in own if check["state"] == "note"]
        goals.append(dict(id=name, title=label, ready=not blocked, problems=blocked, notes=notes))
    able = {goal["id"]: goal["ready"] for goal in goals}
    built = bool(doctor.image and doctor.image.is_file())
    # The main path is an image, the live desktop and then a first agent or Linux CI run.
    ready = able["boot"] and able["agents"] and able["ci"] and (built or able.get("build", False))
    for check in doctor.checks:
        check["packages"] = {family: " ".join(PACKAGES[name][index] for name in check["packages"])
                             for index, family in enumerate(FAMILIES)} if check["packages"] else None
    names = [name for name in PACKAGES for check in doctor.checks if check["state"] != "ok" and check["packages"]
             and PACKAGES[name][0] in check["packages"]["arch"].split()]
    return dict(version=1, ready=ready, system=title, family=system, image=built, goals=goals, checks=doctor.checks,
                install=install(names, system))


def show(report):
    lines = ["Kazeni OS host check · {}".format(report["system"]), ""]
    for goal in report["goals"]:
        answer = "no" if not goal["ready"] else "yes, with notes" if goal["notes"] else "yes"
        lines.append("  {:<44}{}".format(goal["title"], answer))
    lines += ["", "Checks"]
    marks = {"ok": "ok", "note": "note", "problem": "PROBLEM"}
    titles = {goal["id"]: goal["title"] for goal in report["goals"]}

    def wrapped(text):
        return textwrap.wrap(text, 96, initial_indent=" " * 11, subsequent_indent=" " * 11,
                             break_long_words=False, break_on_hyphens=False)

    for check in sorted(report["checks"], key=lambda item: ("problem", "note", "ok").index(item["state"])):
        lines.append("  {:<9}{}: {}".format(marks[check["state"]], check["title"], check["detail"]))
        if check["state"] == "ok":
            continue
        if check["fix"]:
            lines += wrapped(check["fix"])
        if check["packages"]:
            own = check["packages"].get(report["family"])
            lines += wrapped("Package: " + own if own else "Package: " + ", ".join(
                "{} ({})".format(check["packages"][name], label)
                for name, label in zip(FAMILIES, ("Arch", "Debian and Ubuntu", "Fedora"))))
        if check["state"] == "problem" and set(check["goals"]) < set(titles):
            lines += wrapped("Needed for: " + ", ".join(titles[goal] for goal in check["goals"] if goal in titles))
    if report["install"]:
        lines += ["", "Install everything that is missing here:", "  " + report["install"]]
    lines.append("")
    if report["ready"]:
        lines.append("This computer can run the main path: an image, the live desktop, agents and Linux CI.")
        lines.append("Next: make boot-test" if report["image"] else "Next: make iso")
    else:
        lines.append("This computer cannot run the main path yet. Fix the problems above and run the check again.")
    return "\n".join(lines)


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="kazeni doctor", description=__doc__.splitlines()[0],
                                     epilog="Exit status: 0 if the ISO, the live desktop, agents and Linux CI can work here, "
                                     "1 if not. Mission Control and Windows CI do not change it.")
    parser.add_argument("--json", action="store_true", help="print the whole report as JSON")
    args = parser.parse_args(arguments)
    try:
        Path.home()
    except RuntimeError:
        print("This account has no home directory. Set HOME to a directory of your own, then run the check again.",
              file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    report = examine()
    print(json.dumps(report, indent=1) if args.json else show(report))
    return 0 if report["ready"] else 1
