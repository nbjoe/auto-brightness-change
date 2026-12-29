from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from auto_brightness.__main__ import demo, main, monitor
from auto_brightness.hardware.polling import BrightnessPoller
from auto_brightness.hardware.probe import Inventory
from auto_brightness.panel_test import passed


class RuntimeTests(TestCase):
    def test_demo_no_devices(self):
        with patch("auto_brightness.__main__.probe_windows", side_effect=AssertionError):
            self.assertEqual(demo(), dict(simulated=True, calibrated=True, learned=True,
                                          previous=50, manual_hold=True, reached=47))

    @patch("auto_brightness.__main__.emit")
    @patch("auto_brightness.__main__.probe_windows", return_value=Inventory())
    @patch("auto_brightness.panel_test.test_panel", side_effect=AssertionError)
    def test_fail_closed_without_panel(self, write, probe, emit):
        self.assertEqual(main([]), 1)
        self.assertEqual(main(["watch", "--count", "1"]), 1)
        write.assert_not_called()

    def test_stable_unknown_and_loss(self):
        levels = iter([40, 40, 45, 45, None])
        times = iter([0, 10, 20, 1520])
        p = BrightnessPoller("s", "d", read=lambda *_: next(levels), clock=lambda: next(times))
        output = Mock()
        self.assertEqual(monitor(p, Event(), 5, 0, output), 1)
        self.assertEqual([call.kwargs["level"] for call in output.call_args_list],
                         [40, 45, 45, None])
        self.assertEqual(output.call_args_list[2].kwargs["source"], "UNKNOWN")

    def test_stopped_before_poll(self):
        stop = Event()
        stop.set()
        p = BrightnessPoller("s", "d", read=Mock(side_effect=AssertionError))
        monitor(p, stop)
        p.read.assert_not_called()

    def test_panel_requires_observation_and_restore(self):
        report = dict(initial=40, target=41, observed=41, final=40, interrupted=False)
        self.assertTrue(passed(report))
        for change in (dict(observed=None), dict(final=41), dict(interrupted=True)):
            self.assertFalse(passed(report | change))
