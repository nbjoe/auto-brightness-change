"""No COM, real device, OpenCV or NumPy required."""
import io
import json
import unittest
from contextlib import contextmanager, redirect_stderr
from itertools import count
from types import SimpleNamespace
from unittest.mock import Mock, patch

from auto_brightness.contracts import Action, Mode, Profile, Source
from auto_brightness.hardware.camera_check import CheckedCamera, Controls, Proof, main
from auto_brightness.hardware.polling import BrightnessPoller
from auto_brightness.learning.attribution import Evidence


def running():
    return False


class PollTests(unittest.TestCase):
    def test_baseline_immediate_takeover_and_stable_unknown(self):
        calls = []
        reader = Mock(side_effect=[40, 40, 35, 30, 30, 30, 30])
        p = BrightnessPoller("s", "d", read=reader, clock=iter([0, 10, 20, 50, 1549, 1550, 2000]).__next__,
                             on_change=lambda: calls.append((p.current, p.revision)))
        self.assertIsNone(p.current)
        for _ in range(5):
            self.assertIsNone(p.poll_once(running))
        self.assertEqual(calls, [(35, 1), (30, 2)])
        event = p.poll_once(running)
        self.assertEqual((event.session_id, event.display_key, event.source), ("s", "d", Source.UNKNOWN))
        self.assertEqual((event.first_observed_ms, event.t_ms, event.stabilized_ms), (20, 50, 1550))
        self.assertEqual((event.before, event.after), (40, 30))
        self.assertIsNone(p.poll_once(running))
        self.assertIsNotNone(p.apply_change(Action("a", "d", Source.TEST, 60), running).error)
        self.assertEqual(p.current, 30)

    def test_reader_loss_discards_pending_and_rebaselines_at_zero(self):
        for failure in (None, False, -1, 101, TimeoutError(), ValueError()):
            reader = Mock(side_effect=[40, 30, failure, 0, 0])
            p = BrightnessPoller("s", "d", read=reader, clock=count(0, 2000).__next__)
            for _ in range(3):
                self.assertIsNone(p.poll_once(running))
            self.assertIsNone(p.current)
            self.assertEqual(p.error, "BRIGHTNESS_UNAVAILABLE")
            self.assertEqual(p.revision, 2)
            self.assertIsNone(p.poll_once(running))
            self.assertIsNone(p.poll_once(running))
            self.assertEqual(p.current, 0)
            self.assertIsNone(p.error)

    def test_watch_and_cancel_during_wait_and_read(self):
        reader = Mock(side_effect=[40, 50, 50])
        waits = []
        p = BrightnessPoller("s", "d", read=reader, interval=.05, wait=waits.append,
                             evidence=lambda a, b: Evidence(system=True),
                             clock=count(0, 1500).__next__)
        event, = p.watch_brightness(lambda: len(waits) >= 3)
        self.assertEqual(event.source, Source.SYSTEM)
        self.assertEqual(reader.call_count, 3)
        self.assertEqual(list(p.watch_brightness(lambda: True)), [])
        p.read = Mock(return_value=75)
        self.assertIsNone(p.poll_once(iter([False, True]).__next__))
        self.assertEqual(p.current, 50)

    def test_cancelled_default_reader_releases_process(self):
        with patch("auto_brightness.hardware.polling.WindowsReader") as factory:
            reader = factory.return_value.__enter__.return_value
            reader.return_value = 40
            p = BrightnessPoller("s", "d", wait=lambda dt: None)
            self.assertEqual(list(p.watch_brightness(lambda: reader.called)), [])
            factory.return_value.__exit__.assert_called_once()


