"""Application stream selection and silent continuation after capture loss."""

from pathlib import Path
import array
import json
import math
import os
import select
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_recording import record


audio = record.application_audio


def node(index, serial, media_class='Stream/Output/Audio', name='Player'):
    return {'id': index, 'type': audio.NODE, 'info': {'props': {
        'object.serial': serial, 'media.class': media_class, 'node.name': name,
        'application.name': 'Media player', 'media.name': 'Playback',
    }}}


def link(source):
    return {'type': audio.LINK, 'info': {
        'output-node-id': source, 'input-node-id': 20, 'state': 'active',
    }}


class SelectionTests(unittest.TestCase):
    def test_only_playback_streams_are_offered_with_distinct_explicit_choices(self):
        objects = [node(1, 200), node(2, 201), node(3, 202, 'Audio/Sink'),
                   node(4, 203, 'Audio/Source'), node(5, 204, 'Stream/Input/Audio')]
        items = [stream for _, stream in audio.playback_streams('server', objects)]
        self.assertEqual([item['id'] for item in items], ['server:200', 'server:201'])
        self.assertEqual(items[0]['application'], 'Media player')
        self.assertEqual(items[0]['stream'], 'Playback')

    def test_stale_id_cannot_select_a_reused_node_or_a_restarted_server(self):
        for snapshot in [('server', [node(1, 201)]), ('new-server', [node(1, 200)]),
                         ('server', [node(1, 200), node(2, 200)])]:
            with self.subTest(snapshot=snapshot), patch.object(audio, 'graph', return_value=snapshot), \
                    patch.object(audio.subprocess, 'Popen') as launch:
                with self.assertRaises(audio.ApplicationAudioError):
                    audio.Capture('server:200').start(lambda: False)
                launch.assert_not_called()

    def test_capture_link_requires_the_selected_node_and_rejects_mixed_inputs(self):
        capture = node(20, 400, 'Stream/Input/Audio', 'capture')
        self.assertTrue(audio.isolated_link([capture, link(10), link(10)], 'capture', 10))
        self.assertFalse(audio.isolated_link([capture], 'capture', 10))
        self.assertFalse(audio.isolated_link([capture, link(11)], 'capture', 10))
        self.assertFalse(audio.isolated_link([capture, link(10), link(11)], 'capture', 10))

    def test_command_pins_the_target_and_disallows_fallback_and_movement(self):
        command = audio.command(200, 'capture')
        self.assertEqual(command[command.index('--target') + 1], '200')
        props = json.loads(command[command.index('--properties') + 1])
        for key in ('node.dont-fallback', 'node.dont-reconnect', 'node.dont-move'):
            self.assertTrue(props[key])

    def test_application_mode_requires_a_stream_and_a_window(self):
        for mode, stream in [('screen', 'server:200'), ('area', 'server:200'), ('window', None)]:
            with self.subTest(mode=mode, stream=stream), self.assertRaises(record.RecordingError):
                record.record(mode, 'application', Path('/unused'), stream)


class OutputTests(unittest.TestCase):
    def test_a_three_block_pipewire_burst_does_not_drop_samples(self):
        blocks = [bytes([n]) * audio.BLOCK_BYTES for n in (1, 2, 3)]
        pending = bytearray(b''.join(blocks))
        self.assertEqual([audio.pcm_block(pending) for _ in blocks], blocks)
        self.assertFalse(pending)

    def fake_capture(self, input_fd):
        capture = audio.Capture('server:200')
        capture.process = subprocess.Popen(['cat'], stdin=input_fd, stdout=subprocess.PIPE)
        capture.reader, capture.writer = os.pipe()
        os.set_blocking(capture.writer, False)
        os.set_blocking(capture.process.stdout.fileno(), False)
        self.addCleanup(capture.close)
        return capture

    def test_loss_pads_with_silence_without_opening_a_replacement_source(self):
        read_fd, write_fd = os.pipe()
        try:
            capture = self.fake_capture(read_fd)
            capture.relay()
            self.assertTrue(select.select([capture.reader], [], [], 1)[0])
            os.read(capture.reader, audio.BLOCK_BYTES)
        finally:
            os.close(read_fd)
            os.close(write_fd)
        capture.process.wait(timeout=2)
        for _ in range(10):
            self.assertTrue(select.select([capture.reader], [], [], 1)[0])
            self.assertEqual(os.read(capture.reader, audio.BLOCK_BYTES), bytes(audio.BLOCK_BYTES))
            if capture.lost:
                break
        self.assertTrue(capture.lost)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg tools are required')
    def test_window_encoder_finishes_with_video_and_a_silent_tail_after_audio_eof(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = Path(directory) / 'draft.mkv'
            # FFmpeg timestamps pictures as it reads them. Use a frame larger than
            # the pipe so a slow startup cannot buffer the whole clip before then.
            width, height = 320, 240
            reader, writer = os.pipe()
            try:
                process = record.window_encoder(draft, [], width, height, reader)
            finally:
                os.close(reader)
            try:
                samples = array.array('h', (int(10000 * math.sin(2 * math.pi * 440 * (i // 2) / audio.RATE))
                                            for i in range(audio.BLOCK_BYTES * 2 // 2)))
                os.write(writer, samples.tobytes())
            finally:
                os.close(writer)
            header = record.window_capture.bmp_header(width, height, 1)
            pixels = bytes(width * height * 4)
            os.set_blocking(process.stdin.fileno(), False)
            try:
                for _ in range(8):
                    record.write_picture(process.stdin, header, pixels)
                    select.select([], [], [], 1 / 30)
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise
            self.assertEqual(process.returncode, 0)
            output = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(draft)],
                                    check=True, capture_output=True, timeout=5)
            self.assertEqual({track['codec_type'] for track in json.loads(output.stdout)['streams']},
                             {'audio', 'video'})
            decoded = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(draft), '-map', '0:a:0',
                                      '-f', 's16le', 'pipe:1'], check=True, capture_output=True, timeout=5)
            samples = array.array('h', decoded.stdout)
            self.assertGreater(len(samples), audio.RATE * audio.CHANNELS * 0.15)
            self.assertGreater(max(samples[:audio.RATE // 10]), 5000)
            self.assertLess(max(map(abs, samples[-audio.BLOCK_BYTES:])), 100)
