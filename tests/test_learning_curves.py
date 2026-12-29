import unittest
from dataclasses import replace

from auto_brightness.contracts import Adjustment, Feedback, Interval, Mode, Profile, Reading, Source
from auto_brightness.learning.curves import DEFAULT_CURVE, PersonalPredictor, default_value

PROFILE = Profile("p", "d", "rgb", "ir")
CURRENT = Reading(PROFILE, 20, .6)


def feedback(key, value, reading=CURRENT, source=Source.MANUAL):
    event = Adjustment(key, key, "d", 1, 30, value, source)
    return Feedback(event, reading, Interval(value, value), 100)


ANCHOR = feedback("anchor", 35, Reading(PROFILE, 1, .4), Source.CALIBRATION)
POINT = feedback("point", 44)


class CurveTests(unittest.TestCase):
    def setUp(self):
        self.model = PersonalPredictor(prior=1., hr=.05)

    def test_example_and_undo(self):
        original = tuple(default_value(i/100) for i in range(101))
        self.assertEqual(default_value(.4), 45)
        self.assertEqual(default_value(.5), 52.5)
        for history, expected in [([], 50), ([POINT], 47), ([ANCHOR, POINT, POINT], 47), ([], 50)]:
            p = self.model.predict(CURRENT, ANCHOR, history)
            self.assertEqual(p.interval, Interval(expected, expected))
        self.assertEqual(original, tuple(default_value(i/100) for i in range(101)))
        self.assertEqual(tuple(default_value(x) for x, _ in DEFAULT_CURVE),
                         (5, 15, 30, 45, 60, 80, 100))
        far = replace(CURRENT, rgb=1.)
        self.assertAlmostEqual(self.model.predict(far, ANCHOR, [POINT]).interval.lower, 90)

    def test_interval_and_bounds(self):
        anchor = replace(ANCHOR, label=Interval(35, 41))
        self.assertEqual(self.model.predict(CURRENT, anchor, []).interval, Interval(50, 56))
        self.assertEqual(self.model.predict(CURRENT, anchor, [POINT]).interval, Interval(47, 50))
        for i in range(101):
            p = self.model.predict(replace(CURRENT, rgb=i/100), anchor, [POINT])
            self.assertTrue(0 <= p.interval.lower <= p.interval.upper <= 100)
        high = replace(anchor, label=Interval(90, 100))
        self.assertEqual(self.model.predict(CURRENT, high, []).interval, Interval(100, 100))

    def test_filtering(self):
        self.assertIsNone(self.model.predict(CURRENT, POINT, []))
        for field in ("profile_id", "rgb_key", "feature_version", "curve_version"):
            other = replace(CURRENT, profile=replace(PROFILE, **{field: "other"}))
            self.assertIsNone(self.model.predict(other, ANCHOR, []))
            history = [replace(POINT, reading=other), replace(POINT, utc_ms=99)]
            self.assertEqual(self.model.predict(CURRENT, ANCHOR, history).interval.lower, 50)

    def test_dual_and_replacement(self):
        model = PersonalPredictor(dual=True, hi=.01)
        current = replace(CURRENT, ir=0., skew_ms=10)
        point = replace(POINT, reading=current)
        distant = feedback("far", 65, replace(current, ir=1.))
        self.assertEqual(self.model.predict(current, ANCHOR, [point]).mode, Mode.RGB)
        self.assertEqual(model.predict(current, ANCHOR, [distant]).mode, Mode.RGB)
        p = model.predict(current, ANCHOR, [point, distant, feedback("single", 60)])
        self.assertEqual((p.mode, p.interval.lower), (Mode.DUAL, 47))
        changed = replace(current, profile=replace(PROFILE, ir_key="other"))
        for reading in (changed, CURRENT):
            p = model.predict(reading, ANCHOR, [point])
            self.assertEqual((p.mode, p.interval.lower), (Mode.RGB, 47))

    def test_experimental_parameters(self):
        for name in ("hr", "hi", "prior"):
            with self.assertRaises(ValueError):
                PersonalPredictor(**{name: 0})
        model = PersonalPredictor(reliability=lambda _: 0.)
        self.assertEqual(model.predict(CURRENT, ANCHOR, [POINT]).interval.lower, 50)
        conflict = [feedback("low", 0), feedback("high", 100)]
        self.assertIsNone(self.model.predict(CURRENT, ANCHOR, conflict))
        repeated = replace(POINT, event=replace(POINT.event, event_id="another"))
        self.assertEqual(self.model.predict(CURRENT, ANCHOR, [POINT, repeated]).interval.lower, 47)

    def test_dual_transition_and_missing_ir(self):
        model = PersonalPredictor(dual=True)
        query = replace(CURRENT, ir=.5, skew_ms=0)
        history = [feedback("paired", 40, query), feedback("single", 78)]
        at = model.predict(query, ANCHOR, history)
        near = model.predict(replace(query, rgb=.60001), ANCHOR, history)
        self.assertEqual(at.interval.lower, 45)
        self.assertLess(abs(near.interval.lower - at.interval.lower), .01)
        partial = model.predict(replace(query, ir=.6), ANCHOR, history)
        self.assertIn("DUAL_BLENDED", partial.reasons)
        self.assertEqual(partial.mode, Mode.DUAL)
        single = model.predict(CURRENT, ANCHOR, history)
        self.assertEqual(single.mode, Mode.RGB)
        self.assertEqual(single.interval.lower, 56)
        self.assertTrue(45 < partial.interval.lower < 56)
        previous = at
        for i in range(1, 301):
            current = model.predict(replace(query, ir=.5+i/1000), ANCHOR, history)
            self.assertLess(abs(current.interval.lower - previous.interval.lower), .3)
            self.assertFalse(any(r.startswith("RGB_") for r in current.reasons))
            previous = current
        self.assertEqual(previous.mode, Mode.RGB)

    def test_rgb_shape_diagnostics(self):
        model = PersonalPredictor()
        history = [feedback("high", 95)]
        steep = model.predict(replace(CURRENT, rgb=.45), ANCHOR, history)
        reverse = model.predict(replace(CURRENT, rgb=.75), ANCHOR, history)
        self.assertIn("RGB_STEEP_STEP", steep.reasons)
        self.assertIn("RGB_LOCAL_REVERSAL", reverse.reasons)
        for i in range(101):
            result = model.predict(replace(CURRENT, rgb=i/100), ANCHOR, [POINT])
            self.assertFalse(any(r.startswith("RGB_") for r in result.reasons))
