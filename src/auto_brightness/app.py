"""Serialized control/learning loop. Callers provide a live (level, revision) snapshot."""
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from time import time_ns
from uuid import uuid4

from .contracts import (
    Adjustment, Feedback, Interval, Meter, Predictor, Reading, Result, Source, State, Update,
)
from .controller import BrightnessController
from .storage import SQLiteStore


class Session:
    def __init__(self, controller: BrightnessController, store: SQLiteStore,
                 meter: Meter, predictor: Predictor, snapshot: Callable[[], tuple[int | None, int]],
                 *, utc: Callable[[], int] = lambda: time_ns() // 1_000_000):
        self.control = controller
        self.profile = controller.profile
        self.store = store
        self.meter = meter
        self.predictor = predictor
        self.snapshot = snapshot
        self.utc = utc
        self.control.calibrated = store.load(self.profile) is not None
        self._last_event = -1
        self._preview_start = None

    def set_enabled(self, auto: bool, learning: bool) -> None:
        self.store.set_enabled(self.profile, auto, learning)
        self.control.invalidate_plan()

    def _measure(self) -> Reading | None:
        try:
            read = self.meter.measure_dual if self.profile.ir_key else self.meter.measure_rgb
            result = read(self.profile)
        except OSError:
            return None
        return result if result and result.profile == self.profile else None

    def begin(self) -> None:
        if self.control.calibrating:
            raise RuntimeError("Already calibrating")
        self._preview_start = self.snapshot()
        if self._preview_start[0] is None:
            raise RuntimeError("Display unavailable")
        self.control.begin_calibration()

    def save(self, label: Interval, *, reset: bool = False) -> Update:
        c = self.control
        if not c.calibrating or self._preview_start is None:
            raise RuntimeError("No calibration")
        key = uuid4().hex
        saved = False
        try:
            start, revision = self._preview_start
            before = self.snapshot()
            if before[0] is None or before[1] != revision:
                c.takeover()
                return Update(key, False, "CHANGED")
            reading = self._measure()
            if self.snapshot() != before or not c.calibrating:
                c.takeover()
                return Update(key, False, "CHANGED")
            if reading is None:
                return Update(key, False, "NO_READING")
            event = Adjustment(key, c.session_id, self.profile.display_key, reading.t_ms,
                               start, before[0], Source.CALIBRATION)
            update = self._commit(event, reading, label, before, reset)
            saved = update.inserted
            return update
        finally:
            if c.calibrating:
                c.end_calibration(saved=saved)
            self._preview_start = None

    def _commit(self, event: Adjustment, reading: Reading, label: Interval,
                expected: tuple[int, int], reset: bool = False) -> Update:
        model = self.store.load(self.profile)
        previous = self.predictor.predict(reading, *model) if model else None
        feedback = Feedback(event, reading, label, self.utc())
        if self.snapshot() != expected:
            self.control.takeover()
            return Update(event.event_id, False, "CHANGED")
        return self.store.record_feedback(feedback, previous, reset=reset)

    def handle(self, event: Adjustment, revision: int) -> Update:
        """Queue with the revision observed when this event was confirmed."""
        c = self.control
        key = event.event_id
        if (event.session_id != c.session_id or event.display_key != self.profile.display_key
                or event.source not in (Source.MANUAL, Source.CORRECTION,
                                        Source.SYSTEM, Source.UNKNOWN)):
            return Update(key, False, "IGNORED")
        if event.t_ms <= self._last_event or self.store.contains(key):
            return Update(key, False, "DUPLICATE_OR_STALE")
        self._last_event = event.t_ms
        was_calibrating = c.calibrating
        c.observe(event)
        if (was_calibrating or not c.calibrated or not self.store.settings(self.profile)[1]
                or event.source not in (Source.MANUAL, Source.CORRECTION)
                or event.before == event.after or event.stabilized_ms is None):
            return Update(key, False, "INELIGIBLE")
        before = self.snapshot()
        if before != (event.after, revision):
            return Update(key, False, "CHANGED")
        reading = self._measure()
        if self.snapshot() != before:
            return Update(key, False, "CHANGED")
        if reading is None or reading.t_ms < event.stabilized_ms:
            return Update(key, False, "NO_READING")
        c.observe(event, reading)
        return self._commit(event, reading, Interval(event.after, event.after), before)

    def infer(self, state: State) -> Result | None:
        """One independent sample. Feedback never calls this method."""
        c = self.control
        if (not c.calibrated or c.calibrating or not state.enabled or state.manual_hold
                or not self.store.settings(self.profile)[0] or not c.can_sample):
            c.invalidate_plan()
            return None
        before = self.snapshot()
        if before[0] is None:
            c.takeover()
            return None
        reading = self._measure()
        model = self.store.load(self.profile)
        pref = self.predictor.predict(reading, *model) if reading and model else None
        if self.snapshot() != before:
            c.takeover()
            return None
        return c.tick(before[0], reading, pref, state)

    def undo(self, event_id: str) -> bool:
        self.control.invalidate_plan()
        return self.store.revoke(self.profile, event_id)


class SessionWorker:
    """Factory, SQLite connection and UI work items all run on the same worker."""
    def __init__(self, factory: Callable[[], Session]):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="brightness")
        self._session = self._pool.submit(factory)

    def submit(self, job: Callable[[Session], object]) -> Future:
        def run():
            session = self._session.result()
            try:
                return job(session)
            except Exception:
                session.control.takeover()
                raise
        return self._pool.submit(run)

    def close(self) -> None:
        def finish():
            session = self._session.result()
            try:
                if session.control.calibrating:
                    session.control.end_calibration(saved=False)
            finally:
                session.store.close()
        try:
            self._pool.submit(finish).result()
        finally:
            self._pool.shutdown()
