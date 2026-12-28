import unittest
from dataclasses import replace
from auto_brightness.contracts import (
    Action, Adjustment, Feedback, Interval, Mode, Profile, Reading, Source
)


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.reading = Reading(Profile("p", "screen", "rgb", "ir"), 42, .4)
        self.event = Adjustment("e", "s", "screen", 40, 50, 35, Source.MANUAL)

    def test_missing_ir_vs_black(self):
        self.assertEqual(self.reading.mode, Mode.RGB)
        self.assertEqual(replace(self.reading, ir=0, skew_ms=0).mode, Mode.DUAL)
        with self.assertRaises(ValueError):
            replace(self.reading, ir=.3)

    def test_bounds(self):
        for v in (-1, 1.1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                replace(self.reading, rgb=v)
        with self.assertRaises(ValueError):
            Interval(50, 40)

    def test_origins(self):
        for source in Source:
            event = replace(self.event, source=source, parent_prediction_id="p")
            if source in (Source.MANUAL, Source.CORRECTION, Source.CALIBRATION):
                Feedback(event, self.reading, Interval(35, 35), 1)
            else:
                with self.assertRaises(ValueError):
                    Feedback(event, self.reading, Interval(35, 35), 1)

    def test_interruption(self):
        with self.assertRaises(ValueError):
            replace(self.event, source=Source.CORRECTION)
        with self.assertRaises(ValueError):
            Action("o", "screen", Source.MANUAL, 40)
        with self.assertRaises(ValueError):
            Action("o", "screen", Source.AUTO, 40)

    def test_interval_requires_calibration(self):
        with self.assertRaises(ValueError):
            Feedback(self.event, self.reading, Interval(35, 40), 1)
        Feedback(replace(self.event, source=Source.CALIBRATION),
                 self.reading, Interval(35, 40), 1)

    def test_screen_mismatch(self):
        with self.assertRaises(ValueError):
            Feedback(replace(self.event, display_key="other"),
                     self.reading, Interval(35, 35), 1)

    def test_frame_layout(self):
        from auto_brightness.contracts import Frame, Capture
        f = Frame(1, 1, "BGR8", bytes([0, 0, 255]), 8)
        ir = Frame(1, 1, "GRAY16", bytes([255, 3]), 9, 10)
        Capture((f,), (ir,))
        with self.assertRaises(ValueError):
            Capture((ir,))
        with self.assertRaises(ValueError):
            replace(f, width=2)
