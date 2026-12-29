"""Run from the main worktree with python -B tests/phase1_replay.py."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import auto_brightness.hardware as hardware
import auto_brightness.learning as learning
import auto_brightness.metering as metering

# Resolve only the participating modules. Always use main's contracts.
for tree, package in (("hardware", hardware), ("hardware", learning),
                      ("learning", learning), ("learning", metering)):
    package.__path__.append(str(ROOT.joinpath(tree, "src", *package.__name__.split("."))))

from auto_brightness.contracts import (
    Adjustment, Feedback, Interval, Mode, Profile, Reading, Source, State,
)
from auto_brightness.controller import BrightnessController
from auto_brightness.hardware.display import HardwareAdapter, SimulatedDisplay
from auto_brightness.learning.attribution import Evidence
from auto_brightness.learning.curves import PersonalPredictor


class Replay(unittest.TestCase):
    def setUp(self):
        self.p = Profile("p", "d", "rgb", "ir")
        self.state = State(Interval(5, 95), tuple(range(0, 101, 5)), enabled=True)
        self.b = SimulatedDisplay("s", "d", 40, self.state.levels)
        self.h = HardwareAdapter(self.b)
        self.c = BrightnessController(self.h, "s", self.p, calibrated=True)
        self.model = PersonalPredictor(dual=True)
        self.anchor = self.sample("anchor", 35, Reading(self.p, 0, .4), Source.CALIBRATION)

    def sample(self, key, value, reading, source=Source.MANUAL):
        event = Adjustment(key, key, "d", 0, 30, value, source)
        return Feedback(event, reading, Interval(value, value), reading.t_ms)

    def tick(self, t, rgb=.7, history=()):
        reading = Reading(self.p, t, rgb)
        self.b.advance(t)
        pref = self.model.predict(reading, self.anchor, history)
        return self.c.tick(self.b.current, reading, pref, self.state)

    def test_takeover_timeline(self):
        user = Evidence(manual=True, comparable=True)

        def interrupt(step):
            if step.seq == 1:
                self.b.advance(100)
            elif step.seq == 2:
                self.b.observe(120, 35, 35, user)

        self.b.after_step = interrupt
        self.tick(1)
        result = self.tick(2)
        self.assertTrue(result.cancelled)
        self.assertEqual((result.first_applied_ms, result.last_applied_ms), (2, 100))
        self.assertEqual(self.b.observe(140, 50, 35), result.op_id)
        self.b.observe(450, 30, 30, user)
        self.b.confirm(1950, 30)
        event, = self.h.watch_brightness(lambda: False)
        self.assertEqual((event.first_observed_ms, event.t_ms, event.stabilized_ms),
                         (120, 450, 1950))
        self.assertEqual((event.before, event.after, event.source), (50, 30, Source.CORRECTION))
        self.c.observe(event)
        for t in range(2000, 2010):
            self.tick(t)
        self.assertEqual([s.requested for s in self.b.steps], [45, 50])
        self.assertEqual(self.b.current, 30)
        self.assertIsNone(self.b.observe(3600000, 50, 30))

    def test_manual_after_completed_auto(self):
        self.tick(1)
        self.assertEqual(self.tick(2).reached, 60)
        self.b.observe(100, 35, 35, Evidence(manual=True))
        self.b.confirm(1600, 35)
        event, = self.h.watch_brightness(lambda: False)
        self.c.observe(event)
        self.tick(1700)
        self.tick(1800)
        self.assertEqual(self.b.current, 35)
        self.c.resume()
        self.assertIsNone(self.tick(1900))
        self.assertEqual(self.tick(2000).reached, 60)

    def test_preview(self):
        for saved in (False, True):
            self.c.begin_calibration()
            self.c.preview(40, 50, self.state)
            self.tick(self.b.now + 1)
            self.tick(self.b.now + 1)
            self.assertEqual(self.b.current, 50)
            self.c.end_calibration(saved=saved)
            self.assertEqual(self.b.current, 50 if saved else 40)
            self.assertIsNone(self.b.preview)

    def test_curve_guard_and_fallback(self):
        high = [self.sample("high", 95, Reading(self.p, 1, .6))]
        for t, x in enumerate((.45, .45, .75, .75), 1):
            self.tick(t, x, high)
        self.assertFalse(self.b.steps)
        history = [self.sample("pair", 40, Reading(self.p, 1, .6, .5, skew_ms=0)),
                   self.sample("rgb", 78, Reading(self.p, 2, .6))]
        for t, x in [(5, .6), (6, .60001)]:
            reading = Reading(self.p, t, x, .5, skew_ms=0)
            pref = self.model.predict(reading, self.anchor, history)
            self.assertEqual(pref.mode, Mode.DUAL)
            self.assertAlmostEqual(pref.interval.lower, 45, delta=.01)
            self.c.tick(self.b.current, reading, pref, self.state)
        self.assertEqual(self.b.current, 45)
        self.assertIsNone(self.tick(7, .6, history))
        self.assertEqual(self.tick(8, .6, history).reached, 55)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Replay)
    for tree, pattern in (("", "test*.py"), ("hardware", "test_hardware*.py"),
                          ("learning", "test_learning*.py")):
        directory = ROOT / tree / "tests"
        suite.addTests(unittest.TestLoader().discover(str(directory), pattern=pattern))
    raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
