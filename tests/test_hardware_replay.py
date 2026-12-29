import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from auto_brightness.contracts import Action, Frame, Mode, Profile, Source
from auto_brightness.hardware.camera import CameraAdapter
from auto_brightness.hardware.display import HardwareAdapter, SimulatedDisplay
from auto_brightness.hardware.probe import Inventory, Panel, probe_windows
from auto_brightness.learning.attribution import Evidence


def running():
    return False


USER = Evidence(manual=True)
RELATED = Evidence(manual=True, comparable=True)
AUTO = Action("A7", "d", Source.AUTO, 60, "p")
PREVIEW = Action("P", "d", Source.PREVIEW, 50)
RESTORE = Action("R", "d", Source.RESTORE, 40)


class ReplayTests(unittest.TestCase):
    def panel(self, **kwargs):
        self.b = SimulatedDisplay("s", "d", 40, tuple(range(0, 101, 5)), **kwargs)
        self.h = HardwareAdapter(self.b)
        return self.b

    def drain(self):
        return list(self.h.watch_brightness(running))

    def test_takeover_and_late_echo(self):
        for evidence, expected in [(RELATED, Source.CORRECTION), (USER, Source.MANUAL),
                                   (Evidence(), Source.UNKNOWN), (Evidence(system=True), Source.SYSTEM),
                                   (Evidence(True, True, True), Source.UNKNOWN)]:
            with self.subTest(expected=expected):
                def interrupt(step):
                    if step.seq == 2:
                        b.observe(100, 35, 35, evidence)

                b = self.panel(after_step=interrupt)
                result = self.h.apply_change(AUTO, running)
                self.assertTrue(result.cancelled)
                self.assertEqual(result.reached, 50)
                self.assertEqual([s.requested for s in b.steps], [45, 50])
                self.assertEqual(b.intents["A7"].action.target, 60)
                for i, old in enumerate((50, 45, 50)):
                    self.assertEqual(b.observe(500 + i, old, 35), "A7")
                b.confirm(1599, 35)
                self.assertEqual(self.drain(), [])
                b.confirm(1600, 35)
                event, = self.drain()
                self.assertEqual((event.before, event.after, event.source), (50, 35, expected))
                self.assertEqual(event.parent_prediction_id, "p" if expected == Source.CORRECTION else None)
                self.assertEqual(self.drain(), [])

    def test_rapid_repeats_slow_drag_and_distinct_operations(self):
        b = self.panel()
        for t, value in [(1, 45), (100, 50), (1400, 55), (2800, 60)]:
            b.observe(t, value, value, USER)
        b.observe(3000, 60, 60, USER)
        b.confirm(4300, 60)
        b.observe(4500, 50, 50, USER)
        b.confirm(6000, 50)
        self.assertEqual(list(self.h.watch_brightness(lambda: True)), [])
        a, c = self.drain()
        self.assertNotEqual(a.event_id, c.event_id)
        self.assertEqual([(e.before, e.after, e.source) for e in (a, c)],
                         [(40, 60, Source.MANUAL), (60, 50, Source.MANUAL)])

    def test_return_to_start_and_changed_poll(self):
        b = self.panel()
        b.observe(10, 35, 35, USER)
        b.observe(50, 40, 40, USER)
        b.confirm(1550, 40)
        self.assertEqual(self.drain(), [])
        b.observe(1600, 50, 50, USER)
        b.confirm(3100, 55)
        self.assertEqual(self.drain(), [])
        b.confirm(4600, 55)
        self.assertEqual(self.drain()[0].source, Source.UNKNOWN)

    def test_no_echo_learning_or_cross_session_match(self):
        b = self.panel()
        self.h.apply_change(AUTO, running)
        self.assertEqual(b.observe(2000, 60, 60), "A7")
        self.assertEqual(b.observe(9000, 45, 60), "A7")
        b.confirm(11000, 60)
        self.assertEqual(self.drain(), [])
        for s, d in [("new", "d"), ("s", "other")]:
            other = SimulatedDisplay(s, d, 60, (45, 60))
            self.assertIsNone(other.observe(1, 45, 60))
        with self.assertRaises(ValueError):
            b.observe(1, 60, 60)

    def test_same_level_collision_and_cancel_each_step(self):
        b = self.panel(after_step=lambda s: b.observe(10, 45, 45, USER))
        self.assertTrue(self.h.apply_change(AUTO, running).cancelled)
        b.confirm(2000, 45)
        self.assertEqual(self.drain(), [])
        b = self.panel()
        result = self.h.apply_change(AUTO, lambda: len(b.steps) == 2)
        self.assertTrue(result.cancelled)
        self.assertEqual(b.current, 50)

    def test_restore_preview_only_if_untouched(self):
        for touched in (False, True):
            b = self.panel()
            self.h.apply_change(PREVIEW, running)
            if touched:
                b.observe(10, 35, 35, USER)
                b.confirm(1510, 35)
            self.assertEqual(self.h.apply_change(RESTORE, running).cancelled, touched)
            self.assertEqual(b.current, 35 if touched else 40)
            if not touched:
                self.assertEqual(b.observe(2000, 40, 40), "R")
                self.assertEqual(b.observe(2100, 50, 40), "P")
                self.assertIsNone(b.observe(2200, 45, 40))
                self.assertEqual([o.matched_op_id for o in b.observations], ["R", "P", None])
                b.confirm(4000, 40)
                self.assertEqual(self.drain(), [])

    def test_failure_and_conflict_stop(self):
        b = self.panel(send=Mock(side_effect=TimeoutError))
        self.assertEqual(self.h.apply_change(AUTO, running).error, "WRITE_FAILED")
        self.assertEqual(len(b.steps), 1)
        self.assertIsNone(b.observe(100, 45, 40))
        b = self.panel(send=lambda step: 35)
        self.assertEqual(self.h.apply_change(AUTO, running).error, "READBACK_MISMATCH")
        b.confirm(1500, 35)
        self.assertEqual(self.drain()[0].source, Source.UNKNOWN)
        self.assertEqual(len(b.steps), 1)


