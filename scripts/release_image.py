"""Read the files of a Kazeni ISO without mounting, booting or running anything in it.

Covers exactly what archiso writes: an ISO 9660 file system with Rock Ridge names, the FAT image
that UEFI firmware starts, a squashfs 4.0 root and the initramfs. It needs only the standard library and libzstd.
Damaged input raises an exception, so a check that uses this module fails closed.
"""
import bz2
import ctypes
import ctypes.util
from functools import lru_cache
import io
import lzma
import os
import re
from pathlib import Path
import struct
import tarfile
import zipfile
import zlib

HEAD = 64 * 1024
PADDING = re.compile(rb"\0*")
MAX_NESTED = 512 * 1024 * 1024  # An archive in the image that is larger than this stops the check.


class _Buffer(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("size", ctypes.c_size_t), ("position", ctypes.c_size_t)]


@lru_cache(1)
def _zstd():
    library = ctypes.CDLL(ctypes.util.find_library("zstd") or "libzstd.so.1")
    for name, result, arguments in (
            ("ZSTD_decompress", ctypes.c_size_t, [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]),
            ("ZSTD_isError", ctypes.c_uint, [ctypes.c_size_t]), ("ZSTD_createDStream", ctypes.c_void_p, []),
            ("ZSTD_freeDStream", ctypes.c_size_t, [ctypes.c_void_p]),
            ("ZSTD_decompressStream", ctypes.c_size_t,
             [ctypes.c_void_p, ctypes.POINTER(_Buffer), ctypes.POINTER(_Buffer)])):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


def _zstd_block(data, limit):
    library, target = _zstd(), ctypes.create_string_buffer(limit)
    size = library.ZSTD_decompress(target, limit, data, len(data))
    if library.ZSTD_isError(size):
        raise ValueError("Damaged zstd block")
    return target.raw[:size]


def _zstd_stream(data, limit):
    """Decompress concatenated frames, up to ``limit`` bytes. A shorter result means the input ended."""
    library = _zstd()
    stream = library.ZSTD_createDStream()
    source = ctypes.create_string_buffer(data, len(data))
    target = ctypes.create_string_buffer(min(limit, 1 << 20))
    given = _Buffer(ctypes.cast(source, ctypes.c_void_p), len(data), 0)
    parts, total = [], 0
    try:
        while total < limit:
            made = _Buffer(ctypes.cast(target, ctypes.c_void_p), len(target), 0)
            before = given.position
            if library.ZSTD_isError(library.ZSTD_decompressStream(stream, ctypes.byref(made), ctypes.byref(given))):
                raise ValueError("Damaged zstd data")
            parts.append(ctypes.string_at(target, made.position))
            total += made.position
            if not made.position and given.position == before:
                break
    finally:
        library.ZSTD_freeDStream(stream)
    return b"".join(parts)[:limit]


def _streams(make, data, limit):
    """Decompress consecutive streams, which the usual tools read as one file."""
    parts, total, place = [], 0, 0
    while total < limit:
        stream = make()
        while not stream.eof and place < len(data) and total < limit:
            piece = data[place:place + 16 * 1024]  # A small piece keeps the cost of many short streams linear.
            parts.append(stream.decompress(piece, limit - total))
            total += len(parts[-1])
            place += len(piece)
        if not stream.eof:
            break
        place = PADDING.match(data, place - len(stream.unused_data)).end()
        if data[place:place + 2] not in (b"\x1f\x8b", b"\xfd7", b"BZ"):  # Such as a signature after the archive.
            break
    return b"".join(parts)


def unpack(data, limit):
    """Decompress data by its signature, or return None if it is not compressed. ``data`` may be only a beginning."""
    if data[:4] == b"\x28\xb5\x2f\xfd":
        return _zstd_stream(data, limit)
    if data[:2] == b"\x1f\x8b":
        return _streams(lambda: zlib.decompressobj(31), data, limit)
    if data[:6] == b"\xfd7zXZ\0":
        return _streams(lzma.LZMADecompressor, data, limit)
    if data[:3] == b"BZh":
        return _streams(bz2.BZ2Decompressor, data, limit)
    return None


class Window:
    """A byte range of an open file."""

    def __init__(self, fd, start, size):
        self.fd, self.start, self.size = fd, start, size

    def read(self, offset, size):
        data = os.pread(self.fd, size, self.start + offset)
        if len(data) != size:
            raise ValueError("The image ends too early")
        return data


