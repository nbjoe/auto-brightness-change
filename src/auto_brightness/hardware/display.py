"""Read-only by default. Only the explicitly injected replay accepts simulated writes."""
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from ..contracts import Action, Adjustment, Capabilities, Result, Source
from .probe import probe_windows
from .watcher import HISTORY_LIMIT, Step, Watcher, timing_fields


@dataclass(frozen=True)
class Intent:
    session_id: str
    action: Action
    start: int
    t_ms: int


class SimulatedDisplay(Watcher):
    """Create a fresh instance with a synchronized baseline after wake or reconnect."""

    def __init__(self, session_id: str, display_key: str, initial: int,
                 levels: tuple[int, ...], *, send: Callable[[Step], int] | None = None,
                 after_step: Callable[[Step], None] | None = None):
        if not session_id or not display_key or initial not in levels or any(
                type(x) is not int or not 0 <= x <= 100 for x in levels):
            raise ValueError("Invalid simulated panel")
        super().__init__(session_id, display_key, initial)
        self.levels = tuple(sorted(set(levels)))
        self.send = send or (lambda step: step.requested)
        self.after_step = after_step
        self.intents: dict[str, Intent] = {}
        self.preview: tuple[int, int] | None = None


class HardwareAdapter:
    def __init__(self, backend: SimulatedDisplay | None = None,
                 probe: Callable[[], Capabilities] | None = None):
        self.backend = backend
        self.probe = probe

    def probe_devices(self) -> Capabilities:
        if self.probe:
            return self.probe()
        if self.backend:
            return Capabilities((self.backend.display_key,), ())
        return probe_windows().capabilities()

    def watch_brightness(self, cancel: Callable[[], bool]) -> Iterator[Adjustment]:
        """Drain confirmed replay events once, without registering OS listeners."""
        b = self.backend
        while b and b.ready and not cancel():
            yield b.ready.popleft()

    def finish_preview(self, display_key: str) -> None:
        """Forget the restore point on save without touching brightness."""
        if self.backend and self.backend.display_key == display_key:
            self.backend.preview = None

    def apply_change(self, action: Action, cancel: Callable[[], bool]) -> Result:
        b = self.backend
        op = action.op_id
        if not b or b.display_key != action.display_key:
            return Result(op, None, False, "NO_SIMULATED_DISPLAY")
        target = action.target
        if target not in b.levels or op in b.intents:
            return Result(op, b.current, False, "INVALID_COMMAND")
        revision = b.revision
        if b.preview and b.preview[1] != revision:
            b.preview = None
        if b.preview and action.purpose in (Source.AUTO, Source.TEST):
            return Result(op, b.current, True, "PREVIEW_ACTIVE")
        if b.pending or (action.purpose == Source.RESTORE and b.preview != (target, revision)):
            return Result(op, b.current, True, "EXTERNAL_CHANGE_OR_NO_PREVIEW")

        start = b.current
        if len(b.intents) >= HISTORY_LIMIT:
            del b.intents[next(iter(b.intents))]
        b.intents[op] = Intent(b.session_id, action, start, b.now)
        path = [x for x in b.levels if start < x <= target or target <= x < start]
        if target < start:
            path.reverse()
        first = last = None

        def result(value: int | None, cancelled: bool, error: str | None = None) -> Result:
            return Result(op, value, cancelled, error, **timing_fields(
                Result, first_applied_ms=first, last_applied_ms=last))

        if not path and action.purpose == Source.PREVIEW:
            if cancel() or b.revision != revision:
                return result(start, True)
            b.preview = b.preview or (start, revision)
            b.prediction = None
        reached = start
        for seq, level in enumerate(path, 1):
            if cancel() or b.revision != revision:
                return result(reached, True)
            if action.purpose == Source.PREVIEW:
                b.preview = b.preview or (start, revision)
            b.prediction = None
            step = Step(action, seq, b.now, level)
            b.steps.append(step)
            try:
                step.readback = b.send(step)
            except OSError:
                return result(None, False, "WRITE_FAILED")
            if b.revision != revision:
                return result(reached, True)
            if step.readback != level:
                if step.readback in b.levels:
                    b.observe(b.now, step.readback, step.readback)
                    return result(step.readback, False, "READBACK_MISMATCH")
                return result(None, False, "READBACK_INVALID")
            step.success = True
            b.echoes.append(step)
            last = b.now
            if first is None:
                first = last
            reached = b.current = level
            if action.purpose == Source.AUTO:
                b.prediction = action.prediction_id
            if b.after_step:
                b.after_step(step)
            if b.revision != revision:
                return result(reached, True)
        if action.purpose == Source.RESTORE:
            b.preview = None
        return result(reached, False)
