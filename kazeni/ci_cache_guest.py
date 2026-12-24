"""Pack and unpack the caches of one Linux CI job. Runs only inside a guest, as the user of its steps.

The host uploads this file and calls it with one JSON file, so it uses only the standard library. An
archive is a tar stream, compressed with Zstandard where Python has it, on a raw disk. Its members
are named INDEX or INDEX/PATH, where INDEX is a position in the job's list of paths.
"""
import errno
import hashlib
import io
import json
import os
import shutil
import stat
import sys
import tarfile

try:
    from compression import zstd
except ImportError:  # Python before 3.14
    zstd = None

MAGIC = b"\x28\xb5\x2f\xfd"
STAGE = ".kazeni-cache-"


class Refused(Exception):
    """An expected reason, worded for the owner."""


class Reader(io.RawIOBase):
    """Read and hash one archive on a disk."""

    def __init__(self, fd, offset, size):
        self.fd, self.position, self.end, self.digest = fd, offset, offset + size, hashlib.sha256()

    def readable(self):
        return True

    def readinto(self, buffer):
        chunk = os.pread(self.fd, min(len(buffer), self.end - self.position), self.position)
        self.position += len(chunk)
        self.digest.update(chunk)
        buffer[:len(chunk)] = chunk
        return len(chunk)


class Writer(io.RawIOBase):
    """Write and hash one archive on a disk, up to a limit."""

    def __init__(self, fd, offset, limit):
        self.fd, self.offset, self.limit, self.size, self.digest = fd, offset, limit, 0, hashlib.sha256()

    def writable(self):
        return True

    def write(self, data):
        with memoryview(data).cast("B") as view:
            if self.size + len(view) > self.limit:
                raise Refused(f"The new entry is larger than {self.limit // 1024 ** 2} MiB")
            position = 0
            while position < len(view):
                position += os.pwrite(self.fd, view[position:], self.offset + self.size + position)
            self.digest.update(view)
            self.size += len(view)
            return len(view)


def locate(path, home=""):
    """Return the absolute target of a cache path. Paths in the checkout never pass through a link.

    Home directories belong to the image and may themselves be links to another disk. The ``home`` of
    a job's container is different: its steps must not reach the guest's own files through a link.
    """
    current, parts = os.getcwd(), path.split("/")
    if path.startswith("~/"):
        if not home:
            return os.path.realpath(os.path.join(os.path.expanduser("~"), path[2:]))
        current, parts = os.path.join(os.path.expanduser("~"), home), parts[1:]
    for part in parts:
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise Refused(f"The path {path} follows a link")
    return current


def folder(path):
    return os.path.isdir(path) and not os.path.islink(path)


# Restore ------------------------------------------------------------------

def unpack(archive, stages):
    """Extract into empty private directories. Links come last, so no file is written through one."""
    folders, links, files = [], [], 0
    for member in archive:
        index, *parts = member.name.split("/")
        if not index.isdecimal() or int(index) >= len(stages) or any(part in ("", ".", "..") for part in parts):
            raise ValueError("Invalid member name")
        target = os.path.join(stages[int(index)], "content", *parts)
        if member.isdir():
            os.mkdir(target, 0o700)
            folders.append((int(index), parts, member.mode & 0o777, member.mtime))
        elif member.issym():
            links.append((target, member.linkname))
        elif member.islnk():
            index, *parts = member.linkname.split("/")
            if not index.isdecimal() or int(index) >= len(stages) or any(part in ("", ".", "..") for part in parts):
                raise ValueError("Invalid link name")
            os.link(os.path.join(stages[int(index)], "content", *parts), target, follow_symlinks=False)
        elif member.isreg():
            with open(target, "xb") as output:
                shutil.copyfileobj(archive.extractfile(member), output, 1024 ** 2)
                os.fchmod(output.fileno(), member.mode & 0o777)
            os.utime(target, ns=(int(member.mtime * 1e9),) * 2)
            files += 1
        else:
            raise ValueError("Unsupported member")
    for target, link in links:
        os.symlink(link, target)
    return folders, files + len(links)


def merge(source, target, existing):
    """Move a staged tree into place. A file that already exists always wins."""
    if not os.path.lexists(target):
        os.rename(source, target)
        return 0
    if not (folder(source) and folder(target)):
        return 1
    existing.add(target)
    return sum(merge(os.path.join(source, name), os.path.join(target, name), existing) for name in os.listdir(source))