class File:
    """One regular file. ``read(limit)`` returns its beginning, or everything without a limit."""

    def __init__(self, path, size, reader, order=0):
        self.path, self.size, self._reader, self.order = path, size, reader, order

    def read(self, limit=None):
        limit = self.size if limit is None else min(limit, self.size)
        data = self._reader(limit)
        if len(data) < limit:
            raise ValueError(f"{self.path} is incomplete")
        return data[:limit]


def iso_files(window):
    """Yield the files of an ISO 9660 file system by their Rock Ridge names."""
    volume = window.read(16 * 2048, 2048)
    if volume[:6] != b"\x01CD001":
        raise ValueError("This is not an ISO 9660 image")

    def walk(extent, size, prefix, depth):
        if depth > 16:
            raise ValueError("The ISO directories are nested too deeply")
        data = window.read(extent * 2048, size)
        place, position = 0, 0
        while place < size:
            length = data[place]
            if not length:
                place = (place // 2048 + 1) * 2048
                continue
            record = data[place:place + length]
            place += length
            position += 1
            child, count, flags, name_size = (*struct.unpack_from("<I4xI", record, 2), record[25], record[32])
            if position <= 2:
                continue  # The directory itself and its parent.
            name = record[33:33 + name_size].split(b";")[0]
            field, long = 33 + name_size + (name_size + 1) % 2, b""
            while field + 4 <= length and record[field + 2]:
                if record[field:field + 2] == b"NM":
                    long += record[field + 5:field + record[field + 2]]
                field += record[field + 2]
            path = f"{prefix}/{(long or name).decode('utf-8', 'surrogateescape')}"
            if flags & 0x80:
                raise ValueError(f"{path} has several extents, which this reader does not support")
            if flags & 2:
                yield from walk(child, count, path, depth + 1)
            else:
                yield File(path, count, lambda limit, start=child * 2048: window.read(start, limit)), child * 2048

    yield from walk(*struct.unpack_from("<I4xI", volume, 156 + 2), "", 0)


def boot_images(window):
    """Yield the byte ranges of the EFI images in the El Torito catalogue."""
    record = window.read(17 * 2048, 2048)
    if record[:30] != b"\0CD001\x01EL TORITO SPECIFICATION":
        return
    catalogue = window.read(struct.unpack_from("<I", record, 71)[0] * 2048, 2048)
    platform = catalogue[1]
    for place in range(32, 2048, 32):
        entry = catalogue[place:place + 32]
        if entry[0] in {0x90, 0x91}:
            platform = entry[1]
        elif entry[0] == 0x88 and platform == 0xEF:
            sectors, start = struct.unpack_from("<HI", entry, 6)
            offset = start * 2048
            boot = window.read(offset, 512)
            total = struct.unpack_from("<H", boot, 19)[0] or struct.unpack_from("<I", boot, 32)[0]
            yield Window(window.fd, window.start + offset, max(sectors * 512, total * struct.unpack_from("<H", boot, 11)[0]))
        elif entry[0] not in {0, 0x88}:
            raise ValueError("Unknown entry in the boot catalogue")


def fat_files(window):
    """Yield the files of a FAT file system."""
    boot = window.read(0, 512)
    sector, cluster_sectors, reserved, tables, entries = struct.unpack_from("<HBHBH", boot, 11)
    if boot[510:] != b"\x55\xaa" or sector not in {512, 1024, 2048, 4096} or not cluster_sectors or not tables:
        raise ValueError("The EFI boot image is not a FAT file system")
    total = struct.unpack_from("<H", boot, 19)[0] or struct.unpack_from("<I", boot, 32)[0]
    table_size = struct.unpack_from("<H", boot, 22)[0] or struct.unpack_from("<I", boot, 36)[0]
    root = (reserved + tables * table_size) * sector
    data = root + (entries * 32 + sector - 1) // sector * sector
    size = cluster_sectors * sector
    clusters = (total * sector - data) // size
    bits = 12 if clusters < 4085 else 16 if clusters < 65525 else 32
    table = window.read(reserved * sector, table_size * sector)

    def chain(cluster, limit=None):
        found = bytearray()
        seen = 0
        while 2 <= cluster < clusters + 2 and (limit is None or len(found) < limit):
            seen += 1
            if seen > clusters:
                raise ValueError("The FAT contains a loop")
            found += window.read(data + (cluster - 2) * size, size)
            if bits == 12:
                cluster = struct.unpack_from("<H", table, cluster * 3 // 2)[0] >> (4 if cluster % 2 else 0) & 0xFFF
            else:
                cluster = struct.unpack_from("<H" if bits == 16 else "<I", table, cluster * bits // 8)[0] & 0x0FFFFFFF
        return bytes(found)

    def walk(content, prefix, depth):
        if depth > 16:
            raise ValueError("The FAT directories are nested too deeply")
        long = {}
        for place in range(0, len(content), 32):
            entry = content[place:place + 32]
            if entry[0] == 0:
                break
            if entry[0] == 0xE5:
                long = {}
            elif entry[11] == 0x0F:
                long[entry[0] & 0x1F] = entry[1:11] + entry[14:26] + entry[28:32]
            else:
                name = b"".join(part for _, part in sorted(long.items())).decode("utf-16-le", "replace").split("\0")[0]
                stem, suffix = entry[:8].decode("cp437").rstrip(), entry[8:11].decode("cp437").rstrip()
                name = name or stem + (f".{suffix}" if suffix else "")
                long = {}
                high, low, length = *struct.unpack_from("<H4xH", entry, 20), struct.unpack_from("<I", entry, 28)[0]
                if name in {".", ".."} or entry[11] & 8:
                    continue
                cluster = low | (high << 16 if bits == 32 else 0)
                if entry[11] & 0x10:
                    yield from walk(chain(cluster), f"{prefix}/{name}", depth + 1)
                else:
                    yield File(f"{prefix}/{name}", length, lambda limit, start=cluster: chain(start, limit))

    yield from walk(chain(struct.unpack_from("<I", boot, 44)[0]) if bits == 32 else window.read(root, entries * 32), "", 0)


class Squashfs:
    """A squashfs 4.0 file system. ``files`` holds regular files by path and ``links`` the symbolic links."""

    def __init__(self, window):
        self.window = window
        (magic, inodes, _, self.block, fragments, compression, _, _, _, major, minor, root, _, _, _, self.inodes,
         self.directories, self.fragments, _) = struct.unpack("<5I6H8Q", window.read(0, 96))
        if magic != 0x73717368 or (major, minor) != (4, 0) or compression not in {1, 4, 6} or self.block > 1 << 20:
            raise ValueError("This is not a supported squashfs 4.0 file system")
        self.compression = compression
        self.fragment_count = fragments
        self.metadata = lru_cache(20000)(self._metadata)
        self.fragment = lru_cache(16)(self._fragment)
        self.files, self.links, self.others = {}, {}, []
        self.seen = 0
        self._walk(root, "", 0)
        if self.seen > inodes * 4:
            raise ValueError("The squashfs directories contain a loop")

    def _expand(self, data, limit):
        if self.compression == 6:
            return _zstd_block(data, limit)
        return zlib.decompress(data) if self.compression == 1 else lzma.decompress(data)

    def _metadata(self, position):
        header, = struct.unpack("<H", self.window.read(position, 2))
        size = header & 0x7FFF
        data = self.window.read(position + 2, size)
        return data if header & 0x8000 else self._expand(data, 8192), position + 2 + size

    def _stream(self, position, offset, size):
        parts = []
        while size > 0:
            data, position = self.metadata(position)
            part = data[offset:offset + size]
            if not part and offset >= len(data) and not data:
                raise ValueError("Damaged squashfs metadata")
            parts.append(part)
            size -= len(part)
            offset = max(0, offset - len(data))
        return b"".join(parts)

    def _inode(self, reference):
        position, offset = self.inodes + (reference >> 16), reference & 0xFFFF
        kind = struct.unpack("<H", self._stream(position, offset, 2))[0]
        body = lambda size: self._stream(position, offset, 16 + size)[16:]  # noqa: E731
        if kind == 1:
            block, _, size, start, _ = struct.unpack("<IIHHI", body(16))
            return "directory", block, start, size
        if kind == 8:
            _, size, block, _, _, start, _ = struct.unpack("<IIIIHHI", body(24))
            return "directory", block, start, size
        if kind in {2, 9}:
            if kind == 2:
                start, fragment, inner, size = struct.unpack("<IIII", body(16))
                fixed = 16
            else:
                start, size, _, _, fragment, inner, _ = struct.unpack("<QQQIIII", body(40))
                fixed = 40
            blocks = size // self.block if fragment != 0xFFFFFFFF else -(-size // self.block)
            sizes = struct.unpack(f"<{blocks}I", body(fixed + blocks * 4)[fixed:])
            return "file", start, sizes, fragment, inner, size
        if kind in {3, 10}:
            size = struct.unpack("<II", body(8))[1]
            return "link", body(8 + size)[8:].decode("utf-8", "surrogateescape")
        return "other",

    def _walk(self, reference, prefix, depth):
        if depth > 64:
            raise ValueError("The squashfs directories are nested too deeply")
        _, block, start, size = self._inode(reference)
        data, place = self._stream(self.directories + block, start, size - 3), 0
        while place < len(data):
            count, base, _ = struct.unpack_from("<III", data, place)
            place += 12
            for _ in range(count + 1):
                offset, _, kind, length = struct.unpack_from("<HhHH", data, place)
                path = f"{prefix}/{data[place + 8:place + 9 + length].decode('utf-8', 'surrogateescape')}"
                place += 9 + length
                self.seen += 1
                child = base << 16 | offset
                if kind == 1:
                    self._walk(child, path, depth + 1)
                    continue
                found = self._inode(child)
                if found[0] == "file":
                    self.files[path] = File(path, found[5], lambda limit, node=found: self._read(node, limit),
                                            (found[3], found[1]))
                elif found[0] == "link":
                    self.links[path] = found[1]
                else:
                    self.others.append(path)

    def _data(self, position, size, limit):
        data = self.window.read(position, size & 0xFFFFFF)
        return data if size & 1 << 24 else self._expand(data, limit)

    def _fragment(self, number):
        if number >= self.fragment_count:
            raise ValueError("Damaged squashfs fragment table")
        table, = struct.unpack("<Q", self.window.read(self.fragments + number // 512 * 8, 8))
        start, size = struct.unpack("<QI4x", self._stream(table, number % 512 * 16, 16))
        return self._data(start, size, self.block)

    def _read(self, node, limit):
        _, position, sizes, fragment, inner, size = node
        parts, total = [], 0
        for number, stored in enumerate(sizes):
            if total >= limit:
                break
            wanted = min(self.block, size - number * self.block)
            parts.append(self._data(position, stored, self.block) if stored else bytes(wanted))
            total += wanted
            position += stored & 0xFFFFFF
        if total < limit and fragment != 0xFFFFFFFF:
            parts.append(self.fragment(fragment)[inner:inner + size - len(sizes) * self.block])
        return b"".join(parts)


def cpio_files(data):
    """Yield (path, contents) for an initramfs, which is a series of cpio archives. The last may be compressed."""
    place = 0
    while place < len(data):
        if not data[place]:
            place += 1
        elif data[place:place + 6] in {b"070701", b"070702"}:
            fields = [int(data[place + 6 + 8 * number:place + 14 + 8 * number], 16) for number in range(13)]
            size, name_size = fields[6], fields[11]
            name = data[place + 110:place + 109 + name_size].decode("utf-8", "surrogateescape")
            start = place + (110 + name_size + 3) // 4 * 4
            if start + size > len(data):
                raise ValueError("The initramfs ends too early")
            if name != "TRAILER!!!" and fields[1] >> 12 == 8:
                yield "/" + name.lstrip("./"), data[start:start + size]
            place = start + (size + 3) // 4 * 4
        else:
            inner = unpack(data[place:], MAX_NESTED)
            if inner is None or len(inner) >= MAX_NESTED:
                raise ValueError("The initramfs has an unknown format")
            yield from cpio_files(inner)
            return


def members(file, head):
    """Yield (name, beginning, reader of the whole) for the files inside an archive or a compressed file."""
    inner = unpack(head, HEAD)
    if inner is not None and len(inner) < HEAD and file.size > len(head):
        inner = unpack(file.read(), HEAD)  # A bzip2 block or a later stream needs more than the beginning.
    if head[:4] == b"PK\x03\x04":
        if file.size > MAX_NESTED:
            raise ValueError(f"{file.path} is too large to inspect")
        with zipfile.ZipFile(io.BytesIO(file.read())) as archive:
            for item in archive.infolist():
                if not item.is_dir():
                    with archive.open(item) as stream:
                        yield item.filename, stream.read(HEAD)
    elif (inner or head)[257:262] == b"ustar":
        data = file.read()
        if inner:
            data = unpack(data, MAX_NESTED)
        if len(data) >= MAX_NESTED:
            raise ValueError(f"{file.path} is too large to inspect")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for item in archive:
                if item.isfile():
                    yield item.name, archive.extractfile(item).read(HEAD)
    elif inner:
        yield Path(file.path).stem, inner


class Image:
    """All files of an ISO. ``root`` is the squashfs and ``outside`` maps the other paths to files."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY)
        window = Window(self.fd, 0, os.fstat(self.fd).st_size)
        self.outside, self.root = {}, None
        for file, start in iso_files(window):
            if file.path.endswith("/airootfs.sfs") and not self.root:
                self.root = Squashfs(Window(self.fd, start, file.size))
            else:
                self.outside["iso:" + file.path] = file
        for number, boot in enumerate(boot_images(window), 1):
            for file in fat_files(boot):
                self.outside[f"efi{number}:{file.path}"] = file
        if not self.root:
            raise ValueError("The ISO has no airootfs.sfs")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.fd)
