"""Guided setup of a Windows runner image from media that the user downloaded.

Kazeni neither includes nor downloads Windows. This checks the user's files, asks for explicit
acceptance of Microsoft's terms, runs scripts/windows-image.py and registers the finished image.
"""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

from . import vm, windows_images

BUILDER = Path(__file__).resolve().parents[1] / "scripts/windows-image.py"
WINDOWS_PAGE = "https://www.microsoft.com/en-us/evalcenter/download-windows-server-2022"
TERMS_PAGE = "https://aka.ms/useterms"
VIRTIO_PAGE = "https://github.com/virtio-win/virtio-win-pkg-scripts"
STUDIO_PAGE = "https://visualstudio.microsoft.com/license-terms/"
GIB = 1 << 30
SECTOR = 2048
# The virtio-win files that the builder installs in Windows Server 2022.
NEEDED = ("/guest-agent/qemu-ga-x86_64.msi", "/vioserial/2k22/amd64/vioser.inf")
MEMORY, DISK, TOOLS_DISK = 5, 20, 25
SOCKET = len("/.windows-image-12345678/monitor")
ACCEPT = "I accept"

INTRODUCTION = f"""This builds a Windows Server image for Kazeni's Windows CI jobs, from files that you download.

Kazeni does not include Windows, does not download it and does not give you a licence for it.
 - You get Windows from Microsoft and accept Microsoft's terms yourself.
 - The Windows Server 2022 evaluation stops after 180 days and is meant for evaluation.
 - Any other use needs a Windows licence of your own. Kazeni cannot tell which licence you need.
 - The finished image contains Windows. Keep it on your own computers and do not share it.

Download these two files with your browser:
 1. Windows Server 2022, 64-bit ISO, English
    {WINDOWS_PAGE}
 2. The virtio-win driver ISO, from the link to the stable ISO
    {VIRTIO_PAGE}
"""


def _volume(path):
    """Return (size, label, has UDF) of a disc image, or refuse a file that is not a complete one."""
    path = Path(path)
    try:
        if not path.is_file():
            raise ValueError(f"{path} is not a file")
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            stream.seek(16 * SECTOR)
            sectors = stream.read(16 * SECTOR)
    except OSError as exc:
        raise ValueError(f"Could not read {path}: {exc.strerror or exc}") from exc
    if sectors[:6] != b"\x01CD001" or len(sectors) < SECTOR:
        raise ValueError(f"{path} is not an ISO disc image")
    if struct.unpack_from("<I", sectors, 80)[0] * SECTOR > size:
        raise ValueError(f"{path} is incomplete. Download it again")
    udf = any(sectors[start + 1:start + 5] == b"NSR0" for start in range(0, len(sectors), SECTOR))
    label = sectors[40:72].decode("ascii", "replace").strip()
    return size, "".join(char if char.isprintable() else "?" for char in label), udf


def check_windows(path):
    """Check the format and size of Windows installation media and return its label."""
    size, label, udf = _volume(path)
    if label.lower().startswith("virtio-win"):
        raise ValueError(f"{path} is the virtio-win ISO, not Windows")
    if not udf or not 3 * GIB <= size <= 12 * GIB:
        raise ValueError(f"{path} does not look like Windows Server media. Those are UDF images of 3 to 12 GiB, "
                         f"and this one has {size / GIB:.1f} GiB" + ("" if udf else " and no UDF file system"))
    return label


def check_virtio(path):
    """Check that a virtio-win ISO contains the driver and guest agent that the builder installs."""
    size, label, _udf = _volume(path)
    if not 100 << 20 <= size <= 3 * GIB:
        raise ValueError(f"{path} does not look like the virtio-win ISO, which has 100 MiB to 3 GiB")
    # Rock Ridge names. xorriso reads the image and changes nothing.
    command = ["xorriso", "-no_rc", "-abort_on", "FATAL", "-indev", f"stdio:{Path(path).absolute()}"]
    for name in NEEDED:
        command += ["-find", name, "-exec", "echo", "--"]
    listed = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120).stdout
    found = {line.strip().strip("'") for line in listed.splitlines()}
    if missing := [name for name in NEEDED if name not in found]:
        raise ValueError(f"{path} is not a usable virtio-win ISO. It has no " + " and no ".join(missing))
    return label


