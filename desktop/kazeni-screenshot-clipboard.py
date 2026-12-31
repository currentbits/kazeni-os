"""Serve one explicitly copied item from anonymous memory on Wayland."""

from array import array
import importlib.util
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import time


MIME_TYPES = {
    'image/png': (b'image/png',),
    'text/plain;charset=utf-8': (b'text/plain;charset=utf-8', b'text/plain', b'UTF8_STRING'),
}
MANAGERS = (b'ext_data_control_manager_v1', b'zwlr_data_control_manager_v1')


def session(runtime):
    try:
        def nonblocking(path, flags):
            return os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
        with open(runtime / 'kazeni-review-session', 'rb', opener=nonblocking) as marker:
            stamp = marker.read(32)
        return stamp if stamp and stamp.isdigit() else None
    except FileNotFoundError:
        return b'initial'
    except OSError:
        return None


def copy(data, mime, stamp):
    try:
        with os.fdopen(os.memfd_create('kazeni-screenshot-clipboard'), 'w+b') as source:
            source.write(data)
            source.seek(0)
            process = subprocess.Popen(
                [sys.executable, '-I', __file__, mime, stamp.decode('ascii')],
                stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        with process.stdout as ready:
            if select.select([ready], [], [], 4)[0] and ready.read(1) == b'1':
                return process.wait() == 0
        process.kill()
        process.wait()
    except (OSError, ValueError):
        pass
    return False


class ClipboardSocket(socket.socket):
    def __init__(self):
        super().__init__(socket.AF_UNIX, socket.SOCK_STREAM)
        self.fds = []

    def recv(self, size):
        item_size = array('i').itemsize
        data, control, flags, _ = self.recvmsg(size, socket.CMSG_SPACE(64 * item_size), socket.MSG_CMSG_CLOEXEC)
        for level, kind, value in control:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                self.fds.extend(array('i', value))
        if flags & socket.MSG_CTRUNC:
            raise OSError('Incomplete clipboard request')
        return data

    def close(self):
        for fd in self.fds:
            os.close(fd)
        self.fds.clear()
        super().close()


def send_data(fd):
    try:
        os.set_blocking(fd, False)
        offset, size = 0, os.fstat(0).st_size
        deadline = time.monotonic() + 2
        while offset < size:
            timeout = deadline - time.monotonic()
            if timeout <= 0 or not select.select([], [fd], [], timeout)[1]:
                break
            try:
                count = os.sendfile(fd, 0, offset, min(65536, size - offset))
            except BlockingIOError:
                continue
            if not count:
                break
            offset += count
    except OSError:
        pass
    finally:
        os.close(fd)


def wayland_string(value):
    value += b'\0'
    return struct.pack('=I', len(value)) + value.ljust((len(value) + 3) & ~3, b'\0')


def round_trip(wire):
    callback = wire.object()
    wire.send(1, 0, callback)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        done = False
        for obj, opcode, data in wire.events(0.1):
            if obj == callback and opcode == 0:
                done = True
            else:
                yield obj, opcode, data
        if done:
            return
    raise OSError('No clipboard response')


def serve(wire, types, allowed, ready):
    registry = wire.object()
    wire.send(1, 1, registry)
    globals_ = {}
    for obj, opcode, data in round_trip(wire):
        if obj == registry and opcode == 0:
            name, length = struct.unpack_from('=II', data)
            globals_.setdefault(data[8:8 + length - 1], name)
    manager_interface = next((name for name in MANAGERS if name in globals_), None)
    if not manager_interface or b'wl_seat' not in globals_:
        return

    def bind(interface):
        obj = wire.object()
        data = wayland_string(interface) + struct.pack('=II', 1, obj)
        wire.send(registry, 0, globals_[interface], data=data)
        return obj

    manager, seat = bind(manager_interface), bind(b'wl_seat')
    source, device = wire.object(), wire.object()
    wire.send(manager, 0, source)  # create_data_source
    wire.send(manager, 1, device, seat)  # get_data_device
    for mime in types:
        wire.send(source, 0, data=wayland_string(mime))
    if not allowed():
        return
    wire.send(device, 0, source)  # set_selection

    def dispatch(events):
        for obj, opcode, data in events:
            if (obj, opcode) in ((source, 1), (device, 2)):  # cancelled or finished
                return False
            if obj == device and opcode == 0:  # destroy offers we do not read
                wire.send(struct.unpack('=I', data)[0], 1)
            if obj == source and opcode == 0:  # send selection
                send_data(wire.channel.fds.pop(0))
        return True

    if dispatch(round_trip(wire)):
        ready()
        while dispatch(wire.events(30)):
            pass


def main(mime, stamp):
    path = Path(__file__).with_name('kazeni-window-capture.py')
    spec = importlib.util.spec_from_file_location('kazeni_window_capture', path)
    capture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(capture)
    runtime = Path(os.environ['XDG_RUNTIME_DIR'])

    def ready():
        # Detach the selection owner so the editor can reap the launcher process.
        if os.fork():
            os._exit(0)
        os.write(1, b'1')
        os.close(1)

    with ClipboardSocket() as channel:
        channel.settimeout(0.5)
        channel.connect(str(runtime / os.environ['WAYLAND_DISPLAY']))
        try:
            serve(capture.Wayland(channel), MIME_TYPES[mime],
                  lambda: session(runtime) == stamp.encode('ascii'), ready)
        except (OSError, capture.CaptureError, IndexError, struct.error):
            pass


if __name__ == '__main__':
    main(*sys.argv[1:])
