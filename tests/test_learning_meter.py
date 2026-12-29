import unittest
from struct import pack
from unittest.mock import Mock

from auto_brightness.contracts import Camera, Capture, Frame, Mode, Profile
from auto_brightness.metering.service import FrameMeter, frame_stats

PROFILE = Profile("p", "d", "rgb", "ir")


def rgb(v, t=10):
    return Frame(1, 1, "BGR8", bytes([v]*3), t)


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.camera = Mock(spec=Camera)
        self.meter = FrameMeter(self.camera)

    def dual(self, capture):
        self.camera.reset_mock()
        self.camera.capture.return_value = capture
        result = self.meter.measure_dual(PROFILE)
        self.camera.capture.assert_called_once_with(PROFILE, Mode.DUAL)
        return result

    def test_channels_and_regions(self):
        for bgr, expected in [((255, 0, 0), .0722), ((0, 255, 0), .7152),
                              ((0, 0, 255), .2126)]:
            self.assertEqual(frame_stats(Frame(1, 1, "BGR8", bytes(bgr), 0)).value, expected)
        # Each tile has 20 pixels, so both extremes are removed.
        tile = [0, 255] + [100]*18
        data = bytes(v for v in tile*9 for _ in range(3))
        stats = frame_stats(Frame(60, 3, "BGR8", data, 0))
        self.assertAlmostEqual(stats.value, 100/255)
        self.assertEqual((stats.dark, stats.saturated), (.05, .05))
        gradient = Frame(9, 1, "BGR8", bytes(x for x in range(9) for _ in range(3)), 0)
        self.assertAlmostEqual(frame_stats(gradient).value, 4/255)

    def test_sequence_and_skew(self):
        frames = (rgb(105, 1), rgb(100, 20), rgb(103, 23))
        ir = tuple(Frame(1, 1, "GRAY8", bytes([v]), t)
                   for v, t in [(12, 510), (9, 520), (11, 532)])
        result = self.dual(Capture(frames, ir))
        self.assertEqual((result.t_ms, result.skew_ms), (20, 500))
        self.assertAlmostEqual(result.rgb, 103/255)
        self.assertAlmostEqual(result.ir, 11/255)
        self.camera.capture.return_value = Capture(frames, ir)
        single = self.meter.measure_rgb(PROFILE)
        self.camera.capture.assert_called_with(PROFILE, Mode.RGB)
        self.assertEqual(single.mode, Mode.RGB)
        self.assertEqual(single.rgb, result.rgb)

    def test_ir_precision(self):
        for bits in (9, 10, 12, 16):
            frame = Frame(1, 1, "GRAY16", pack("<H", 257), 0, bits)
            self.assertEqual(self.dual(Capture((rgb(70),), (frame,))).ir, 257/(2**bits-1))
        zero = Frame(1, 1, "GRAY8", bytes(1), 10)
        self.assertEqual(self.dual(Capture((rgb(70),), (zero,))).ir, 0)

    def test_fallback(self):
        for ir, reason in [
            ((), "IR_UNAVAILABLE"),
            ((Frame(1, 1, "GRAY8", bytes([20]), 511),), "PAIR_SKEW"),
            ((Frame(1, 1, "GRAY8", bytes([255]), 10),), "IR_SATURATED"),
            ((Frame(1, 1, "GRAY16", pack("<H", 1024), 10, 10),), "IR_BITS"),
        ]:
            result = self.dual(Capture((rgb(70),), ir))
            self.assertIn(reason, result.reasons)
            self.assertEqual((result.rgb, result.ir, result.skew_ms), (70/255, None, None))

    def test_invalid_rgb(self):
        for capture in (None, Capture((rgb(0),)), Capture((rgb(255),)),
                        Capture((rgb(40), rgb(40))), Capture((rgb(40), rgb(90, 11))),
                        Capture((rgb(30),), reasons=("RGB_BLOCKED",)),
                        Capture((rgb(30),), reasons=("RGB_FROZEN",))):
            self.assertIsNone(self.dual(capture))
        self.assertIsNotNone(self.dual(Capture((rgb(1),))))
