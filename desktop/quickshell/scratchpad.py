"""Private, atomic storage for the desktop scratchpad."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


def note_directory():
    state = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state.is_absolute():
        state = Path.home() / ".local/state"
    return state / "kazeni/scratchpad"


def check_private(info, kind):
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError


def read_note(folder):
    try:
        # Never follow links or block on a FIFO where the note should be.
        fd = os.open("note.txt", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, "rb") as note:
        check_private(os.fstat(note.fileno()), stat.S_ISREG)
        return note.read().decode("utf-8")


def write_note(path, folder, data):
    try:
        existing = os.stat("note.txt", dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        check_private(existing, stat.S_ISREG)
    fd, temporary = tempfile.mkstemp(prefix=".note-", dir=path)
    name = Path(temporary).name
    try:
        with os.fdopen(fd, "wb") as note:
            note.write(data)
            note.flush()
            os.fsync(note.fileno())
        os.replace(name, "note.txt", src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        try:
            os.unlink(name, dir_fd=folder)
        except FileNotFoundError:
            pass


def main():
    if any(Path(marker).exists() for marker in ("/dev/kazeni-task", "/dev/virtio-ports/org.kazeni.agent")):
        return 1
    try:
        path = note_directory()
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            check_private(os.fstat(folder), stat.S_ISDIR)
            if sys.argv[1:] == ["read"]:
                # The only recipient is the shell's stdout collector. Encode newlines and NULs.
                sys.stdout.write(json.dumps(read_note(folder)))
            elif sys.argv[1:] == ["write"]:
                data = sys.stdin.buffer.read()
                data.decode("utf-8")
                write_note(path, folder, data)
            else:
                return 1
        finally:
            os.close(folder)
    except (OSError, UnicodeError):
        # The shell shows a fixed error message. Never include the note in diagnostics.
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
