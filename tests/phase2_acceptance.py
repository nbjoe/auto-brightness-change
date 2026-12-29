"""Run python -B tests/phase2_acceptance.py from the coordinating checkout."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
import auto_brightness.hardware as hardware
import auto_brightness.metering as metering

extra = []
for tree, package, module in (("hardware", hardware, "polling.py"),
                              ("learning", metering, "stability.py")):
    if not Path(package.__file__).with_name(module).exists():
        folder = root / tree / "src" / "auto_brightness" / package.__name__.split(".")[-1]
        if not (folder / module).exists():
            raise RuntimeError(f"Missing phase 2 worktree: {tree}")
        package.__path__.insert(0, str(folder))
        extra.append((root / tree / "tests", "test_hardware_windows.py" if tree == "hardware"
                      else "test_learning_stability.py"))

from auto_brightness.app import Session
from auto_brightness.contracts import Capture, Frame, Interval, Profile, Reading, Source
from auto_brightness.controller import BrightnessController
from auto_brightness.hardware.polling import BrightnessPoller
from auto_brightness.learning.attribution import Evidence
from auto_brightness.learning.curves import PersonalPredictor
from auto_brightness.metering.service import FrameMeter
from auto_brightness.metering.stability import estimate_scene_delta
from auto_brightness.storage import SQLiteStore


class Pipeline(unittest.TestCase):
    def run_case(self, manual):
        profile = Profile("p", "screen", "rgb", "ir")
        clock = iter([0, 100, 300, 1800])
        levels = iter([35, 39, 44, 44])
        poller = BrightnessPoller("session", "screen", clock=lambda: next(clock),
                                  read=lambda *_: next(levels),
                                  evidence=lambda *_: Evidence(manual=manual))
        delta = estimate_scene_delta([Reading(profile, t, .4) for t in range(5)])
        self.assertIsNotNone(delta)
        c = BrightnessController(poller, "session", profile, scene_delta=delta)
        poller.on_change = c.takeover
        camera = Mock()
        camera.capture.side_effect = [
            Capture(tuple(Frame(2, 2, "BGR8", bytes([value])*12, t+i) for i in range(3)))
            for t, value in [(1, 102), (1801, 153)]
        ]
        store = SQLiteStore(":memory:")
        self.addCleanup(store.close)
        session = Session(c, store, FrameMeter(camera), PersonalPredictor(dual=True),
                          lambda: (poller.current, poller.revision))
        poller.poll_once(lambda: False)
        session.begin()
        self.assertTrue(session.save(Interval(35, 35)).inserted)
        for _ in range(2):
            self.assertIsNone(poller.poll_once(lambda: False))
            self.assertTrue(c.manual_hold)
        event = poller.poll_once(lambda: False)
        self.assertEqual(event.source, Source.MANUAL if manual else Source.UNKNOWN)
        self.assertEqual(session.handle(event, poller.revision).inserted, manual)
        self.assertFalse(session.handle(event, poller.revision).inserted)
        self.assertEqual(camera.capture.call_count, 1 + int(manual))
        anchor, history = store.load(profile)
        self.assertEqual(len(history), int(manual))
        if manual:
            self.assertIsNone(history[0].reading.ir)
            self.assertAlmostEqual(store.previous(event.event_id).interval.lower, 50)
            self.assertAlmostEqual(session.predictor.predict(history[0].reading, anchor, history)
                                   .interval.lower, 47)
        self.assertEqual(poller.current, 44)

    def test_confirmed_manual(self):
        self.run_case(True)

    def test_unattributed_changes_never_train(self):
        self.run_case(False)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Pipeline)
    for path, pattern in [(root / "tests", "test*.py"), *extra]:
        suite.addTests(unittest.TestLoader().discover(str(path), pattern=pattern))
    raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
