"""One context-managed capture attempt, with no default camera access."""
from contextlib import AbstractContextManager
from collections.abc import Callable

from ..contracts import Capture, Frame, Mode, Profile

Reader = Callable[[str], tuple[Frame, ...]]
Session = Callable[[], AbstractContextManager[Reader]]


def _valid(frames: tuple[Frame, ...], rgb: bool) -> bool:
    if not frames:
        return False
    first = frames[0]
    return ((first.format == "BGR8") == rgb
            and all((f.width, f.height, f.format, f.valid_bits) ==
                    (first.width, first.height, first.format, first.valid_bits) for f in frames)
            and all(a.t_ms < b.t_ms for a, b in zip(frames, frames[1:])))


class CameraAdapter:
    def __init__(self, session: Session | None = None):
        self.session = session

    def capture(self, profile: Profile, mode: Mode) -> Capture | None:
        if self.session is None:
            return None
        try:
            with self.session() as read:
                rgb = read(profile.rgb_key)
                if not _valid(rgb, True):
                    return None
                if mode == Mode.RGB:
                    return Capture(rgb)
                try:
                    ir = read(profile.ir_key) if profile.ir_key else ()
                    if _valid(ir, False):
                        return Capture(rgb, ir)
                except (OSError, ValueError):
                    pass
                return Capture(rgb, reasons=("IR_UNAVAILABLE",))
        except (OSError, ValueError):
            return None
