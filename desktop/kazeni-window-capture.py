"""One isolated toplevel via Wayland's foreign-toplevel and image-copy protocols."""

from contextlib import contextmanager
import json
import mmap
import os
import re
import socket
import struct
import time


class CaptureError(Exception):
    pass


class CaptureEnded(Exception):
    pass


# wl_shm's little-endian 8-bit RGB formats (with or without alpha).
RGB_MASKS = {
    0: (0xff0000, 0xff00, 0xff),
    1: (0xff0000, 0xff00, 0xff),
    int.from_bytes(b'AB24', 'little'): (0xff, 0xff00, 0xff0000),
    int.from_bytes(b'XB24', 'little'): (0xff, 0xff00, 0xff0000),
}
MAX_PIXELS = 8192 * 4320


def bmp_header(width, height, format_id):
    size = 4 * width * height
    # Top-down BI_BITFIELDS bitmap. Alpha is ignored by the video encoder.
    return struct.pack('<2sIHHIIiiHHIIiiIIIII', b'BM', 66 + size, 0, 0, 66, 40,
                       width, -height, 1, 32, 3, size, 0, 0, 0, 0, *RGB_MASKS[format_id])


def peer(channel):
    return channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)


def active_id(runtime, wayland):
    signature = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE', '')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', signature):
        raise CaptureError('Hyprland did not identify this session.')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as ipc:
        ipc.settimeout(1)
        ipc.connect(str(runtime / 'hypr' / signature / '.socket.sock'))
        if peer(ipc) != peer(wayland):
            raise CaptureError('The desktop and active window belong to different sessions.')
        ipc.sendall(b'j/activewindow')
        reply = bytearray()
        deadline = time.monotonic() + 2
        while len(reply) < 65536 and time.monotonic() < deadline:
            chunk = ipc.recv(8192)
            if not chunk:
                break
            reply.extend(chunk)
        else:
            raise CaptureError('Hyprland returned an incomplete active window.')
    try:
        window = json.loads(reply)
        identifier = window.get('stableId', '')
        if window.get('mapped') and re.fullmatch(r'[0-9a-f]{1,16}', identifier):
            return identifier.encode()
    except (ValueError, AttributeError, TypeError):
        pass
    raise CaptureError('No capturable window is active.')


class Wayland:
    """Wire transport for these fd-free events and the wl_shm pool request."""

    def __init__(self, channel):
        self.channel = channel
        self.pending = bytearray()
        self.next_id = 2
        self.reusable = []

    def object(self):
        if self.reusable:
            return self.reusable.pop()
        result = self.next_id
        self.next_id += 1
        return result

    def send(self, obj, opcode, *args, data=b'', fd=None):
        payload = struct.pack(f'={len(args)}I', *args) + data
        request = struct.pack('=II', obj, (len(payload) + 8) << 16 | opcode) + payload
        if fd is None:
            self.channel.sendall(request)
        else:
            sent = self.channel.sendmsg([request], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack('=i', fd))])
            if sent < len(request):
                self.channel.sendall(request[sent:])

    def events(self, timeout):
        self.channel.settimeout(timeout)
        try:
            chunk = self.channel.recv(65536)
        except (BlockingIOError, TimeoutError):
            return
        finally:
            self.channel.settimeout(0.5)
        if not chunk:
            raise CaptureError('The compositor disconnected.')
        self.pending.extend(chunk)
        offset = 0
        while len(self.pending) - offset >= 8:
            obj, header = struct.unpack_from('=II', self.pending, offset)
            size, opcode = header >> 16, header & 0xffff
            if size < 8 or size % 4:
                raise CaptureError('The compositor sent an invalid capture event.')
            end = offset + size
            if end > len(self.pending):
                break
            payload = bytes(self.pending[offset + 8:end])
            offset = end
            if obj == 1 and opcode == 0:
                raise CaptureError('The compositor rejected window capture.')
            if obj == 1 and opcode == 1:
                deleted, = struct.unpack('=I', payload)
                self.reusable.append(deleted)
            else:
                yield obj, opcode, payload
        del self.pending[:offset]


@contextmanager
def open_window(runtime, display, cancelled):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(0.5)
        channel.connect(str(runtime / display))
        with Window(Wayland(channel), active_id(runtime, channel), cancelled) as window:
            yield window


def still(runtime, display, cancelled, timeout=5):
    """Return one isolated BMP, never a crop of the visible desktop."""
    with open_window(runtime, display, cancelled) as window:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            window.poll(0.05)
            picture = window.picture()
            if picture is not None:
                constraints, pixels = picture
                return bmp_header(*constraints) + pixels
            # The first poll may only have announced the buffer constraints.
            # A resize can also invalidate an outstanding request.
            window.request()
    raise CaptureError('The compositor did not return a picture of the window.')


