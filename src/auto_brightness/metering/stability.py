"""Numeric replay of repeated FrameMeter readings in one static session.

The caller verifies fixed exposure/gain and a stationary scene before sampling.
Supply consecutive independent captures, not the individual frames in a burst.
Restart after a failed RGB capture. Reading has no exposure or session metadata.
All thresholds are experimental normalized feature units, not lux or screen %.
"""
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

from ..contracts import Reading


# Five bursts allow disjoint early/late pairs and a robust center. FrameMeter
# quality is 1 - within-burst range (worst channel when paired).
MIN_BURSTS = 5
MIN_QUALITY = .95
MAX_RANGE = .04
MAX_DRIFT = .015
MIN_DELTA = 3 / 255  # leave a few 8-bit levels even with identical captures


@dataclass(frozen=True, slots=True)
class NoiseStats:
    count: int
    center: float
    sigma_mad: float
    span: float
    drift: float
    outliers: int


@dataclass(frozen=True, slots=True)
class Stability:
    rgb: NoiseStats | None
    ir: NoiseStats | None
    scene_delta: float | None
    reasons: tuple[str, ...]


def _noise(values: list[float]) -> NoiseStats | None:
    if not values:
        return None
    center = median(values)
    residuals = [abs(x-center) for x in values]
    sigma = 1.4826 * median(residuals)
    half = max(1, len(values)//2)
    drift = abs(median(values[:half]) - median(values[-half:]))
    # Avoid flagging quantization noise when the median deviation is zero.
    outliers = sum(d > max(MIN_DELTA, 4*sigma) for d in residuals)
    return NoiseStats(len(values), center, sigma, max(values)-min(values), drift, outliers)


def assess_stability(readings: Sequence[Reading]) -> Stability:
    """Report repeatability. IR statistics cover valid pairs only, including zero.

    IR loss does not invalidate a good RGB reference. The controller compares
    two RGB readings, so allow the observed full range plus one code, or three
    robust standard deviations of an independent difference, whichever is larger.
    """
    if not readings:
        return Stability(None, None, None, ("INSUFFICIENT_READINGS",))
    if any(r.profile != readings[0].profile for r in readings):
        return Stability(None, None, None, ("MIXED_PROFILE",))
    if any(a.t_ms >= b.t_ms for a, b in zip(readings, readings[1:])):
        return Stability(None, None, None, ("INVALID_TIME_ORDER",))

    rgb = _noise([r.rgb for r in readings])
    assert rgb is not None
    ir = _noise([r.ir for r in readings if r.ir is not None])
    reasons = []
    if rgb.count < MIN_BURSTS:
        reasons.append("INSUFFICIENT_READINGS")
    if any(r.quality < MIN_QUALITY for r in readings):
        reasons.append("LOW_QUALITY")
    if any(r.rgb in (0, 1) for r in readings):
        reasons.append("RGB_CLIPPED")
    # Fail closed on unknown capture warnings. Pairing failures affect IR only.
    if any(code != "PAIR_SKEW" and not code.startswith("IR_")
           for r in readings for code in r.reasons):
        reasons.append("CAPTURE_WARNING")
    if rgb.span > MAX_RANGE:
        reasons.append("RGB_SPREAD")
    if rgb.drift > MAX_DRIFT:
        reasons.append("RGB_DRIFT")
    if rgb.outliers:
        reasons.append("RGB_OUTLIER")
    if reasons:
        return Stability(rgb, ir, None, tuple(reasons))
    delta = max(MIN_DELTA, rgb.span + 1/255, 3 * 2**.5 * rgb.sigma_mad)
    return Stability(rgb, ir, delta, ())


def estimate_scene_delta(readings: Sequence[Reading]) -> float | None:
    """Candidate BrightnessController.scene_delta; None keeps explicit resume."""
    return assess_stability(readings).scene_delta
