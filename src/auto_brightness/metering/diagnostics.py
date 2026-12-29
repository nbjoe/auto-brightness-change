"""Offline WinRT diagnose() summaries only, never training or control data.

Use consecutive independent calls in a static scene. NV12 means are raw Y/255,
not the metered BGR feature. Times are compared only inside each acquisition.
"""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median

from .service import _pairs
from .stability import MAX_DRIFT, MAX_RANGE, MIN_BURSTS, NoiseStats, _noise


@dataclass(frozen=True, slots=True)
class DiagnosticQuality:
    attempts: int
    rgb: NoiseStats | None
    ir: NoiseStats | None
    paired_frames: int
    median_skew_ms: float | None
    max_skew_ms: int | None
    near_black_bursts: int
    reasons: tuple[str, ...]


def _stream(frames, fmt):
    selected = [f for f in frames if f["format"] == fmt]
    if len(selected) != 3:
        raise ValueError
    times = [f["ms"] for f in selected]
    values = [f["mean"] for f in selected]
    if (any(type(t) is not int or t < 0 for t in times)
            or any(a >= b for a, b in zip(times, times[1:]))
            or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in values)):
        raise ValueError
    return times, values


def assess_diagnostics(reports: Sequence[Mapping]) -> DiagnosticQuality:
    """Summarize raw burst medians. Near black means <=3 L8 codes experimentally.

    Unknown gain still permits descriptive statistics. Mixed configurations
    suppress pooled statistics for the affected channels. No scene_delta.
    """
    rgb, ir, skews = [], [], []
    flags = set()
    profiles, sensors = set(), set()
    for report in reports:
        if report.get("fixed_gain") is not True or type(report.get("gain")) is not int:
            flags.add("GAIN_UNKNOWN")
        if report.get("manual") is not True or type(report.get("exposure")) not in (int, float):
            flags.add("EXPOSURE_UNKNOWN")
        if report.get("released") is not True or report.get("restored") is not True:
            flags.add("CLEANUP_UNVERIFIED")
        try:
            frames = report["frames"]
            if report.get("error") or not report.get("rgb_key"):
                raise ValueError
            times, values = _stream(frames, "NV12")
            profiles.add((report["rgb_key"], report.get("exposure"), report.get("gain")))
        except (KeyError, ValueError, TypeError):
            flags.add("INVALID_RGB_REPORT")
            continue
        rgb.append(median(values))
        if max(values)-min(values) > .05:
            flags.add("RGB_BURST_UNSTABLE")
        if not report.get("ir_key"):
            flags.add("IR_UNAVAILABLE")
            continue
        try:
            stamps, levels = _stream(frames, "L8")
            sensors.add(report["ir_key"])
        except (KeyError, ValueError, TypeError):
            flags.add("INVALID_IR_REPORT")
            continue
        pairs = _pairs(times, stamps, 500)
        if not pairs:
            flags.add("PAIR_SKEW")
            continue
        skews.extend(abs(times[i]-stamps[j]) for i, j in pairs)
        ir.append(median(levels[j] for _, j in pairs))
        if max(levels)-min(levels) > .05:
            flags.add("IR_BURST_UNSTABLE")

    if len(profiles) > 1:
        flags.add("MIXED_PROFILE")
        rgb, ir, skews = [], [], []
    if len(sensors) > 1:
        flags.add("MIXED_IR_PROFILE")
        ir, skews = [], []
    dark = sum(x <= 3/255 for x in ir)
    if dark:
        flags.add("IR_NEAR_BLACK")
    rgb_stats, ir_stats = _noise(rgb), _noise(ir)
    for name, stats in (("RGB", rgb_stats), ("IR", ir_stats)):
        if not stats or stats.count < MIN_BURSTS:
            flags.add(name + "_INSUFFICIENT")
        if stats and (stats.span > MAX_RANGE or stats.drift > MAX_DRIFT or stats.outliers):
            flags.add(name + "_VARIABLE")
    return DiagnosticQuality(len(reports), rgb_stats, ir_stats, len(skews),
                             median(skews) if skews else None, max(skews, default=None),
                             dark, tuple(sorted(flags)))
