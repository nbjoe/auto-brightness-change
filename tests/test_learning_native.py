"""Synthetic native camera buffers only."""
from random import Random
import unittest
from unittest.mock import Mock, patch

from auto_brightness.contracts import Camera, Capture, Mode, Profile
from auto_brightness.metering import native
from auto_brightness.metering.service import FrameMeter


class NativeTests(unittest.TestCase):
    def test_levels_and_layout(self):
        gray = bytes([16, 235, 0, 255, 128, 128])
        frame = native.nv12_to_bgr(2, 2, gray, 31)
        self.assertEqual((frame.format, frame.t_ms), ("BGR8", 31))
        self.assertEqual(frame.data, bytes([0]*3 + [255]*3)*2)
        # Four distinct 2x2 blocks. Check both chroma strides and BGR order.
        colors = [(63, 102, 240), (32, 240, 118), (173, 42, 26), (126, 128, 128)]
        y = bytes([63, 63, 32, 32]*2 + [173, 173, 126, 126]*2)
        uv = bytes(c for _, u, v in colors for c in (u, v))
        frame = native.nv12_to_bgr(4, 4, y+uv, 0)
        for i in range(16):
            block = (i//8)*2 + (i%4)//2
            expected = [(0, 0, 255), (255, 0, 0), (0, 255, 0), (128, 128, 128)][block]
            for got, want in zip(frame.data[3*i:3*i+3], expected):
                self.assertLessEqual(abs(got-want), 1)
        ir = native.l8_to_gray(3, 1, bytes([0, 128, 255]), 7)
        self.assertEqual((ir.format, ir.data, ir.t_ms), ("GRAY8", bytes([0, 128, 255]), 7))

    def test_reject_bad_buffers(self):
        for convert, size in [(native.nv12_to_bgr, 6), (native.l8_to_gray, 4)]:
            for args in [(2, 2, bytes(size-1), 1), (2, 2, bytes(size+2), 1),
                         (0, 2, b"", 0), (2, 2, bytearray(size), 1), (2, 2, bytes(size), -1)]:
                with self.assertRaises(ValueError):
                    convert(*args)
        for w, h in [(3, 2), (2, 3)]:
            with self.assertRaises(ValueError):
                native.nv12_to_bgr(w, h, bytes(9), 0)

    def test_hd_sampling_and_fallback(self):
        n = 1920*1080
        data = Random(7).randbytes(n*3//2)
        result = native.nv12_to_bgr(1920, 1080, data, 123)
        self.assertEqual((result.width, result.height, len(result.data)), (320, 180, 172800))
        with patch.object(native, "_np", None):
            self.assertEqual(native.nv12_to_bgr(1920, 1080, data, 123), result)
        ir = native.l8_to_gray(1920, 1080, data[:n], 123)
        self.assertEqual((ir.width, ir.height), (320, 180))
        self.assertEqual(ir.data[0], data[3*1920+3])
        self.assertEqual(ir.data[-1], data[1077*1920+1917])

    def test_meter_with_native_bursts(self):
        camera = Mock(spec=Camera)
        meter = FrameMeter(camera)
        profile = Profile("p", "d", "rgb", "ir")
        rgb = tuple(native.nv12_to_bgr(2, 2, bytes([126]*4+[128]*2), t)
                    for t in range(3))
        ir = tuple(native.l8_to_gray(3, 1, bytes(3), t+20) for t in range(3))
        camera.capture.side_effect = [Capture(rgb), Capture(rgb, ir), Capture(rgb)]
        a = meter.measure_rgb(profile)
        b = meter.measure_dual(profile)
        fallback = meter.measure_dual(profile)
        self.assertEqual((a.mode, b.mode, fallback.mode), (Mode.RGB, Mode.DUAL, Mode.RGB))
        self.assertEqual((a.rgb, b.rgb, fallback.rgb), (128/255,)*3)
        self.assertEqual((b.t_ms, b.ir, b.skew_ms), (1, 0, 20))
        self.assertEqual(camera.capture.call_count, 3)
