import sqlite3
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from auto_brightness.app import Session, SessionWorker
from auto_brightness.contracts import Adjustment, Interval, Profile, Reading, Source, State
from auto_brightness.controller import BrightnessController
from auto_brightness.hardware.display import HardwareAdapter, SimulatedDisplay
from auto_brightness.learning.curves import PersonalPredictor
from auto_brightness.storage import SQLiteStore


class SessionTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "偏好.sqlite3"
        self.profile = Profile("p", "d", "rgb", "ir")
        self.b = SimulatedDisplay("s", "d", 35, tuple(range(101)))
        self.state = State(Interval(5, 95), self.b.levels, enabled=True)
        self.meter = Mock()
        self.meter.measure_dual.return_value = Reading(self.profile, 1, .4)
        self.event = Adjustment("m", "s", "d", 100, 35, 44, Source.MANUAL,
                                first_observed_ms=80, stabilized_ms=1600)
        self.open()

    def open(self):
        self.store = SQLiteStore(self.path)
        self.addCleanup(self.store.close)
        self.c = BrightnessController(HardwareAdapter(self.b), "s", self.profile)
        self.app = Session(self.c, self.store, self.meter, PersonalPredictor(),
                           lambda: (self.b.current, self.b.revision))

    def calibrate(self):
        self.app.begin()
        self.assertTrue(self.app.save(Interval(35, 35)).inserted)
        self.b.current = 44
        self.meter.measure_dual.return_value = Reading(self.profile, 1700, .6)

    def test_restart_prediction_and_undo(self):
        self.calibrate()
        saved = self.app.handle(self.event, 0)
        self.assertTrue(saved.inserted)
        self.assertFalse(self.app.handle(self.event, 0).inserted)
        self.assertEqual(self.store.previous("m").interval.lower, 50)
        self.assertTrue(self.c.manual_hold)
        self.assertFalse(self.b.steps)
        self.store.close()
        self.open()
        self.assertTrue(self.c.calibrated)
        self.assertFalse(self.app.handle(self.event, 0).inserted)
        self.assertEqual(self.meter.measure_dual.call_count, 2)
        anchor, history = self.store.load(self.profile)
        self.assertEqual(history[0].event, self.event)
        read = history[0].reading
        self.assertEqual(PersonalPredictor().predict(read, anchor, history).interval.lower, 47)
        self.assertFalse(self.app.undo(anchor.event.event_id))
        self.assertTrue(self.app.undo("m"))
        self.assertFalse(self.app.undo("m"))
        self.assertEqual(PersonalPredictor().predict(read, *self.store.load(self.profile)).interval.lower, 50)

    def test_atomic_failure_restores_preview(self):
        self.store.db.execute("""CREATE TRIGGER fail BEFORE INSERT ON samples BEGIN
                              SELECT RAISE(ABORT,'test'); END""")
        self.app.begin()
        self.c.preview(35, 50, self.state)
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.save(Interval(48, 52))
        self.assertEqual(self.b.current, 35)
        self.assertFalse(self.c.calibrated)
        self.assertIsNone(self.store.load(self.profile))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM feedback").fetchone()[0], 0)

    def test_prediction_failure_rolls_back_all_rows(self):
        self.calibrate()
        self.store.db.execute("""CREATE TRIGGER fail BEFORE INSERT ON predictions BEGIN
                              SELECT RAISE(ABORT,'test'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.handle(self.event, 0)
        for table in ("samples", "feedback"):
            self.assertEqual(self.store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)

    def test_changed_away_and_back(self):
        self.calibrate()
        def stale(p):
            self.b.revision += 2
            return Reading(p, 1800, .5)
        self.meter.measure_dual.side_effect = stale
        self.assertEqual(self.app.handle(self.event, 0).reason, "CHANGED")
        self.assertFalse(self.store.contains("m"))
        self.assertFalse(self.app.handle(self.event, 0).inserted)
        self.assertEqual(self.meter.measure_dual.call_count, 2)

    def test_no_capture_on_invalid_sources(self):
        self.calibrate()
        for i, source in enumerate((Source.UNKNOWN, Source.SYSTEM, Source.AUTO, Source.PREVIEW)):
            e = replace(self.event, event_id=str(i), t_ms=100+i, source=source)
            self.assertFalse(self.app.handle(e, 0).inserted)
        self.meter.measure_dual.assert_called_once()
        self.assertTrue(self.c.manual_hold)

    def test_no_second_attempt_on_failure(self):
        self.calibrate()
        self.meter.measure_dual.side_effect = TimeoutError
        self.assertEqual(self.app.handle(self.event, 0).reason, "NO_READING")
        self.app.handle(self.event, 0)
        self.app.infer(self.state)
        self.assertEqual(self.meter.measure_dual.call_count, 2)
        self.meter.measure_rgb.assert_not_called()

    def test_settings_and_profile_isolation(self):
        self.app.infer(self.state)
        self.meter.measure_dual.assert_not_called()
        self.calibrate()
        self.app.set_enabled(False, False)
        self.app.infer(self.state)
        self.app.handle(self.event, 0)
        self.meter.measure_dual.assert_called_once()
        self.store.close()
        self.open()
        self.assertEqual(self.store.settings(self.profile), (False, False))
        self.assertIsNone(self.store.load(replace(self.profile, rgb_key="other")))
        self.assertIsNotNone(self.store.load(replace(self.profile, ir_key="other")))

    def test_reset_is_a_new_generation(self):
        self.calibrate()
        self.app.handle(self.event, 0)
        self.app.begin()
        self.app.save(Interval(38, 45))
        self.assertEqual(len(self.store.load(self.profile)[1]), 2)
        self.app.begin()
        self.app.save(Interval(40, 46), reset=True)
        anchor, history = self.store.load(self.profile)
        self.assertEqual((anchor.label, history), (Interval(40, 46), []))

    def test_inference_reads_current_history(self):
        self.calibrate()
        self.app.handle(self.event, 0)
        self.c.resume()
        self.meter.measure_dual.side_effect = [Reading(self.profile, t, .6) for t in (1900, 2000)]
        self.assertIsNone(self.app.infer(self.state))
        self.assertEqual(self.app.infer(self.state).reached, 47)

    def test_unrecognized_database_not_overwritten(self):
        self.store.close()
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA user_version=99")
        db.close()
        with self.assertRaises(ValueError):
            SQLiteStore(self.path)

    def test_serial_worker_owns_connection(self):
        worker = SessionWorker(lambda: Session(self.c, SQLiteStore(":memory:"), self.meter,
                                                PersonalPredictor(), lambda: (35, 0)))
        try:
            worker.submit(lambda app: app.begin()).result()
            saved = worker.submit(lambda app: app.save(Interval(35, 35)))
            loaded = worker.submit(lambda app: app.store.load(self.profile))
            self.assertTrue(saved.result().inserted)
            self.assertEqual(loaded.result()[0].event.event_id, saved.result().event_id)
        finally:
            worker.close()
