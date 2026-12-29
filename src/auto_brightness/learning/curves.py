"""Stateless v1 replay. All tuning values are experimental, not fitted weights."""
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import replace
from math import exp, fsum, isfinite
from typing import Final
from uuid import uuid4

from ..contracts import Feedback, Interval, Mode, Preference, Reading, Source

DEFAULT_CURVE: Final = ((0., 5), (.1, 15), (.25, 30), (.4, 45),
                        (.6, 60), (.8, 80), (1., 100))


def default_value(rgb: float) -> float:
    if not 0 <= rgb <= 1:
        raise ValueError("Invalid RGB")
    for (x, y), (right, end) in zip(DEFAULT_CURVE, DEFAULT_CURVE[1:]):
        if rgb <= right:
            return y + (end-y) * ((rgb-x)/(right-x))
    raise AssertionError("Incomplete curve")


def _compatible(a: Reading, b: Reading) -> bool:
    return a.profile == b.profile or replace(a.profile, ir_key=b.profile.ir_key) == b.profile


def _equal_weight(sample: Feedback) -> float:
    return 1.


def _smoothstep(value: float) -> float:
    x = max(0., min(1., value))
    return x*x*(3 - 2*x)


class PersonalPredictor:
    """Pass active history only. Enable dual explicitly for paired experiments."""

    def __init__(self, *, hr: float = .1, hi: float = .1, prior: float = 1.,
                 reliability: Callable[[Feedback], float] = _equal_weight,
                 dual: bool = False, min_dual_mass: float = 1.,
                 session_cap: float = 1., conflict_sd: float = 20.,
                 max_rgb_step: float = 1.75):
        for value in (hr, hi, prior, min_dual_mass, session_cap, conflict_sd, max_rgb_step):
            if not isfinite(value) or value <= 0:
                raise ValueError("Expected finite positive experimental parameters")
        self.hr, self.hi, self.prior = hr, hi, prior
        self.reliability = reliability
        self.dual = dual
        self.min_dual_mass = min_dual_mass
        self.session_cap = session_cap
        self.conflict_sd = conflict_sd
        self.max_rgb_step = max_rgb_step

    def predict(self, reading: Reading, anchor: Feedback,
                history: Sequence[Feedback]) -> Preference | None:
        if (anchor.event.source != Source.CALIBRATION
                or not _compatible(reading, anchor.reading)
                or reading.profile.curve_version != "v1"
                or reading.profile.feature_version != "v1"):
            return None
        seen = {anchor.event.event_id}
        samples = []
        for sample in sorted(history, key=lambda s: s.utc_ms):
            if (sample.event.event_id in seen or sample.utc_ms < anchor.utc_ms
                    or not _compatible(reading, sample.reading)):
                continue
            seen.add(sample.event.event_id)
            weight = self.reliability(sample)
            if not 0 <= weight <= 1:
                raise ValueError("Reliability must be in [0,1]")
            if weight:
                samples.append((sample, weight))

        result = self._route(reading, anchor, samples)
        if result is None or not samples:
            return result

        # Probe the actual routed curve on the UI grid scale, holding IR fixed.
        flags = set()
        for direction in (-1, 1):
            x = min(1., max(0., reading.rgb + direction*.01))
            if abs(x - reading.rgb) < 1e-9:
                continue
            neighbor = self._route(replace(reading, rgb=x), anchor, samples)
            if neighbor is None:
                continue
            for side in ("lower", "upper"):
                delta = getattr(neighbor.interval, side) - getattr(result.interval, side)
                step = .01 * delta / (x - reading.rgb)
                if step < -1e-8:
                    flags.add("RGB_LOCAL_REVERSAL")
                if abs(step) > self.max_rgb_step:
                    flags.add("RGB_STEEP_STEP")
        return replace(result, reasons=result.reasons + tuple(sorted(flags)))

    def _route(self, reading: Reading, anchor: Feedback,
               samples: list[tuple[Feedback, float]]) -> Preference | None:
        reasons = reading.reasons
        paired = None
        if reading.ir is not None and self.dual:
            paired = self._estimate(reading, anchor, samples, Mode.DUAL, reasons)
            if paired is not None and paired[1] == 1:
                return paired[0]
            if paired is None:
                reasons += ("DUAL_INSUFFICIENT_OR_CONFLICT",)
        elif reading.ir is not None:
            reasons += ("DUAL_DISABLED",)
        single = self._estimate(reading, anchor, samples, Mode.RGB, reasons)
        if single is None:
            return None
        a = single[0]
        if paired is None:
            return a
        b, alpha = paired

        def blend(left: float, right: float) -> float:
            return (1-alpha)*left + alpha*right

        interval = Interval(blend(a.interval.lower, b.interval.lower),
                            blend(a.interval.upper, b.interval.upper))
        return replace(b, interval=interval, confidence=blend(a.confidence, b.confidence),
                       reasons=b.reasons + ("DUAL_BLENDED",))

    def _estimate(self, reading: Reading, anchor: Feedback,
                  samples: list[tuple[Feedback, float]], mode: Mode,
                  reasons: tuple[str, ...]) -> tuple[Preference, float] | None:
        # Fit offsets from D, algebraically equivalent to correcting both
        # anchor endpoints. Convex averaging preserves endpoint ordering.
        rows = []
        totals = defaultdict(float)
        for sample, reliability in samples:
            other = sample.reading
            dr = (reading.rgb - other.rgb) / self.hr
            distance = dr * dr
            if mode == Mode.DUAL:
                if other.ir is None or other.profile.ir_key != reading.profile.ir_key:
                    continue
                assert reading.ir is not None
                di = (reading.ir - other.ir) / self.hi
                distance += di * di
            w = reliability * exp(-.5 * distance)
            if w:
                session = sample.event.session_id
                totals[session] += w
                base = default_value(other.rgb)
                rows.append((session, w, sample.label.lower-base, sample.label.upper-base))

        local = [(w * min(1., self.session_cap/totals[s]), lo, hi)
                 for s, w, lo, hi in rows]
        mass = fsum(w for w, _, _ in local)
        # Full B at the old threshold, smoothly approach A below 10% coverage.
        alpha = _smoothstep((mass / self.min_dual_mass - .1) / .9)
        if mode == Mode.DUAL and not alpha:
            return None
        support = 0.
        if mass:
            normalized = [(w/mass, (lo+hi)/2) for w, lo, hi in local]
            mean = fsum(p*x for p, x in normalized)
            deviation = fsum(p*(x-mean)**2 for p, x in normalized)**.5
            if deviation > self.conflict_sd:
                return None
            if mode == Mode.DUAL:
                alpha *= _smoothstep(1 - deviation/self.conflict_sd)
                if not alpha:
                    return None
            effective = 1 / fsum(p*p for p, _ in normalized)
            support = min(mass, effective, len(totals)) / (1 + deviation/self.conflict_sd)
        else:
            reasons += ("ANCHOR_ONLY",)

        origin = default_value(anchor.reading.rgb)
        base = default_value(reading.rgb)
        denominator = self.prior + mass

        def endpoint(label: float, index: int) -> float:
            offset = (self.prior/denominator)*(label-origin)
            offset += fsum((row[0]/denominator)*row[index] for row in local)
            return min(100., max(0., base + offset))

        interval = Interval(endpoint(anchor.label.lower, 1), endpoint(anchor.label.upper, 2))
        confidence = reading.quality * (anchor.reading.quality + support) / (2 + support)
        return Preference(uuid4().hex, mode, interval, confidence, reasons), alpha
