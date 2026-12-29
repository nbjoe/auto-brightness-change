"""Shared v1 contracts. No hardware imports, background tasks or implicit I/O."""
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from typing import Protocol

SCHEMA_VERSION = 1


class Mode(StrEnum):
    RGB = "A"
    DUAL = "B"


class Source(StrEnum):
    AUTO = "APP_AUTO"
    PREVIEW = "APP_PREVIEW"
    RESTORE = "APP_RESTORE"
    TEST = "APP_TEST"
    CALIBRATION = "USER_CALIBRATION"
    MANUAL = "USER_MANUAL"
    CORRECTION = "USER_CORRECTION"
    SYSTEM = "SYSTEM"
    UNKNOWN = "UNKNOWN"


def _bounded(value: float, limit: int = 100) -> None:
    if isinstance(value, bool) or not isfinite(value) or not 0 <= value <= limit:
        raise ValueError(f"Expected finite value in [0, {limit}]")


@dataclass(frozen=True, slots=True)
class Interval:
    lower: float
    upper: float

    def __post_init__(self):
        _bounded(self.lower)
        _bounded(self.upper)
        if self.lower > self.upper:
            raise ValueError("Reversed interval")


@dataclass(frozen=True, slots=True)
class Profile:
    profile_id: str
    display_key: str
    rgb_key: str
    ir_key: str | None = None
    feature_version: str = "v1"
    curve_version: str = "v1"


@dataclass(frozen=True, slots=True)
class Capabilities:
    displays: tuple[str, ...]
    cameras: tuple[str, ...]
    writable: bool | None = None


@dataclass(frozen=True, slots=True)
class Reading:
    profile: Profile
    t_ms: int
    rgb: float
    ir: float | None = None
    quality: float = 1.0
    skew_ms: int | None = None
    reasons: tuple[str, ...] = ()

    def __post_init__(self):
        _bounded(self.rgb, 1)
        _bounded(self.quality, 1)
        if self.t_ms < 0 or self.quality == 0:
            raise ValueError("Invalid reading")
        if self.ir is not None:
            _bounded(self.ir, 1)
            if not self.profile.ir_key or self.skew_ms is None or self.skew_ms < 0:
                raise ValueError("Paired IR needs a device and absolute skew")
        elif self.skew_ms is not None:
            raise ValueError("No IR pair")

    @property
    def mode(self) -> Mode:
        return Mode.RGB if self.ir is None else Mode.DUAL


def _check_times(*times: int | None) -> None:
    known = [t for t in times if t is not None]
    if any(type(t) is not int or t < 0 for t in known) or known != sorted(known):
        raise ValueError("Invalid monotonic timestamps")


@dataclass(frozen=True, slots=True)
class Adjustment:
    event_id: str
    session_id: str
    display_key: str
    t_ms: int
    before: float
    after: float
    source: Source
    reasons: tuple[str, ...] = ()
    parent_prediction_id: str | None = None
    first_observed_ms: int | None = None
    stabilized_ms: int | None = None

    def __post_init__(self):
        _bounded(self.before)
        _bounded(self.after)
        _check_times(self.first_observed_ms, self.t_ms, self.stabilized_ms)
        if not all((self.event_id, self.session_id, self.display_key)) or self.t_ms is None:
            raise ValueError("Missing event identity or invalid time")
        if not isinstance(self.source, Source):
            raise ValueError("Use Source enum")
        if self.source == Source.CORRECTION and not self.parent_prediction_id:
            raise ValueError("Correction needs a prediction")


@dataclass(frozen=True, slots=True)
class Feedback:
    event: Adjustment
    reading: Reading
    label: Interval
    utc_ms: int

    def __post_init__(self):
        e = self.event
        if e.display_key != self.reading.profile.display_key or self.utc_ms < 0:
            raise ValueError("Incompatible feedback")
        if e.source == Source.CALIBRATION:
            return
        if e.source not in (Source.MANUAL, Source.CORRECTION):
            raise ValueError("Not a user label")
        if e.before == e.after or self.label != Interval(e.after, e.after):
            raise ValueError("Passive feedback must match the final changed setting")


