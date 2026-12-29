"""Bounded echo history, preview isolation and optional contract timestamps."""
from dataclasses import dataclass
from unittest import TestCase
from unittest.mock import patch

from auto_brightness.contracts import Action, Adjustment, Result, Source
from auto_brightness.hardware.display import HardwareAdapter, SimulatedDisplay
from auto_brightness.hardware.watcher import ECHO_LIMIT, ECHO_MS, HISTORY_LIMIT
from auto_brightness.learning.attribution import Evidence


@dataclass(frozen=True)
class TimedAdjustment(Adjustment):
    first_observed_ms: int | None = None
    stabilized_ms: int | None = None


@dataclass(frozen=True)
class TimedResult(Result):
    first_applied_ms: int | None = None
    last_applied_ms: int | None = None


def running():
    return False


class RegressionTests(TestCase):
    def setUp(self):
        self.b = SimulatedDisplay("s", "d", 40, tuple(range(0, 101, 5)))
        self.h = HardwareAdapter(self.b)

    def apply(self, op, purpose, level, cancel=running):
        prediction = "pred" if purpose == Source.AUTO else None
        return self.h.apply_change(Action(op, "d", purpose, level, prediction), cancel)

    def test_stale_echo_cannot_mask_conflict(self):
        b = self.b
        self.apply("a", Source.AUTO, 50)
        self.assertEqual(b.observe(ECHO_MS, 45, 50), "a")
        b.observe(3_600_000, 35, 35, Evidence(manual=True))
        self.assertIsNone(b.observe(3_600_010, 45, 35))
        self.assertFalse(b.echoes)
        b.confirm(3_601_500, 35)
        event, = self.h.watch_brightness(running)
        self.assertEqual((event.after, event.source), (35, Source.UNKNOWN))

    def test_bounded_logs_and_sequence(self):
        b = self.b
        self.apply("first", Source.TEST, 50)
        for i in range(HISTORY_LIMIT + 10):
            value = 55 if i % 2 == 0 else 50
            self.apply(str(i), Source.TEST, value)
            b.observe(i, value, value)
        self.assertEqual(len(b.echoes), ECHO_LIMIT)
        for log in (b.intents, b.steps, b.observations):
            self.assertEqual(len(log), HISTORY_LIMIT)
        self.assertEqual([o.seq for o in b.observations], list(range(11, HISTORY_LIMIT + 11)))
        self.assertIsNone(b.observe(b.now, 45, 50))

    def test_preview_blocks_interlopers_and_retains_first_start(self):
        self.apply("p0", Source.PREVIEW, 40)
        self.assertEqual(self.apply("t", Source.TEST, 60).error, "PREVIEW_ACTIVE")
        self.apply("p1", Source.PREVIEW, 50)
        self.apply("p2", Source.PREVIEW, 55)
        self.h.finish_preview("elsewhere")
        for purpose in (Source.TEST, Source.AUTO):
            self.assertEqual(self.apply("blocked", purpose, 60).error, "PREVIEW_ACTIVE")
        self.assertEqual(len(self.b.steps), 3)
        self.assertEqual(self.apply("r", Source.RESTORE, 40).reached, 40)
        self.assertIsNone(self.b.preview)

    def test_finish_preview_never_writes(self):
        self.apply("p", Source.PREVIEW, 50)
        self.h.finish_preview("d")
        self.h.finish_preview("d")
        self.assertTrue(self.apply("r", Source.RESTORE, 40).cancelled)
        self.assertEqual((self.b.current, len(self.b.steps)), (50, 2))
        self.assertEqual(self.apply("a", Source.AUTO, 60).reached, 60)

    @patch("auto_brightness.hardware.watcher.Adjustment", TimedAdjustment)
    @patch("auto_brightness.hardware.display.Result", TimedResult)
    def test_optional_times_across_takeover(self):
        b = self.b

        def interrupt(step):
            if step.seq == 1:
                b.advance(100)
            else:
                b.observe(120, 35, 35, Evidence(True, False, True))

        b.after_step = interrupt
        result = self.apply("a", Source.AUTO, 60)
        self.assertTrue(result.cancelled)
        self.assertEqual((result.first_applied_ms, result.last_applied_ms), (0, 100))
        b.observe(450, 30, 30, Evidence(True, False, True))
        b.observe(500, 50, 30)
        b.confirm(2100, 30)
        e, = self.h.watch_brightness(running)
        self.assertEqual((e.first_observed_ms, e.t_ms, e.stabilized_ms), (120, 450, 2100))
        self.assertEqual(e.source, Source.CORRECTION)

    @patch("auto_brightness.hardware.display.Result", TimedResult)
    def test_no_success_partial_failure_and_completion(self):
        b = self.b
        r = self.apply("c", Source.AUTO, 60, lambda: True)
        self.assertEqual((r.first_applied_ms, r.last_applied_ms), (None, None))

        def send(step):
            b.advance(b.now + 10)
            if step.seq == 2:
                raise TimeoutError
            return step.requested

        b.send = send
        r = self.apply("a", Source.AUTO, 60)
        self.assertEqual((r.first_applied_ms, r.last_applied_ms), (10, 10))
        b.send = lambda step: step.requested
        b.after_step = lambda step: b.advance(b.now + 5)
        r = self.apply("b", Source.AUTO, 60)
        self.assertEqual((r.first_applied_ms, r.last_applied_ms), (20, 30))
