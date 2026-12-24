"""Root-only guest channel. The host chooses one of two image-owned packages."""
import hashlib
import json
from pathlib import Path
import subprocess

CACHE = Path("/usr/local/share/kazeni/offline")


def install(name):
    if name not in ("tree", "ripgrep"):
        return False
    package = CACHE / (name + ".pkg.tar.zst")
    digest = (CACHE / (name + ".sha256")).read_text().strip()
    if hashlib.sha256(package.read_bytes()).hexdigest() != digest:
        return False
    result = subprocess.run(
        ["/usr/bin/pacman", "-U", "--noconfirm", "--needed", str(package)],
        stdin=subprocess.DEVNULL, timeout=30)
    return result.returncode == 0


if __name__ == "__main__":
    with open("/dev/virtio-ports/org.kazeni.packages", "r+b", buffering=0) as port:
        while line := port.readline(32):
            try:
                ok = install(line.decode("ascii").rstrip("\n"))
            except (OSError, UnicodeError, subprocess.TimeoutExpired):
                ok = False
            port.write((json.dumps({"ok": ok}) + "\n").encode())
