"""Discover and capture a single explicitly selected V4L2 camera."""

import base64
from contextlib import contextmanager
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time


WIDTH, HEIGHT = 640, 480
FRAME_BYTES = WIDTH * HEIGHT * 3
LOST = 'Camera disconnected or stopped sending pictures. Recording continues without the overlay.'


class CameraError(Exception):
    pass


def identity(info):
    return f'{info.st_dev:x}-{info.st_ino:x}-{info.st_rdev:x}-{info.st_ctime_ns:x}'


def device(node):
    try:
        info = node.lstat()
        if not stat.S_ISCHR(info.st_mode):
            return None
        name = (Path('/sys/class/video4linux') / node.name / 'name').read_text(errors='replace').strip()
    except OSError:
        return None
    data = Path('/run/udev/data') / f'c{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}'
    try:
        caps = next((line for line in data.read_text(errors='replace').splitlines()
                     if line.startswith('E:ID_V4L_CAPABILITIES=')), '')
        if caps and ':capture:' not in caps:
            return None
    except OSError:
        pass
    return {'id': f'{node.name}:{identity(info)}', 'label': f'{name} ({node.name})'}


def devices():
    return [entry for node in sorted(Path('/dev').glob('video*'))
            if re.fullmatch(r'video[0-9]+', node.name) and (entry := device(node))]


@contextmanager
def selected_device(token):
    name, _, expected = token.partition(':')
    if not re.fullmatch(r'video[0-9]+', name):
        raise CameraError('Choose a camera from the list.')
    node = Path('/dev') / name
    entry = device(node)
    if not entry or entry['id'] != token:
        raise CameraError('The selected camera is gone. Choose a camera again.')
    try:
        descriptor = os.open(node, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as exc:
        raise CameraError('Could not open the selected camera. Check its connection and permissions.') from exc
    try:
        if identity(os.fstat(descriptor)) != expected:
            raise CameraError('The selected camera changed. Choose a camera again.')
        # Hold this V4L2 device instance open while FFmpeg opens the pinned node.
        # An unplugged instance cannot give its minor to another camera until it closes.
        yield descriptor
    finally:
        os.close(descriptor)


class Capture:
    def __init__(self):
        self.process = None
        self.thread = None
        self.latest = None

    def start(self, token, cancelled):
        if cancelled():
            return False
        with selected_device(token) as descriptor:
            self.launch(['-f', 'v4l2', '-video_size', f'{WIDTH}x{HEIGHT}',
                         '-i', f'/proc/self/fd/{descriptor}'], (descriptor,))
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if cancelled():
                return False
            if self.current() is not None:
                return True
            if self.process.poll() is not None:
                break
            time.sleep(0.03)
        raise CameraError('The selected camera did not return a picture. It may be busy or unsupported.')

    def launch(self, source, descriptors=()):
        # The helper makes FFmpeg exit if the recorder or preview is killed, even
        # while a camera driver is stalled and no writes to the pipe are happening.
        command = [sys.executable, '-I', __file__, str(os.getpid()), 'ffmpeg',
                   '-v', 'error', '-nostdin', '-xerror', '-filter_threads', '1',
                   '-probesize', '32', '-analyzeduration', '1', '-threads', '1', *source,
                   '-an', '-vf', f'fps=15,scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,'
                   f'pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1',
                   '-c:v', 'rawvideo', '-threads:v', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1']
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, pass_fds=descriptors)
        self.thread = threading.Thread(target=self.read)
        self.thread.start()

    def read(self):
        try:
            while len(frame := self.process.stdout.read(FRAME_BYTES)) == FRAME_BYTES:
                self.latest = (frame, time.monotonic())
        finally:
            self.latest = None

    def current(self):
        latest = self.latest
        if latest and time.monotonic() - latest[1] < 2:
            return latest[0]
        return None

    def close(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.thread.join()
        self.process.stdout.close()


def placement(value):
    try:
        horizontal, vertical, size = map(float, value.split(','))
        if 0 <= horizontal <= 1 and 0 <= vertical <= 1 and 0.15 <= size <= 0.6:
            return horizontal, vertical, size
    except ValueError:
        pass
    raise CameraError('Camera placement requires horizontal, vertical (0–1) and size (0.15–0.6).')


class Overlay:
    def __init__(self, width, height, position):
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QImage

        self.width = width + width % 2
        self.height = height + height % 2
        self.canvas = QImage(self.width, self.height, QImage.Format.Format_RGB32)
        if self.canvas.isNull():
            raise CameraError('Could not allocate the camera overlay canvas.')
        horizontal, vertical, size = position
        overlay_width = min(self.width, max(1, round(min(self.width, self.height * WIDTH / HEIGHT) * size)))
        overlay_height = min(self.height, max(1, round(overlay_width * HEIGHT / WIDTH)))
        self.area = QRect(round((self.width - overlay_width) * horizontal),
                          round((self.height - overlay_height) * vertical), overlay_width, overlay_height)

    def compose(self, picture, camera):
        from PySide6.QtCore import QRect, Qt
        from PySide6.QtGui import QImage, QPainter

        (width, height, format_id), pixels = picture
        formats = QImage.Format
        source_format = formats.Format_RGB32 if format_id in (0, 1) else formats.Format_RGBX8888
        source = QImage(pixels, width, height, width * 4, source_format)
        # Match the recorder's fixed canvas even if the isolated window is resized.
        fitted_width = max(2, 2 * (min(self.width * height, self.height * width) // (2 * height)))
        fitted_height = max(2, 2 * (min(self.height * width, self.width * height) // (2 * width)))
        target = QRect((self.width - fitted_width) // 2, (self.height - fitted_height) // 2,
                       fitted_width, fitted_height)
        self.canvas.fill(Qt.GlobalColor.black)
        with QPainter(self.canvas) as painter:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, source)
            if camera is not None:
                frame = QImage(camera, WIDTH, HEIGHT, WIDTH * 3, formats.Format_RGB888)
                painter.drawImage(self.area, frame)
        return self.canvas.constBits()


def preview(capture, output, cancelled):
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImage

    os.set_blocking(output, False)
    while not cancelled():
        frame = capture.current()
        if frame is None:
            raise CameraError('Camera disconnected or stopped sending pictures.')
        picture = QImage(frame, WIDTH, HEIGHT, WIDTH * 3, QImage.Format.Format_RGB888)
        small = picture.scaledToWidth(240, Qt.TransformationMode.SmoothTransformation)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not small.save(buffer, 'JPEG', 70):
            raise CameraError('Could not draw the camera preview.')
        line = memoryview(base64.b64encode(bytes(buffer.data())) + b'\n')
        buffer.close()
        while line and not cancelled():
            if not select.select([], [output], [], 0.1)[1]:
                continue
            try:
                line = line[os.write(output, line):]
            except BlockingIOError:
                pass
        time.sleep(0.125)


if __name__ == '__main__':
    import ctypes

    parent, *command = sys.argv[1:]
    libc = ctypes.CDLL(None, use_errno=True)
    # PR_SET_PDEATHSIG. Check the parent after setting it to cover the fork/exec race.
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
        sys.exit(1)
    os.execvp(command[0], command)
