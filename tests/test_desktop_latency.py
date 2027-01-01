"""Frame and timing checks without a VM."""
from pathlib import Path
import runpy
import unittest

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