class Pixels:
    dtype = SimpleNamespace(name="uint8", str="|u1")

    def __init__(self, rgb, value):
        self.shape = (1, 1, 3) if rgb else (1, 1)
        self.value = value

    def tobytes(self):
        return bytes([self.value]) * (3 if len(self.shape) == 3 else 1)


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.closed = []
        self.controls = Mock(return_value=Controls(0, -5, 10))
        self.profile = Profile("p", "d", "rgb", "ir")
        self.proof = Proof("rgb", 1, 1, 8, -5, 10, True, True)
        self.ir = Proof("ir", 1, 1, 8, response_validated=True)
        self.verify = Mock(side_effect=lambda device, key, rgb: self.proof if rgb else self.ir)
        self.camera = CheckedCamera(0, 1, opener=self.open, clock=count().__next__, verify=self.verify)

    @contextmanager
    def open(self, index):
        values = count(50)
        try:
            yield index, self.controls, lambda: Pixels(index == 0, next(values))
        finally:
            self.closed.append(index)

    def test_diagnostic_only_never_accepts_stable_getter_as_proof(self):
        self.camera.verify = None
        self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))
        self.assertEqual(self.closed, [])
        report = self.camera.diagnose()
        self.assertEqual(report["rgb"]["status"], "EXPOSURE_UNVERIFIED")
        self.assertTrue(report["rgb"]["unchanged"])
        self.assertFalse(report["rgb"]["verified"])
        self.assertEqual(report["ir"]["status"], "IR_UNVERIFIED")
        self.assertEqual(report["ir"]["layout"], "GRAY8")
        self.assertNotIn("data", json.dumps(report))
        self.assertEqual(self.closed, [0, 1])

    def test_proof_must_match_every_read(self):
        for bad in (None, Proof("other", 1, 1, 8, -5, 10), Proof("rgb", 1, 1, 8, -6, 10)):
            self.verify.side_effect = [self.proof] * 4 + [bad]
            self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))
        self.assertEqual(self.closed, [0, 0, 0])

    def test_no_manual_mode_or_response_proof(self):
        for manual, validated in ((False, True), (True, False)):
            self.proof = Proof("rgb", 1, 1, 8, -5, 10, manual, validated)
            self.assertIsNone(self.camera.capture(self.profile, Mode.RGB))

    def test_real_opener_with_fake_driver_releases_without_set(self):
        driver = Mock()
        device = driver.VideoCapture.return_value
        device.read.side_effect = [(True, Pixels(True, n)) for n in range(4)]
        device.get.return_value = 0
        driver.error = RuntimeError
        with patch.dict("sys.modules", {"cv2": driver}):
            report = CheckedCamera(2, clock=count().__next__).diagnose()
        driver.VideoCapture.assert_called_once_with(2, driver.CAP_DSHOW)
        device.set.assert_not_called()
        device.release.assert_called_once()
        self.assertEqual(report["rgb"]["status"], "EXPOSURE_UNVERIFIED")

    def test_exposure_drift_and_camera_busy(self):
        self.controls.side_effect = [Controls(0, -5, 10)] * 4 + [Controls(0, -4, 10)]
        self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))
        self.controls.side_effect = PermissionError("sensitive")
        self.assertIsNone(self.camera.capture(self.profile, Mode.DUAL))
        self.assertEqual(self.camera.reports["rgb"].status, "INVALID_STREAM")
        self.assertEqual(self.closed, [0, 0])

    def test_verified_dual_and_ir_fallback_keep_same_rgb(self):
        capture = self.camera.capture(self.profile, Mode.DUAL)
        self.assertEqual((len(capture.rgb), len(capture.ir)), (3, 3))
        self.ir = None
        fallback = self.camera.capture(self.profile, Mode.DUAL)
        self.assertEqual((fallback.ir, fallback.reasons), ((), ("IR_UNAVAILABLE",)))
        self.assertEqual(fallback.rgb[0].data, capture.rgb[0].data)
        self.assertEqual(self.closed, [0, 1, 0, 1])

    def test_timeout_and_cancellation(self):
        self.camera.clock = count(0, 1600).__next__
        self.assertIsNone(self.camera.capture(self.profile, Mode.RGB))
        self.assertEqual(self.closed, [0])
        self.camera.cancel = lambda: True
        self.assertIsNone(self.camera.capture(self.profile, Mode.RGB))
        self.assertEqual(self.closed, [0])

    def test_cli_requires_consent_and_distinct_candidates(self):
        with patch("auto_brightness.hardware.camera_check.multiprocessing.get_context") as ctx:
            for args in (["--rgb-index", "0"],
                         ["--open-camera", "--rgb-index", "0", "--ir-index", "0"]):
                with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                    main(args)
            ctx.assert_not_called()
