"""Capture exactly one PipeWire playback stream for a window recording."""

import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import threading
import time
import uuid


RATE = 48000
CHANNELS = 2
BLOCK_SECONDS = 0.02
FRAME_BYTES = CHANNELS * 2
BLOCK_BYTES = int(RATE * BLOCK_SECONDS) * FRAME_BYTES
NODE = 'PipeWire:Interface:Node'
LINK = 'PipeWire:Interface:Link'
LOST = 'App sound disconnected. Recording in silence.'


class ApplicationAudioError(Exception):
    pass


def server_identity():
    runtime = os.environ.get('PIPEWIRE_RUNTIME_DIR') or os.environ['XDG_RUNTIME_DIR']
    remote = os.environ.get('PIPEWIRE_REMOTE') or 'pipewire-0'
    stat = (Path(runtime) / remote).stat()
    return f'{stat.st_dev}-{stat.st_ino}-{stat.st_ctime_ns}'


def graph():
    try:
        identity = server_identity()
        result = subprocess.run(['pw-dump'], check=True, capture_output=True, timeout=1)
        objects = json.loads(result.stdout)
        if identity != server_identity() or not isinstance(objects, list):
            raise ValueError
        return identity, objects
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        raise ApplicationAudioError('The PipeWire playback streams are unavailable.') from exc


def playback_streams(identity, objects):
    for obj in objects:
        if obj.get('type') != NODE:
            continue
        props = obj.get('info', {}).get('props', {})
        serial = props.get('object.serial')
        if props.get('media.class') != 'Stream/Output/Audio' or type(serial) is not int or serial <= 0:
            continue
        yield obj['id'], {
            'id': f'{identity}:{serial}',
            'application': props.get('application.name') or 'Unknown app',
            'stream': props.get('media.name') or props.get('node.description') or props.get('node.name') or 'Playback',
            'serial': serial,
        }


def streams():
    if not shutil.which('pw-record'):
        raise ApplicationAudioError('The PipeWire audio recorder is unavailable.')
    return [stream for _, stream in playback_streams(*graph())]


def selected_target(token, snapshot):
    matches = [(node, stream['serial']) for node, stream in playback_streams(*snapshot)
               if stream['id'] == token]
    if len(matches) != 1:
        raise ApplicationAudioError('Sound stream gone. Choose a stream again.')
    return matches[0]


def isolated_link(objects, name, target):
    capture_nodes = [obj['id'] for obj in objects if obj.get('type') == NODE
                     and obj.get('info', {}).get('props', {}).get('node.name') == name]
    if len(capture_nodes) != 1:
        return False
    inputs = [obj['info'] for obj in objects if obj.get('type') == LINK
              and obj.get('info', {}).get('input-node-id') == capture_nodes[0]]
    return (any(link.get('state') in ('active', 'paused') for link in inputs)
            and all(link.get('output-node-id') == target for link in inputs))


def command(serial, name):
    props = {'node.name': name, 'node.dont-fallback': True, 'node.dont-reconnect': True,
             'node.dont-move': True, 'node.linger': False, 'stream.monitor': True}
    return ['pw-record', '--target', str(serial), '--properties', json.dumps(props),
            '--raw', '--rate', str(RATE), '--channels', str(CHANNELS),
            '--format', 's16', '--latency', '20ms', '-']


def pcm_block(pending):
    # Keep latency bounded when the PipeWire and wall clocks drift or the recorder stalls.
    if len(pending) > BLOCK_BYTES * 10:
        del pending[:BLOCK_BYTES * ((len(pending) // BLOCK_BYTES) - 3)]
    count = min(len(pending) // FRAME_BYTES * FRAME_BYTES, BLOCK_BYTES)
    block = bytes(pending[:count]).ljust(BLOCK_BYTES, b'\0')
    del pending[:count]
    return block


class Capture:
    def __init__(self, token):
        self.token = token
        self.process = None
        self.thread = None
        self.reader = None
        self.writer = None
        self.done = threading.Event()
        self.lost = False

    def start(self, cancelled):
        target, serial = selected_target(self.token, graph())
        name = f'kazeni-record-{uuid.uuid4().hex}'
        try:
            self.process = subprocess.Popen(command(serial, name), stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise ApplicationAudioError('The PipeWire audio recorder could not start.') from exc
        deadline = time.monotonic() + 2
        while self.process.poll() is None and time.monotonic() < deadline:
            if cancelled():
                return False
            snapshot = graph()
            if selected_target(self.token, snapshot) == (target, serial) and isolated_link(snapshot[1], name, target):
                self.reader, self.writer = os.pipe()
                os.set_blocking(self.writer, False)
                os.set_blocking(self.process.stdout.fileno(), False)
                return True
            time.sleep(0.03)
        if cancelled():
            return False
        raise ApplicationAudioError('Could not link the selected application sound stream in isolation.')

    def relay(self):
        self.thread = threading.Thread(target=self.pump)
        self.thread.start()

    def pump(self):
        pending = bytearray()
        output = b''
        tick = time.monotonic()
        try:
            while not self.done.is_set():
                # PipeWire delivers bursts that need not align with our 20 ms
                # blocks. Allow a short delay before substituting silence.
                while not self.lost and len(pending) < BLOCK_BYTES:
                    wait = max(0, tick + 0.08 - time.monotonic())
                    if not select.select([self.process.stdout], [], [], wait)[0]:
                        break
                    try:
                        chunk = os.read(self.process.stdout.fileno(), BLOCK_BYTES * 3)
                        if chunk:
                            pending.extend(chunk)
                        else:
                            self.lost = True
                            pending.clear()
                            output = b''
                    except BlockingIOError:
                        pass
                if not output:
                    # Each block fits in a Linux pipe's atomic write limit.
                    output = pcm_block(pending)
                try:
                    output = output[os.write(self.writer, output):]
                except BlockingIOError:
                    pass
                tick = max(tick + BLOCK_SECONDS, time.monotonic() - 0.08)
                self.done.wait(max(0, tick - time.monotonic()))
        except BrokenPipeError:
            pass

    def close(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join()
        for fd in (self.reader, self.writer):
            if fd is not None:
                os.close(fd)
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process.stdout.close()