class DeviceTests(unittest.TestCase):
    def test_declared_is_unverified(self):
        inventory = Inventory(("camera",), (Panel("d", 40, (40, 45), True),))
        h = HardwareAdapter(probe=inventory.capabilities)
        self.assertIsNone(h.probe_devices().writable)
        self.assertEqual(h.probe_devices().displays, ("d",))
        self.assertIsNotNone(h.apply_change(AUTO, running).error)
        self.assertEqual(list(h.watch_brightness(running)), [])

    @patch("auto_brightness.hardware.probe.subprocess.CREATE_NO_WINDOW", 0, create=True)
    @patch("auto_brightness.hardware.probe.sys.platform", "win32")
    @patch("auto_brightness.hardware.probe.subprocess.run")
    def test_probe_parse_and_failure(self, run):
        run.return_value.stdout = (b'{"cameras":["c"],"panels":[{"key":"d","current":0,'
                                   b'"levels":[100,0],"declared":true}],"errors":[]}')
        self.assertEqual(probe_windows().panels, (Panel("d", 0, (0, 100), True),))
        run.side_effect = PermissionError
        self.assertEqual(probe_windows().errors, ("PROBE_FAILED",))

    def test_camera_single_session_release_and_fallback(self):
        profile = Profile("p", "d", "rgb", "ir")
        rgb = Frame(1, 1, "BGR8", bytes(3), 1)
        ir = Frame(1, 1, "GRAY8", bytes(1), 2)
        for mode, frames, calls in [
            (Mode.RGB, [(rgb,)], 1), (Mode.DUAL, [(rgb,), (ir,)], 2),
            (Mode.DUAL, [(rgb,), TimeoutError()], 2), (Mode.DUAL, [PermissionError()], 1),
            (Mode.DUAL, [(rgb, rgb)], 1),
        ]:
            read = Mock(side_effect=frames)
            closed = Mock()

            @contextmanager
            def session():
                try:
                    yield read
                finally:
                    closed()

            capture = CameraAdapter(session).capture(profile, mode)
            closed.assert_called_once()
            self.assertEqual(read.call_count, calls)
            if calls == 1 and mode == Mode.DUAL:
                self.assertIsNone(capture)
            else:
                self.assertEqual(capture.rgb, (rgb,))
                if isinstance(frames[-1], TimeoutError):
                    self.assertEqual(capture.reasons, ("IR_UNAVAILABLE",))
                    self.assertEqual(capture.ir, ())
                else:
                    self.assertEqual(capture.ir, (ir,) if mode == Mode.DUAL else ())
