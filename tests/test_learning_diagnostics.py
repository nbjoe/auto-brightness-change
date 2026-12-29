import unittest
from unittest.mock import Mock

from auto_brightness.contracts import Capture, Frame, Mode, Profile
from auto_brightness.metering.diagnostics import assess_diagnostics
from auto_brightness.metering.service import FrameMeter, _pairs


RGB = [0, 144, 272]
IR = [146, 274, 418]


def summary(level=0., gain=None):
    frames = [dict(format="NV12", ms=t, mean=.4) for t in RGB]
    frames += [dict(format="L8", ms=t, mean=level) for t in IR]
    return dict(frames=frames, manual=True, exposure=-5, released=True, restored=True,
                gain=gain, fixed_gain=gain is not None, rgb_key="rgb", ir_key="ir")


class PairingTests(unittest.TestCase):
    def measure(self, stamps, levels, limit=500):
        camera = Mock()
        profile = Profile("p", "d", "rgb", "ir")
        rgb = tuple(Frame(1, 1, "BGR8", bytes([v]*3), t)
                    for t, v in zip(RGB, (100, 102, 101)))
        ir = tuple(Frame(1, 1, "GRAY8", bytes([v]), t) for t, v in zip(stamps, levels))
        camera.capture.return_value = Capture(rgb, ir)
        r = FrameMeter(camera, max_skew_ms=limit).measure_dual(profile)
        camera.capture.assert_called_once_with(profile, Mode.DUAL)
        self.assertEqual((r.rgb, r.t_ms), (101/255, 144))
        return r

    def test_shifted_bursts(self):
        for a, b in [(RGB, IR), ([0, 20, 40], [20, 40, 60])]:
            self.assertEqual(_pairs(a, b, 500), ((1, 0), (2, 1)))
            self.assertEqual(_pairs(b, a, 500), ((0, 1), (1, 2)))
        r = self.measure(IR, [10, 12, 20], 2)
        self.assertEqual((r.mode, r.skew_ms), (Mode.DUAL, 2))
        self.assertAlmostEqual(r.ir, 11/255)

    def test_extra_ir_does_not_shrink_window_or_reuse_frames(self):
        stamps = [146, 147, 274, 418]
        self.assertEqual(_pairs(RGB, stamps, 500), ((1, 0), (2, 2)))
        result = self.measure(stamps, [10, 18, 12, 20])
        self.assertAlmostEqual(result.ir, 11/255)
        self.assertEqual(result.skew_ms, 2)

    def test_reject_unreliable_ir(self):
        for stamps, levels, limit in [
            ([146], [10], 500), ([146, 146, 418], [10]*3, 500),
            (IR, [10, 12, 200], 500), (IR, [255]*3, 500), (IR, [10]*3, 1),
            ([200, 274, 900], [10]*3, 500),
        ]:
            r = self.measure(stamps, levels, limit)
            self.assertEqual((r.mode, r.ir, r.skew_ms), (Mode.RGB, None, None))
            self.assertTrue(r.reasons)


class DiagnosticTests(unittest.TestCase):
    def test_independent_time_origins_dark_and_gain(self):
        reports = [summary(i/255) for i in range(5)]
        q = assess_diagnostics(reports)
        self.assertEqual((q.rgb.count, q.ir.count, q.near_black_bursts), (5, 5, 4))
        self.assertEqual((q.paired_frames, q.median_skew_ms, q.max_skew_ms), (10, 2, 2))
        self.assertIn("GAIN_UNKNOWN", q.reasons)
        self.assertIn("IR_NEAR_BLACK", q.reasons)
        self.assertFalse(hasattr(q, "scene_delta"))
        self.assertEqual(assess_diagnostics([summary(.2, 0) for _ in range(5)]).reasons, ())

    def test_missing_invalid_and_mixed(self):
        reports = [summary(.2, 0) for _ in range(6)]
        reports[0]["ir_key"] = None
        reports[1]["frames"][-1]["mean"] = float("nan")
        reports[2]["frames"][1]["mean"] = .9
        reports[3]["error"] = "FAILED"
        q = assess_diagnostics(reports)
        self.assertEqual((q.rgb.count, q.ir.count), (5, 3))
        self.assertIn("RGB_BURST_UNSTABLE", q.reasons)
        self.assertIn("INVALID_IR_REPORT", q.reasons)
        self.assertIn("IR_UNAVAILABLE", q.reasons)
        reports[-1]["gain"] = 1
        self.assertIsNone(assess_diagnostics(reports).rgb)
        self.assertIsNone(assess_diagnostics([]).ir)