class Window:
    def __init__(self, wire, identifier, cancelled):
        self.wire = wire
        self.identifier = identifier
        self.cancelled = cancelled
        self.globals = {}
        self.handles = {}
        self.target = self.listing = self.session = self.frame = None
        self.dimensions = self.constraints = self.buffer = self.mapping = None
        self.formats = []
        self.ready = self.retry = False
        self.shm = None

    def __enter__(self):
        self.registry = self.wire.object()
        self.wire.send(1, 1, self.registry)  # wl_display.get_registry
        self.sync()
        self.shm = self.bind(b'wl_shm')
        self.listing = self.bind(b'ext_foreign_toplevel_list_v1')
        sources = self.bind(b'ext_foreign_toplevel_image_capture_source_manager_v1')
        copies = self.bind(b'ext_image_copy_capture_manager_v1')
        self.sync()
        targets = [handle for handle, identifier in self.handles.items() if identifier == self.identifier]
        if len(targets) != 1:
            raise CaptureError('The active window could not be identified unambiguously.')
        self.target = targets[0]
        for handle in self.handles.keys() - {self.target}:
            self.wire.send(handle, 0)  # ext_foreign_toplevel_handle_v1.destroy
            del self.handles[handle]
        source = self.wire.object()
        self.wire.send(sources, 0, source, self.target)
        self.session = self.wire.object()
        self.wire.send(copies, 0, self.session, source, 0)  # omit the cursor
        return self

    def __exit__(self, *_):
        if self.mapping is not None:
            self.mapping.close()
            self.mapping = None

    def bind(self, interface):
        name = self.globals.get(interface)
        if name is None:
            raise CaptureError('The compositor does not support isolated window capture.')
        obj = self.wire.object()
        string = interface + b'\0'
        self.wire.send(self.registry, 0, name, len(string),
                       data=string.ljust((len(string) + 3) & ~3, b'\0') + struct.pack('=II', 1, obj))
        return obj

    def sync(self):
        callback = self.wire.object()
        self.wire.send(1, 0, callback)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if self.poll(min(0.05, max(0, deadline - time.monotonic())), callback):
                return
        raise CaptureError('The compositor did not respond to window capture.')

    def poll(self, timeout, callback=None):
        if self.cancelled():
            raise CaptureEnded()
        synced = False
        for obj, opcode, data in self.wire.events(timeout):
            if obj == callback and opcode == 0:
                synced = True
            elif obj == self.registry and opcode == 0:
                name, length = struct.unpack_from('=II', data)
                self.globals[data[8:8 + length - 1]] = name
            elif obj == self.listing and opcode == 0:
                handle, = struct.unpack('=I', data)
                if self.target is None:
                    self.handles[handle] = None
                else:
                    self.wire.send(handle, 0)
            elif obj in self.handles:
                if opcode == 0:  # closed
                    if obj == self.target:
                        raise CaptureEnded()
                    self.wire.send(obj, 0)
                    del self.handles[obj]
                elif opcode == 4:  # identifier
                    length, = struct.unpack_from('=I', data)
                    self.handles[obj] = data[4:4 + length - 1]
            elif obj == self.session:
                self.session_event(opcode, data)
            elif obj == self.frame:
                if opcode == 0 and struct.unpack('=I', data) != (0,):
                    raise CaptureError('The compositor returned an unsupported window transform.')
                if opcode == 3:  # ready
                    self.ready = True
                elif opcode == 4:  # failed
                    reason, = struct.unpack('=I', data)
                    if reason == 2:  # stopped
                        raise CaptureEnded()
                    if reason != 1:  # buffer constraints changed
                        raise CaptureError('The compositor could not copy the window.')
                    self.retry = True
        return synced

    def session_event(self, opcode, data):
        if opcode == 0:
            self.dimensions = struct.unpack('=II', data)
        elif opcode == 1:
            format_id, = struct.unpack('=I', data)
            self.formats.append(format_id)
        elif opcode == 4:  # done
            format_id = next((value for value in self.formats if value in RGB_MASKS), None)
            width, height = self.dimensions or (0, 0)
            self.formats.clear()
            if format_id is None:
                raise CaptureError('The window uses an unsupported pixel format.')
            if not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= MAX_PIXELS):
                raise CaptureError('The window is too large or has no drawable area.')
            self.constraints = (width, height, format_id)
        elif opcode == 5:  # stopped
            raise CaptureEnded()

    def request(self):
        if self.frame is not None or self.constraints is None:
            return
        width, height, format_id = self.constraints
        if self.buffer is None or self.buffer_constraints != self.constraints:
            if self.buffer is not None:
                self.wire.send(self.buffer, 0)  # wl_buffer.destroy
                self.mapping.close()
                self.mapping = None
            size = width * height * 4
            pool = self.wire.object()
            self.buffer = self.wire.object()
            fd = os.memfd_create('kazeni-window-frame', os.MFD_CLOEXEC)
            try:
                os.ftruncate(fd, size)
                self.mapping = mmap.mmap(fd, size)
                self.wire.send(self.shm, 0, pool, size, fd=fd)
            finally:
                os.close(fd)
            self.wire.send(pool, 0, self.buffer, 0, width, height, width * 4, format_id)
            self.wire.send(pool, 1)  # wl_shm_pool.destroy
            self.buffer_constraints = self.constraints
        self.frame = self.wire.object()
        self.wire.send(self.session, 0, self.frame)
        self.wire.send(self.frame, 1, self.buffer)
        self.wire.send(self.frame, 2, 0, 0, width, height)
        self.wire.send(self.frame, 3)

    def picture(self):
        if not (self.ready or self.retry):
            return None
        self.wire.send(self.frame, 0)
        self.frame = None
        ready = self.ready
        self.ready = self.retry = False
        if ready:
            return self.buffer_constraints, self.mapping[:]
        return None
