"""Frame and timing checks without a VM."""
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

trial = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/desktop-latency.py"))


class Latency(unittest.TestCase):
    def test_wait_for_prompt_before_sending_cat(self):
        width = trial["WIDTH"]
        frame = bytearray(width * trial["HEIGHT"] * 3)
        self.assertFalse(trial["prompt_ready"](frame))
        for line, column in [(112, 0), (94, 15)]:
            for row in range(line, line + 18):
                start = 3 * (row * width + 26 + 9 * column)
                frame[start:start+27] = bytes((255, 177, 122)) * 9
            self.assertEqual(trial["prompt_ready"](frame), line == 94)
        self.assertTrue(trial["cursor"](frame, 0))

    def test_p95_is_nearest_rank_for_24_keys(self):
        times = [900, 151] + [10] * 22
        result = trial["summary"](times)
        self.assertEqual(result["median_ms"], 10)
        self.assertEqual(result["p95_ms"], 151)
        self.assertEqual(result["max_ms"], 900)
        self.assertEqual(result["samples_ms"], times)

    def test_check_both_echoed_rows_and_different_glyphs(self):
        width = trial["WIDTH"]
        frame = bytearray(width * trial["HEIGHT"] * 3)
        for line in range(2):
            for i, key in enumerate(trial["TEXT"]):
                offset = 3 * ((112 + 18 * line) * width + 26 + 9 * i)
                count = 3 * (1 + trial["TEXT"].index(key))
                frame[offset:offset+count] = bytes([255]) * count
        trial["check_echo"](frame)
        frame[offset:offset+count] = bytes(count)
        with self.assertRaises(RuntimeError):
            trial["check_echo"](frame)
        with self.assertRaises(RuntimeError):
            trial["check_echo"](bytes(len(frame)))

    def test_bar_updates_are_not_launcher_transitions(self):
        frame = bytes(trial["WIDTH"] * trial["HEIGHT"] * 3)
        self.assertFalse(trial["changed"](frame, bytes([255]) * (3 * trial["WIDTH"] * 40) + frame[3*1280*40:]))
        self.assertTrue(trial["changed"](frame, bytes([100]) * len(frame)))

    def measure(self, delays, result=None):
        now = ready_at = 0.0
        visible = pending = 0
        transitions = {
            ("ret",): "terminal",
            ("meta_l", "spc"): "launcher",
            ("esc",): "terminal",
            ("meta_l", "2"): "workspace",
            ("meta_l", "1"): "terminal",
        }

        def advance(seconds):
            nonlocal now
            now += seconds

        def command(stream, name, **args):
            nonlocal pending, ready_at
            if name == "send-key":
                keys = tuple(key["data"] for key in args["keys"])
                pending = transitions[keys] if keys in transitions else visible + 1
                ready_at = now + delays.pop((visible, pending), 0)

        def capture(stream, shot):
            nonlocal visible
            advance(.05)
            if now >= ready_at:
                visible = pending
            return visible

        measure = trial["measure"]
        socket = SimpleNamespace(makefile=lambda mode: BytesIO(b'{"QMP": {}}\n'))
        with TemporaryDirectory() as directory, patch.dict(measure.__globals__, {
            "vm": SimpleNamespace(channel=lambda *args, **kwargs: nullcontext(socket), qmp_command=command),
            "time": SimpleNamespace(monotonic=lambda: now, sleep=advance),
            "capture": capture,
            "cursor": lambda frame, index: frame == index,
            "glyph": lambda frame, index, line=0: b"\x01" * 4 if not line or frame == "terminal" else b"",
            "changed": lambda frame, terminal: frame != terminal,
            "check_echo": Mock(),
        }):
            return measure(Path(directory), result)

    def test_slowest_key_and_return_can_freeze_while_p95_passes(self):
        result = self.measure({(1, 2): 2.1, ("launcher", "terminal"): 2.6})
        self.assertEqual(result["echoed"], 24)
        self.assertEqual(result["typing"]["p95_ms"], 50)
        self.assertGreaterEqual(result["typing"]["max_ms"], 2100)
        self.assertTrue(result["target_met"])
        self.assertEqual(result["launcher"]["max_ms"], 50)
        stall = result["desktop_stall"]
        self.assertGreaterEqual(stall["longest_ms"], 2600)
        self.assertEqual(stall["action"], "launcher return")
        self.assertTrue(stall["response_seen"])
        self.assertTrue(stall["multi_second_freeze"])

    def test_missing_response_leaves_a_lower_bound_in_the_report(self):
        result = {}
        with self.assertRaisesRegex(TimeoutError, "No matching visible response"):
            self.measure({(1, 2): float("inf")}, result)
        self.assertFalse(result["target_met"])
        self.assertEqual(result["echoed"], 0)
        self.assertEqual(result["typing"]["samples_ms"], [50])
        stall = result["desktop_stall"]
        self.assertGreaterEqual(stall["longest_ms"], 12000)
        self.assertEqual(stall["action"], "typing key 2")
        self.assertFalse(stall["response_seen"])
        self.assertTrue(stall["multi_second_freeze"])