def problems(directory, tools):
    """Say what this computer lacks for a build. Checks everything, so one run shows it all."""
    found = []
    if not BUILDER.is_file():
        found.append(f"The image builder {BUILDER} is missing.")
    for name in ("qemu-system-x86_64", "qemu-img", "xorriso"):
        if not shutil.which(name):
            found.append(f"{name} is not installed." + (" Arch has it in the libisoburn package." if name == "xorriso" else ""))
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        found.append("/dev/kvm is not available to you. Turn on virtualization in the firmware settings.")
    try:
        vm.find_firmware()
    except ValueError as exc:
        found.append(str(exc))
    available = next((int(line.split()[1]) / (1 << 20) for line in Path("/proc/meminfo").read_text().splitlines()
                      if line.startswith("MemAvailable:")), 0)
    if available < MEMORY:
        found.append(f"The build needs {MEMORY} GiB of free memory, and {available:.1f} GiB is free.")
    place = next(path for path in (directory, *directory.parents) if path.exists())
    needed, free = TOOLS_DISK if tools else DISK, shutil.disk_usage(place).free / GIB
    if free < needed:
        found.append(f"The build needs {needed} GiB of free disk space in {directory}, and {free:.1f} GiB is free.")
    if not os.access(place, os.W_OK | os.X_OK):
        found.append(f"You cannot write to {place}.")
    if len(os.fsencode(directory)) + SOCKET > 107:
        found.append(f"The path {directory} is too long for QEMU's sockets. Choose a shorter one.")
    return found


def _tools(text):
    known = json.loads(BUILDER.with_name("windows-tools.json").read_text())
    names = [] if text.strip().lower() in {"", "none"} else [name.strip() for name in text.split(",")]
    names = list(known) if names == ["all"] else list(dict.fromkeys(names))
    if unknown := [name for name in names if name not in known]:
        raise ValueError(f"Unknown tools: {', '.join(unknown)}. Choose none, all or some of: {', '.join(known)}")
    return names


def _ask(question, check, default=None):
    """Ask until the answer passes its check. End of input stops the setup."""
    while True:
        try:
            answer = input(f"{question}{f' [{default}]' if default is not None else ''}: ").strip()
        except EOFError:
            raise ValueError("Setup stopped. Nothing was built.") from None
        # Files dropped on a terminal are often quoted.
        if len(answer) > 1 and answer[0] == answer[-1] and answer[0] in "'\"":
            answer = answer[1:-1]
        try:
            return check(answer or default or "")
        except ValueError as exc:
            print(exc, flush=True)


def _file(check):
    def checked(answer):
        if not answer:
            raise ValueError("Enter the path of the file.")
        path = Path(answer).expanduser().absolute()
        print(f"Found {check(path) or 'a disc without a label'} in {path}", flush=True)
        return path
    return checked


def _accept(accepted, option, text, terminal):
    """Get explicit consent. Only the exact words at a terminal or the option count."""
    print("\n" + text, flush=True)
    if accepted:
        print(f"You accepted these terms with {option}.", flush=True)
        return
    if not terminal:
        raise ValueError(f"Nothing was built. Read the terms, then add {option} to accept them without a terminal.")
    try:
        answer = input(f'Type "{ACCEPT}" to accept these terms, or anything else to stop: ')
    except EOFError:
        answer = ""
    if answer.strip().lower() != ACCEPT.lower():
        raise ValueError("You did not accept the terms. Nothing was built.")


