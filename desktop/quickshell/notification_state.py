"""Private persistent notification preferences and pending clock events."""
import json
import os
from pathlib import Path
import stat
import sys

# The installed shell runs this helper in isolated mode.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import scratchpad

MAX_BYTES = 256 * 1024


def main():
    if any(Path(marker).exists() for marker in ("/dev/kazeni-task", "/dev/virtio-ports/org.kazeni.agent")):
        return 1
    try:
        path = scratchpad.note_directory().with_name("notifications")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            scratchpad.check_private(os.fstat(folder), stat.S_ISDIR)
            if sys.argv[1:] == ["read"]:
                try:
                    fd = os.open("note.txt", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                except FileNotFoundError:
                    sys.stdout.write("{}")
                    return 0
                with os.fdopen(fd, "rb") as state:
                    scratchpad.check_private(os.fstat(state.fileno()), stat.S_ISREG)
                    data = state.read(MAX_BYTES + 1)
            elif sys.argv[1:] == ["write"]:
                data = sys.stdin.buffer.read(MAX_BYTES + 1)
            else:
                return 1
            if len(data) > MAX_BYTES or not isinstance(json.loads(data), dict):
                return 1
            if sys.argv[1] == "write":
                scratchpad.write_note(path, folder, data)
            else:
                sys.stdout.buffer.write(data)
        finally:
            os.close(folder)
    except (OSError, UnicodeError, ValueError):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
