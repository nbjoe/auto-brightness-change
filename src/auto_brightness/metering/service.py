"""In-memory v1 metering. The adapter handles stabilization and device lifetime."""
from dataclasses import dataclass
from math import fsum
from statistics import median
from struct import iter_unpack

from ..contracts import Camera, Frame, Mode, Profile, Reading


@dataclass(frozen=True, slots=True)
class FrameStats:
    value: float
    p10: float
    p90: float
    dark: float
    saturated: float


def frame_stats(frame: Frame) -> FrameStats:
    """Equal-weight nonempty tiles; tiny synthetic frames may have fewer than nine."""
    maximum = (1 << frame.valid_bits) - 1
    if frame.format == "BGR8":
        pixels = ((2126*r + 7152*g + 722*b) / 2550000
                  for b, g, r in iter_unpack("BBB", frame.data))
    elif frame.format == "GRAY16":
        pixels = (v / maximum for v, in iter_unpack("<H", frame.data))
    else:
        pixels = (v / maximum for v in frame.data)

    tiles = [[] for _ in range(9)]
    columns = [3*x // frame.width for x in range(frame.width)]
    for y in range(frame.height):
        row = 3 * (3*y // frame.height)
        for col in columns:
            tiles[row + col].append(next(pixels))

    means = []
    values = []
    for tile in tiles:
        if tile:
            tile.sort()
            cut = len(tile) // 20
            means.append(fsum(tile[cut:len(tile)-cut]) / (len(tile)-2*cut))
            values.extend(tile)
    values.sort()
    if values[-1] > 1:
        raise ValueError("IR_BITS")
    n = len(values)
    return FrameStats(fsum(means)/len(means), values[(n-1)//10], values[9*(n-1)//10],
                      values.count(0)/n, values.count(1)/n)


def _sequence(frames: tuple[Frame, ...], max_spread: float) -> tuple[int, float, float]:
    first = frames[0]
    previous = -1
    stats = []
    for frame in frames:
        if frame.t_ms <= previous:
            raise ValueError("TIMESTAMP")
        previous = frame.t_ms
        if (frame.width, frame.height, frame.format, frame.valid_bits) != (
            first.width, first.height, first.format, first.valid_bits
        ):
            raise ValueError("LAYOUT")
        stats.append(frame_stats(frame))
    values = [s.value for s in stats]
    spread = max(values) - min(values)
    if spread > max_spread:
        raise ValueError("UNSTABLE")
    # Zero IR is meaningful. Only RGB rejects a fully black exposure.
    if median(s.saturated for s in stats) >= .99:
        raise ValueError("SATURATED")
    if first.format == "BGR8" and median(s.dark for s in stats) >= .99:
        raise ValueError("UNDEREXPOSED")
    return frames[len(frames)//2].t_ms, median(values), 1 - spread


class FrameMeter:
    def __init__(self, camera: Camera, *, max_skew_ms: int = 500, max_spread: float = .05):
        if not max_skew_ms >= 0 or not 0 <= max_spread < 1:
            raise ValueError("Invalid pairing or stability threshold")
        self.camera = camera
        self.max_skew_ms = max_skew_ms
        self.max_spread = max_spread

    def measure_rgb(self, profile: Profile) -> Reading | None:
        return self._measure(profile, Mode.RGB)

    def measure_dual(self, profile: Profile) -> Reading | None:
        return self._measure(profile, Mode.DUAL)

    def _measure(self, profile: Profile, mode: Mode) -> Reading | None:
        capture = self.camera.capture(profile, mode)
        if capture is None:
            return None
        reasons = capture.reasons
        if any(code in reasons for code in ("RGB_BLOCKED", "RGB_FROZEN", "RGB_TIMEOUT")):
            return None
        try:
            t, rgb, quality = _sequence(capture.rgb, self.max_spread)
        except ValueError:
            return None
        if mode == Mode.DUAL:
            failure = "IR_UNAVAILABLE"
            if profile.ir_key and capture.ir and not any(r.startswith("IR_") for r in reasons):
                try:
                    ti, ir, iq = _sequence(capture.ir, self.max_spread)
                except ValueError as error:
                    failure = str(error)
                    if not failure.startswith("IR_"):
                        failure = "IR_" + failure
                else:
                    skew = abs(t - ti)
                    if skew <= self.max_skew_ms:
                        return Reading(profile, t, rgb, ir, min(quality, iq), skew, reasons)
                    failure = "PAIR_SKEW"
            if failure not in reasons:
                reasons += (failure,)
        return Reading(profile, t, rgb, quality=quality, reasons=reasons)
