"""Synthetic WinRT packets only. No WinRT device calls or native converter needed."""
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from auto_brightness.contracts import Frame, Mode, Profile
from auto_brightness.hardware.winrt import WinRTCamera, main


class WinRTTests(unittest.TestCase):
    def setUp(self):
        self.profile = Profile("p", "d", "color", "infrared")
        self.meta = dict(manual=True, fixed_gain=True, gain=0, exposure=-5,
                         restored=True, released=True, rgb_key="color", ir_key="infrared",
                         end_ms=5000, frames=[])
        self.data = b""
        for n in range(3):
            for fmt, size, skew in [("NV12", 6, 0), ("L8", 4, 5)]:
                self.meta["frames"].append(dict(format=fmt, width=2, height=2,
                                                ms=4600 + n * 100 + skew))
                self.data += bytes([20 + n + skew]) * size
        self.runner = Mock(side_effect=lambda *args: json.dumps(self.meta).encode() + b"\n" + self.data)
        self.camera = WinRTCamera(run=self.runner, clock=lambda: 1000)
        self.rgb = Mock(side_effect=lambda w, h, data, t: Frame(w, h, "BGR8", data * 2, t))
        self.ir = Mock(side_effect=lambda w, h, data, t: Frame(w, h, "GRAY8", data, t))
        mock = SimpleNamespace(nv12_to_bgr=self.rgb, l8_to_gray=self.ir)
        modules = patch.dict(sys.modules, {"auto_brightness.metering.native": mock})
        modules.start()
        self.addCleanup(modules.stop)

    def test_packed_dual_preserves_pair_timing(self):
        sample = self.camera.capture(self.profile, Mode.DUAL)
        self.runner.assert_called_once_with(True, True, True)
        self.assertEqual([f.t_ms for f in sample.rgb], [600, 700, 800])
        self.assertEqual([f.t_ms for f in sample.ir], [605, 705, 805])
        self.rgb.assert_any_call(2, 2, bytes([21]) * 6, 700)
        self.ir.assert_any_call(2, 2, bytes([26]) * 4, 705)

    def test_rgb_only_and_missing_ir(self):
        self.meta["frames"] = self.meta["frames"][::2]
        self.data = b"".join(self.data[i:i+6] for i in range(0, 30, 10))
        rgb = self.camera.capture(self.profile, Mode.RGB)
        self.runner.assert_called_once_with(False, True, True)
        dual = self.camera.capture(self.profile, Mode.DUAL)
        self.assertEqual(dual.rgb, rgb.rgb)
        self.assertEqual(dual.reasons, ("IR_UNAVAILABLE",))
        self.ir.assert_not_called()

    def test_ir_mismatch_and_conversion_failure_preserve_rgb(self):
        self.meta["ir_key"] = "other"
        self.assertFalse(self.camera.capture(self.profile, Mode.DUAL).ir)
        self.ir.assert_not_called()
        self.meta["ir_key"] = "infrared"
        self.ir.side_effect = ValueError()
        self.assertFalse(self.camera.capture(self.profile, Mode.DUAL).ir)
        self.assertEqual(self.runner.call_count, 2)

    def test_reject_unverified_controls_wrong_identity_and_failed_cleanup(self):
        for key, bad in [("manual", False), ("fixed_gain", False), ("gain", None),
                         ("gain", True), ("rgb_key", "other"), ("restored", False),
                         ("released", False), ("exposure", None)]:
            with self.subTest(key=key), patch.dict(self.meta, {key: bad}):
                self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))
                self.assertIsNotNone(self.camera.error)
        self.rgb.assert_not_called()

    def test_diagnostic_needs_no_converter_or_gain(self):
        self.meta.update(gain=None, fixed_gain=False)
        self.data = b""
        report = self.camera.diagnose()
        self.runner.assert_called_once_with(True, False, False)
        self.assertEqual(report["frames"], self.meta["frames"])
        self.assertIsNone(report["error"])
        self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))
        self.rgb.assert_not_called()

    def test_truncation_frozen_and_duplicate_timestamp(self):
        full = self.data
        for data in (full[:-1], full + b"x", bytes(len(full))):
            self.data = data
            self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))
        self.data = full
        self.meta["frames"][2]["ms"] = 4600
        self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))

    def test_cli_consent_and_no_binary_export(self):
        with patch("auto_brightness.hardware.winrt.subprocess.run") as run:
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                main([])
            run.assert_not_called()
            run.return_value.stdout = json.dumps(self.meta).encode()
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--open-camera", "--lock-exposure"]), 0)
            args = run.call_args.args[0]
            self.assertIn("-OpenCamera", args)
            self.assertIn("-LockExposure", args)
            self.assertNotIn("-Transfer", args)
            self.assertEqual(json.loads(output.getvalue())["gain"], 0)

    def test_driver_failure_does_not_expose_device_path(self):
        self.runner.side_effect = OSError("private device path")
        self.assertEqual(self.camera.diagnose(), {"error": "WINRT_FAILURE"})
