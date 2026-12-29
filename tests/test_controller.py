import unittest
from dataclasses import replace
from unittest.mock import Mock

from auto_brightness.contracts import (
    Adjustment, Interval, Mode, Preference, Profile, Reading, Result, Source, State,
)
from auto_brightness.controller import BrightnessController


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.profile = Profile("p", "d", "rgb")
        self.hw = Mock()
        self.hw.apply_change.side_effect = lambda a, cancel: Result(a.op_id, a.target, cancel())
        self.c = BrightnessController(self.hw, "s", self.profile, calibrated=True, scene_delta=.1)
        self.state = State(Interval(10, 90), tuple(range(101)), enabled=True)
        self.pref = Preference("p", Mode.RGB, Interval(60, 60), .8)
        self.event = Adjustment("e", "s", "d", 200, 60, 35, Source.MANUAL,
                                first_observed_ms=100, stabilized_ms=1700)

    def tick(self, t, value=.4):
        return self.c.tick(35, Reading(self.profile, t, value), self.pref, self.state)

    def test_order_and_backwards_compatibility(self):
        self.assertIsNone(Result("o", None, True).last_applied_ms)
        for t in (-1, 201, True, float("nan")):
            with self.assertRaises(ValueError):
                replace(self.event, first_observed_ms=t)
        with self.assertRaises(ValueError):
            replace(self.event, stabilized_ms=199)
        with self.assertRaises(ValueError):
            Result("o", 50, True, None, 10, 9)

    def test_safe_levels_and_deadband(self):
        def plan(lo, hi, current=35, state=None):
            pref = replace(self.pref, interval=Interval(lo, hi))
            return self.c.plan_change("d", current, pref, state or self.state)

        self.assertEqual(plan(38, 48, 56).target, 48)
        self.assertEqual(plan(38, 48).target, 38)
        self.assertEqual(plan(47.2, 47.2).target, 47)
        self.assertIsNone(plan(38, 48, 44))
        self.assertIsNone(plan(37, 37))
        self.assertIsNone(plan(91, 95))
        self.assertIsNone(plan(38, 48, state=replace(self.state, levels=(35, 50))))
        self.assertIsNone(plan(65, 65, state=replace(self.state, levels=(35, 80))))
        self.assertIsNone(plan(90, 95, state=replace(self.state, levels=(35, 89))))
        self.assertIsNone(plan(60, 60, state=replace(self.state, enabled=False)))
        self.assertIsNone(plan(60, 60, state=replace(self.state, manual_hold=True)))

    def test_first_calibration_and_confirmation(self):
        self.c.calibrated = False
        self.tick(1)
        self.tick(2)
        self.c.begin_calibration()
        self.c.end_calibration(saved=False)
        self.assertFalse(self.c.calibrated)
        self.c.begin_calibration()
        self.c.end_calibration(saved=True)
        self.assertIsNone(self.tick(3))
        self.assertIsNone(self.tick(3))
        self.assertIsNone(self.tick(4))
        self.hw.apply_change.assert_not_called()
        self.assertEqual(self.tick(5).reached, 60)

    def test_manual_hold_without_reference_or_threshold(self):
        for ref in (None, Reading(self.profile, 300, .4), Reading(self.profile, 1800, .4)):
            self.c = BrightnessController(self.hw, "s", self.profile, calibrated=True)
            self.c.observe(self.event, ref)
            for t in range(2000, 2006):
                self.assertIsNone(self.tick(t, .9))
            self.c.resume()
            self.assertIsNone(self.tick(2006))
            self.assertEqual(self.tick(2007).reached, 60)

    def test_scene_requires_two_distinct_same_direction_readings(self):
        self.c.observe(self.event, Reading(self.profile, 1800, .4))
        for t, rgb in [(1801, .8), (1801, .8), (1802, .8), (1803, .2),
                       (1804, .41), (1805, .7)]:
            self.assertIsNone(self.tick(t, rgb))
            self.assertTrue(self.c.manual_hold)
        self.assertIsNone(self.tick(1806, .7))
        self.assertFalse(self.c.manual_hold)
        self.assertEqual(self.tick(1807, .7).reached, 60)

    def test_foreign_and_app_events_do_not_take_over(self):
        for event in (replace(self.event, display_key="x"), replace(self.event, session_id="x"),
                      replace(self.event, source=Source.PREVIEW)):
            self.c.observe(event)
        self.assertFalse(self.c.manual_hold)
        self.c.observe(replace(self.event, source=Source.UNKNOWN))
        self.assertTrue(self.c.manual_hold)

    def test_preview_and_takeover(self):
        self.c.begin_calibration()
        self.c.preview(35, 50, self.state)
        self.c.preview(50, 55, self.state)
        self.tick(1)
        self.tick(2)
        self.assertEqual(self.c.end_calibration(saved=False).reached, 35)
        self.c.begin_calibration()
        self.c.preview(35, 50, self.state)
        self.c.takeover()
        self.assertFalse(self.c.calibrating)
        self.assertEqual([call.args[0].target for call in self.hw.apply_change.call_args_list],
                         [50, 55, 35, 50])

    def test_write_failure_blocks_retries(self):
        self.hw.apply_change.side_effect = OSError
        self.tick(1)
        with self.assertRaises(OSError):
            self.tick(2)
        self.tick(3)
        self.tick(4)
        self.hw.apply_change.assert_called_once()

    def test_reentrant_takeover_cancels_current_plan(self):
        def interrupt(action, cancel):
            self.c.takeover()
            return Result(action.op_id, 45, cancel())
        self.hw.apply_change.side_effect = interrupt
        self.tick(1)
        self.assertTrue(self.tick(2).cancelled)
        self.assertTrue(self.c.manual_hold)

    def test_diagnostic_or_invalid_mode_suppresses_writes(self):
        for i, reason in enumerate(("RGB_LOCAL_REVERSAL", "RGB_STEEP_STEP")):
            self.pref = replace(self.pref, reasons=(reason,))
            self.tick(2*i)
            self.tick(2*i + 1)
        self.pref = replace(self.pref, reasons=(), mode=Mode.DUAL)
        self.tick(10)
        self.tick(11)
        self.hw.apply_change.assert_not_called()
