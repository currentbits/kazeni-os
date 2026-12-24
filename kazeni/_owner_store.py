"""Private JSON records in directory descriptors owned by the desktop user."""
import json
import os
import secrets
import stat

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def check_private(fd, kind, is_type):
    info = os.fstat(fd)
    if (not is_type(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or (kind == "file" and info.st_nlink != 1)):
        raise PermissionError(f"Kazeni state requires a private {kind} owned by this user")


def read_json(directory, name, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        check_private(fd, "file", stat.S_ISREG)
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Record exceeds the size limit")
    try:
        return json.loads(data.decode("utf-8"))
    except RecursionError as exc:
        raise ValueError("Record is nested too deeply") from exc


def write_json(directory, name, value, *, ensure_ascii=True):
    temporary = f".{secrets.token_hex(16)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    content = json.dumps(value, ensure_ascii=ensure_ascii).encode("utf-8")
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