def restore(spec):
    targets, stages = [locate(path, spec.get("home")) for path in spec["paths"]], []
    fd = os.open(spec["device"], os.O_RDONLY)
    try:
        for number, target in enumerate(targets):
            # Stage on the filesystem of the target, so that moving it into place needs no more space.
            base = target
            while not folder(base):
                base = os.path.dirname(base)
            stages.append(os.path.join(base, f"{STAGE}{spec['index']}-{number}"))
            os.mkdir(stages[-1], 0o700)
        source = Reader(fd, spec["offset"], spec["size"])
        stream = io.BufferedReader(source, 1024 ** 2)
        packed = stream.peek(4)[:4] == MAGIC
        if packed and zstd is None:
            raise Refused("This guest cannot read Zstandard archives")
        content = zstd.ZstdFile(stream) if packed else stream
        with tarfile.open(fileobj=content, mode="r|") as archive:
            folders, files = unpack(archive, stages)
        for rest in (content, stream):
            while rest.read(1024 ** 2):
                pass
        if source.digest.hexdigest() != spec["sha256"]:
            raise ValueError("The archive does not match its digest")
        kept, existing = 0, set()
        for stage, target in zip(stages, targets):
            if os.path.lexists(os.path.join(stage, "content")):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                kept += merge(os.path.join(stage, "content"), target, existing)
        for number, parts, mode, modified in reversed(folders):  # Read-only directories cannot be moved.
            path = os.path.join(targets[number], *parts)
            if path not in existing and folder(path):
                os.utime(path, ns=(int(modified * 1e9),) * 2)
                os.chmod(path, mode)
        return dict(files=files, kept=kept)
    finally:
        os.close(fd)
        for stage in stages:
            shutil.rmtree(stage, ignore_errors=True)


# Save ---------------------------------------------------------------------

def pack(archive, path, name):
    """Add one path without following links. Sockets, pipes and devices are left out."""
    info = archive.gettarinfo(path, name)
    if info is None or not (info.isreg() or info.isdir() or info.issym() or info.islnk()):
        return 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    if info.isreg():
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
            archive.addfile(info, source)
        return 1
    archive.addfile(info)
    if info.isdir():
        return sum(pack(archive, os.path.join(path, entry), f"{name}/{entry}") for entry in sorted(os.listdir(path))
                   if not entry.startswith(STAGE))
    return 1


def save(spec):
    targets = [locate(path, spec.get("home")) for path in spec["paths"]]
    found = [number for number, target in enumerate(targets) if folder(target) or os.path.isfile(target)
             and not os.path.islink(target)]
    if not found:
        raise Refused("None of the paths exist")
    fd = os.open(spec["device"], os.O_WRONLY)
    try:
        writer = Writer(fd, spec["offset"], spec["limit"])
        options = {zstd.CompressionParameter.compression_level: 3, zstd.CompressionParameter.nb_workers: 2} if zstd else {}
        stream = zstd.ZstdFile(writer, "w", options=options) if zstd else io.BufferedWriter(writer, 1024 ** 2)
        with stream, tarfile.open(fileobj=stream, mode="w|", format=tarfile.PAX_FORMAT, bufsize=1024 ** 2) as archive:
            files = sum(pack(archive, targets[number], str(number)) for number in found)
        os.fsync(fd)
        return dict(size=writer.size, sha256=writer.digest.hexdigest(), files=files)
    finally:
        os.close(fd)


def export(spec):
    """Copy one artifact to the disk. No part of its path may be a link."""
    directory, parts = os.open(".", os.O_RDONLY | os.O_DIRECTORY), spec["path"].split("/")
    for part in parts[:-1]:
        directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
    with open(os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise Refused("Not a regular file")
        fd = os.open(spec["device"], os.O_WRONLY)
        try:
            writer = Writer(fd, spec["offset"], spec["limit"])
            shutil.copyfileobj(source, writer, 1024 ** 2)
            os.fsync(fd)
            return dict(size=writer.size, sha256=writer.digest.hexdigest())
        finally:
            os.close(fd)


def main(path):
    with open(path, encoding="utf-8") as stream:
        spec = json.load(stream)
    try:
        result = {"restore": restore, "save": save, "export": export}[spec["action"]](spec)
    except Refused as exc:
        result = dict(error=str(exc))
    except OSError as exc:
        reasons = {errno.ENOSPC: "The guest ran out of disk space", errno.EACCES: "The guest may not read a file or disk"}
        result = dict(error=reasons.get(exc.errno, f"The guest reported {type(exc).__name__}: {exc.strerror}"))
    except Exception as exc:
        result = dict(error=f"The archive could not be processed ({type(exc).__name__})")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