def _name(base, name, output):
    """Refuse a name that cannot be registered now, not after a long build."""
    windows_images._name(name)
    if name == windows_images.VARIABLE:
        raise ValueError(f"{name} is reserved for the environment variable")
    rows = [row for row in windows_images.listing(base) if row["source"] == "registry"]
    if any(row["name"] == name and row["path"] != str(output) for row in rows):
        raise ValueError(f"{name} is already registered. Choose another name with --name.")
    if len(rows) >= windows_images.MAX_IMAGES:
        raise ValueError(f"At most {windows_images.MAX_IMAGES} Windows images can be registered")


def setup(base, *, name="windows-server-2022", windows_iso=None, virtio_iso=None, output=None, tools=None,
          accept_microsoft=False, accept_studio=False):
    """Guide a user from downloaded media to a registered image. Returns the registered row."""
    terminal = sys.stdin is not None and sys.stdin.isatty()
    print(INTRODUCTION, flush=True)
    if output is None:
        data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        output = data / "kazeni/windows" / (name + ".qcow2")
    output = Path(output).expanduser().absolute()
    output = output.parent.resolve() / output.name
    _name(base, name, output)
    if output.exists():
        raise ValueError(f"{output} already exists. Register it with kazeni ci images add, or choose another --output.")
    if tools is not None and BUILDER.is_file():
        tools = _tools(tools)
    if found := problems(output.parent, tools):
        raise ValueError("This computer cannot build the image yet:\n - " + "\n - ".join(found))
    if not terminal and None in (windows_iso, virtio_iso):
        raise ValueError("Without a terminal, give both files with --windows-iso and --virtio-iso.")
    windows_iso = (_file(check_windows)(str(windows_iso)) if windows_iso else
                   _ask("Path of the Windows Server ISO", _file(check_windows)))
    virtio_iso = (_file(check_virtio)(str(virtio_iso)) if virtio_iso else
                  _ask("Path of the virtio-win ISO", _file(check_virtio)))
    if tools is None and terminal:
        print("\nJobs have no network, so build tools must be in the image. You can also add them later.\n"
              "cpp is Visual Studio Build Tools, which has its own licence terms.", flush=True)
        tools = _ask("Tools to add: none, all, or a list such as git,node,python", _tools, "none")
        if found := problems(output.parent, tools):
            raise ValueError("This computer cannot build the image yet:\n - " + "\n - ".join(found))
    tools = tools or []
    _accept(accept_microsoft, "--accept-microsoft-terms",
            "The build accepts Microsoft's licence terms for Windows Server for you, during its unattended setup.\n"
            "This setup does not show them. The licence notice in Windows refers to the full terms on this page:\n"
            f"{TERMS_PAGE}\n"
            "Microsoft also shows the notice when you start the media yourself, for example in a virtual machine.\n"
            "Read the terms before you accept.", terminal)
    if "cpp" in tools:
        _accept(accept_studio, "--accept-visual-studio-terms",
                "Microsoft's terms for Visual Studio Build Tools require a Visual Studio licence for many uses.\n"
                f"Read them first: {STUDIO_PAGE}", terminal)
    command = [sys.executable, *(["-I"] if sys.flags.isolated else []), str(BUILDER), str(windows_iso), str(virtio_iso),
               str(output), "--accept-eula", "--registering"]
    if tools:
        command += ["--tools", ",".join(tools)]
    if "cpp" in tools:
        command.append("--accept-visual-studio-terms")
    print(f"\nBuilding {output}. This takes about ten minutes, or up to an hour with every tool.\n"
          "The build uses 4 GiB of memory and two processor cores. Press Ctrl+C to stop it.", flush=True)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    try:
        code = process.wait()
    except KeyboardInterrupt:
        # The builder got the same signal. It stops its virtual machine and removes its files.
        process.wait()
        raise ValueError("Setup stopped. No image was registered.") from None
    if code or not output.exists():
        raise ValueError(f"The build failed with status {code}. No image was registered.")
    row = windows_images.add(base, name, output)
    print(f"\nRegistered {name}. " + ("New Windows jobs use it." if row["active"] else
                                       f"Another image is still the default. To change that, run: "
                                       f"kazeni ci images default {name}"), flush=True)
    if row["message"]:
        print(row["message"], flush=True)
    return row
