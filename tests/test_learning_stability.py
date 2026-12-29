import unittest
from dataclasses import replace
from unittest.mock import Mock

from auto_brightness.contracts import Camera, Capture, Frame, Profile, Reading
from auto_brightness.metering.service import FrameMeter
from auto_brightness.metering.stability import assess_stability, estimate_scene_delta

PROFILE = Profile("p", "screen", "fixed-rgb", "fixed-ir")


def series(*values):
    return [Reading(PROFILE, i*100, value) for i, value in enumerate(values)]


def burst(i, level, ir):
    rgb = tuple(Frame(3, 3, "BGR8", bytes([level+j])*27, 100*i+j+1)
                for j in (-1, 0, 1))
    gray = () if ir is None else tuple(
        Frame(3, 3, "GRAY8", bytes([ir])*9, 100*i+j+2) for j in (-1, 0, 1))
    return Capture(rgb, gray)


class StabilityTests(unittest.TestCase):
    def test_meter_replay_and_ir_dropout(self):
        camera = Mock(spec=Camera)
        meter = FrameMeter(camera)
        levels = [99, 100, 101, 99, 100, 101, 100]
        deltas = []
        for method, infrared in [
            (meter.measure_rgb, [None]*7),
            (meter.measure_dual, [0]*7),
            (meter.measure_dual, [0, None, 0, 80, 0, None, 0]),
        ]:
            camera.reset_mock()
            camera.capture.side_effect = [burst(i, v, infrared[i]) for i, v in enumerate(levels)]
            readings = [method(PROFILE) for _ in levels]
            report = assess_stability(readings)
            self.assertEqual(camera.capture.call_count, len(levels))
            self.assertEqual(report.rgb.count, 7)
            self.assertAlmostEqual(report.rgb.center, 100/255)
            self.assertAlmostEqual(report.rgb.span, 2/255)
            self.assertEqual(report.reasons, ())
            self.assertIsNotNone(report.scene_delta)
            deltas.append(report.scene_delta)
            if infrared[0] is None:
                self.assertIsNone(report.ir)
            else:
                self.assertEqual(report.ir.count, infrared.count(0) + infrared.count(80))
                self.assertEqual(report.ir.outliers, infrared.count(80))
        self.assertEqual(len(set(deltas)), 1)

    def test_noise_margin(self):
        flat = estimate_scene_delta(series(*([.4]*7)))
        noisy = series(.395, .4, .405, .395, .4, .405, .4)
        delta = estimate_scene_delta(noisy)
        self.assertGreater(flat, 0)
        self.assertGreater(delta, flat)
        self.assertGreater(delta, assess_stability(noisy).rgb.span)
        self.assertLessEqual(delta, 1)

    def test_reject_invalid_windows(self):
        good = series(*([.4]*7))
        for window in ([], good[:4], good[::-1], good + good):
            self.assertIsNone(estimate_scene_delta(window))
        for field in ("profile_id", "display_key", "rgb_key", "ir_key",
                      "feature_version", "curve_version"):
            profile = replace(PROFILE, **{field: "new"})
            window = good[:-1] + [replace(good[-1], profile=profile)]
            self.assertIn("MIXED_PROFILE", assess_stability(window).reasons)
            self.assertIsNone(estimate_scene_delta(window))
        for changes in [dict(quality=.8), dict(reasons=("EXPOSURE_UNLOCKED",)),
                        dict(reasons=("RGB_FROZEN",)), dict(rgb=0), dict(rgb=1)]:
            self.assertIsNone(estimate_scene_delta(good[:-1] + [replace(good[-1], **changes)]))

    def test_reject_anomalies(self):
        for readings, reason in [
            (series(.4, .4, .42, .4, .4), "RGB_OUTLIER"),
            (series(.4, .405, .41, .415, .42, .425, .43), "RGB_DRIFT"),
            (series(.35, .45, .35, .45, .35, .45), "RGB_SPREAD"),
        ]:
            report = assess_stability(readings)
            self.assertIn(reason, report.reasons)
            self.assertIsNone(report.scene_delta)