@dataclass(frozen=True, slots=True)
class Preference:
    prediction_id: str
    mode: Mode
    interval: Interval
    confidence: float
    reasons: tuple[str, ...] = ()

    def __post_init__(self):
        _bounded(self.confidence, 1)
        if not self.prediction_id or not isinstance(self.mode, Mode):
            raise ValueError("Invalid prediction")


@dataclass(frozen=True, slots=True)
class State:
    safe: Interval
    levels: tuple[int, ...]
    enabled: bool = False
    manual_hold: bool = False


@dataclass(frozen=True, slots=True)
class Action:
    op_id: str
    display_key: str
    purpose: Source
    target: int
    prediction_id: str | None = None

    def __post_init__(self):
        _bounded(self.target)
        if not self.op_id or not self.display_key or type(self.target) is not int:
            raise ValueError("Invalid hardware command")
        if not isinstance(self.purpose, Source) or self.purpose not in (
            Source.AUTO, Source.RESTORE, Source.PREVIEW, Source.TEST
        ):
            raise ValueError("Invalid write origin")
        if self.purpose == Source.AUTO and not self.prediction_id:
            raise ValueError("Missing prediction")


@dataclass(frozen=True, slots=True)
class Result:
    op_id: str
    reached: int | None
    cancelled: bool
    error: str | None = None
    first_applied_ms: int | None = None
    last_applied_ms: int | None = None

    def __post_init__(self):
        _check_times(self.first_applied_ms, self.last_applied_ms)


@dataclass(frozen=True, slots=True)
class Update:
    event_id: str
    inserted: bool
    reason: str


class Hardware(Protocol):
    def probe_devices(self) -> Capabilities: ...
    def watch_brightness(self, cancel: Callable[[], bool]) -> Iterator[Adjustment]: ...
    def apply_change(self, action: Action, cancel: Callable[[], bool]) -> Result: ...


class PreviewHardware(Hardware, Protocol):
    def finish_preview(self, display_key: str) -> None: ...


class Meter(Protocol):
    def measure_rgb(self, profile: Profile) -> Reading | None: ...
    def measure_dual(self, profile: Profile) -> Reading | None: ...


class Predictor(Protocol):
    def predict(self, reading: Reading, anchor: Feedback,
                history: Sequence[Feedback]) -> Preference | None: ...


class Controller(Protocol):
    def plan_change(self, display_key: str, current: int,
                    preference: Preference | None, state: State) -> Action | None: ...


class Store(Protocol):
    def record_feedback(self, event: Feedback, previous: Preference | None) -> Update: ...


class UIActions(Protocol):
    def preview(self, percent: int) -> None: ...
    def save_calibration(self, label: Interval, reset: bool = False) -> None: ...
    def cancel_preview(self) -> None: ...
    def set_enabled(self, auto: bool, learning: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class Frame:
    """Packed BGR8, GRAY8 or little-endian GRAY16; never persisted."""
    width: int
    height: int
    format: str
    data: bytes
    t_ms: int
    valid_bits: int = 8

    def __post_init__(self):
        stride = {"BGR8": 3, "GRAY8": 1, "GRAY16": 2}.get(self.format)
        if not stride or min(self.width, self.height) < 1 or self.t_ms < 0:
            raise ValueError("Invalid frame layout")
        if not isinstance(self.data, bytes) or len(self.data) != self.width*self.height*stride:
            raise ValueError("Invalid frame length")
        if self.format == "GRAY16":
            if not 9 <= self.valid_bits <= 16:
                raise ValueError("Invalid IR precision")
        elif self.valid_bits != 8:
            raise ValueError("Expected 8 bits")


@dataclass(frozen=True, slots=True)
class Capture:
    rgb: tuple[Frame, ...]
    ir: tuple[Frame, ...] = ()
    reasons: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.rgb or any(f.format != "BGR8" for f in self.rgb):
            raise ValueError("BGR input required")
        if any(f.format == "BGR8" for f in self.ir):
            raise ValueError("Expected grayscale IR")


class Camera(Protocol):
    def capture(self, profile: Profile, mode: Mode) -> Capture | None: ...


@dataclass(frozen=True, slots=True)
class ViewState:
    current: int
    preference: Preference | None
    calibrated: bool
    auto: bool
    learning: bool
    status: str
    default_curve: tuple[float, ...] = ()
    personal_curve: tuple[float, ...] = ()
