"""The qualification report counts only consecutive, distinct, clean desktops."""
import unittest

from scripts.reliability import summary


class Reliability(unittest.TestCase):
    def setUp(self):
        self.row = dict(commit="a", id="one", cleanup_s=60, start_s=80, total_s=150,
                        screenshot_s=.25, artifact_bytes=900)

    def test_summary_checks_the_worst_cleanup(self):
        other = dict(self.row, id="two", cleanup_s=1)
        result = summary([self.row, other])
        self.assertEqual(result["cleanup_s"], dict(maximum=60, median=30.5))
        with self.assertRaises(ValueError):
            summary([dict(self.row, cleanup_s=60.01), other])

    def test_no_reused_guests_or_mixed_revisions(self):
        for rows in ([], [self.row, self.row], [self.row, dict(self.row, id="two", commit="b")]):
            with self.assertRaises(ValueError):
                summary(rows)
