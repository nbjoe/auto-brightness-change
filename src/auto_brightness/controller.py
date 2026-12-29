"""Serial control of one display session. No camera, timer or OS I/O on import."""
from uuid import uuid4

from .contracts import (
    Action, Adjustment, Mode, Preference, PreviewHardware, Profile, Reading,
    Result, Source, State,
)


class BrightnessController:
    def __init__(self, hardware: PreviewHardware, session_id: str, profile: Profile,
                 *, calibrated: bool = False, scene_delta: float | None = None):
        if not session_id or not profile.display_key:
            raise ValueError("Missing session or display")
        if scene_delta is not None and not 0 < scene_delta <= 1:
            raise ValueError("Expected a measured RGB threshold in (0, 1]")
        self.hardware = hardware
        self.session_id = session_id
        self.profile = profile
        self.calibrated = calibrated
        self.scene_delta = scene_delta
        self.manual_hold = False
        self.calibrating = False
        self._original: int | None = None
        self._reference: Reading | None = None
        self._direction = 0
        self._candidate: tuple[int, int, Mode] | None = None
        self._last_ms = -1
        self._revision = 0
        self._busy = False

    def _invalidate(self) -> None:
        self._revision += 1
        self._candidate = None
        self._direction = 0

    @property
    def can_sample(self) -> bool:
        return not self.manual_hold or (self._reference is not None and self.scene_delta is not None)

    def invalidate_plan(self) -> None:
        """Discard a pending prediction without releasing a manual hold."""
        self._invalidate()

    def takeover(self) -> None:
        """Stop immediately, even before a pending external change settles."""
        self._invalidate()
        self.manual_hold = True
        self._reference = None
        if self.calibrating:
            self._finish()

    def observe(self, event: Adjustment, reference: Reading | None = None) -> None:
        if (event.session_id != self.session_id or event.display_key != self.profile.display_key
                or event.source not in (Source.MANUAL, Source.CORRECTION,
                                        Source.UNKNOWN, Source.SYSTEM)):
            return
        self.takeover()
        confirmed = event.stabilized_ms if event.stabilized_ms is not None else event.t_ms
        self._last_ms = max(self._last_ms, confirmed)
        if (event.source in (Source.MANUAL, Source.CORRECTION) and reference
                and reference.profile == self.profile and reference.t_ms >= self._last_ms):
            self._reference = reference
            self._last_ms = reference.t_ms

    def resume(self) -> None:
        self._invalidate()
        self.manual_hold = False
        self._reference = None

    def _check_scene(self, reading: Reading) -> None:
        if self._reference is None or self.scene_delta is None:
            return
        delta = reading.rgb - self._reference.rgb
        direction = 0 if abs(delta) < self.scene_delta else (1 if delta > 0 else -1)
        if direction and direction == self._direction:
            self.resume()
        else:
            self._direction = direction

    def plan_change(self, display_key: str, current: int,
                    preference: Preference | None, state: State) -> Action | None:
        """One candidate only. Use tick to confirm and execute."""
        if (self._busy or self.calibrating or self.manual_hold or not self.calibrated
                or display_key != self.profile.display_key or not state.enabled
                or state.manual_hold or preference is None or not preference.confidence
                or {"RGB_LOCAL_REVERSAL", "RGB_STEEP_STEP"}.intersection(preference.reasons)
                or type(current) is not int or current not in state.levels):
            return None
        low = max(state.safe.lower, preference.interval.lower)
        high = min(state.safe.upper, preference.interval.upper)
        if low > high:
            return None
        levels = [v for v in state.levels if type(v) is int and low <= v <= high]
        if not levels:
            # Fractional model outputs rarely coincide with physical steps.
            if preference.interval.lower != preference.interval.upper:
                return None
            levels = [v for v in state.levels if type(v) is int
                      and state.safe.lower <= v <= state.safe.upper]
            if not levels:
                return None
            target = min(levels, key=lambda v: (abs(v-low), abs(v-current)))
            if abs(target-low) > 2.5:
                return None
        else:
            target = min(levels, key=lambda v: abs(v-current))
        if target == current or (state.safe.lower <= current <= state.safe.upper
                                 and abs(target-current) <= 2):
            return None
        return Action(uuid4().hex, display_key, Source.AUTO, target, preference.prediction_id)

    def _write(self, action: Action) -> Result:
        revision = self._revision
        self._busy = True
        try:
            result = self.hardware.apply_change(action, lambda: revision != self._revision)
            if (result.cancelled or result.error or result.reached != action.target
                    or result.op_id != action.op_id):
                self.takeover()
            return result
        except Exception:
            self.takeover()
            raise
        finally:
            self._busy = False

    def tick(self, current: int, reading: Reading | None,
             preference: Preference | None, state: State) -> Result | None:
        """Two independent agreeing predictions are required for every auto write."""
        if (self._busy or self.calibrating or not self.calibrated or not state.enabled
                or state.manual_hold or reading is None or reading.profile != self.profile
                or type(reading.t_ms) is not int or reading.t_ms <= self._last_ms
                or preference is None or not preference.confidence
                or (reading.ir is None and preference.mode == Mode.DUAL)):
            self._invalidate()
            return None
        self._last_ms = reading.t_ms
        if self.manual_hold:
            self._check_scene(reading)
        action = self.plan_change(self.profile.display_key, current, preference, state)
        if action is None:
            self._candidate = None
            return None
        key = current, action.target, preference.mode
        if self._candidate != key:
            self._candidate = key
            return None
        self._candidate = None
        return self._write(action)

    def begin_calibration(self) -> None:
        self._invalidate()
        self.calibrating = True

    def preview(self, current: int, target: int, state: State) -> Result | None:
        if (not self.calibrating or self._busy or current == target
                or current not in state.levels or target not in state.levels
                or not state.safe.lower <= target <= state.safe.upper):
            return None
        if self._original is None:
            self._original = current
        return self._write(Action(uuid4().hex, self.profile.display_key, Source.PREVIEW, target))

    def _finish(self) -> None:
        self.hardware.finish_preview(self.profile.display_key)
        self._original = None
        self.calibrating = False
        self._invalidate()

    def end_calibration(self, *, saved: bool) -> Result | None:
        """saved=True only after the caller has committed a valid anchor."""
        if not self.calibrating or self._busy:
            raise RuntimeError("No idle calibration to finish")
        try:
            if saved:
                self.calibrated = True
            elif self._original is not None:
                return self._write(Action(uuid4().hex, self.profile.display_key,
                                          Source.RESTORE, self._original))
        finally:
            if self.calibrating:
                self._finish()
        return None
