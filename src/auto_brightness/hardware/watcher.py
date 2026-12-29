"""Single serialized replay stream per session and display. Times are monotonic ms."""
from collections import deque
from dataclasses import dataclass, fields
from itertools import count
from uuid import uuid4

from ..contracts import Action, Adjustment, Source
from ..learning.attribution import Evidence, classify


# Synthetic limits until driver latency is measured. Diagnostics never extend matching.
ECHO_MS = 10_000
ECHO_LIMIT = 128
HISTORY_LIMIT = 512


def timing_fields(record: type, **values: int | None) -> dict[str, int | None]:
    return {f.name: values[f.name] for f in fields(record) if f.name in values}


@dataclass
class Step:
    action: Action
    seq: int
    t_ms: int
    requested: int
    readback: int | None = None
    success: bool = False


@dataclass(frozen=True)
class Observation:
    seq: int
    t_ms: int
    reported: int
    readback: int
    matched_op_id: str | None
    poll: bool


@dataclass
class Pending:
    before: int
    first: int
    changed: int
    source: Source
    parent: str | None


class Watcher:
    def __init__(self, session_id: str, display_key: str, initial: int):
        self.session_id = session_id
        self.display_key = display_key
        self.current = initial
        self.now = 0
        self.revision = 0
        self.steps: deque[Step] = deque(maxlen=HISTORY_LIMIT)
        self.echoes: deque[Step] = deque(maxlen=ECHO_LIMIT)
        self._sequence = count(1)
        self.observations: deque[Observation] = deque(maxlen=HISTORY_LIMIT)
        self.pending: Pending | None = None
        self.prediction: str | None = None
        self.ready: deque[Adjustment] = deque()

    def advance(self, t_ms: int) -> None:
        if t_ms < self.now:
            raise ValueError("Non-monotonic reception time")
        self.now = t_ms
        while self.echoes and t_ms - self.echoes[0].t_ms > ECHO_MS:
            self.echoes.popleft()

    def confirm(self, t_ms: int, readback: int) -> None:
        """Explicit final poll. Silence alone cannot confirm an adjustment."""
        self.observe(t_ms, readback, readback, poll=True)
        p = self.pending
        if p and t_ms - p.changed >= 1500:
            if p.before != self.current:
                self.ready.append(Adjustment(
                    uuid4().hex, self.session_id, self.display_key, p.changed,
                    p.before, self.current, p.source, ("STABLE_READBACK",), p.parent,
                    **timing_fields(Adjustment, first_observed_ms=p.first, stabilized_ms=t_ms),
                ))
            self.pending = None

    def observe(self, t_ms: int, reported: int, readback: int,
                evidence: Evidence = Evidence(), *, poll: bool = False) -> str | None:
        """Return matched op_id only for confirmed echoes. Never trust a stale payload."""
        self.advance(t_ms)
        if any(type(x) is not int or not 0 <= x <= 100 for x in (reported, readback)):
            raise ValueError("Invalid brightness")
        matched = set()
        passive = not evidence.manual and not evidence.system
        if readback == self.current and passive and not poll:
            matched = {s.action.op_id for s in self.echoes if s.success and s.readback == reported}
        # Multiple confirmed paths may explain a notification. Do not guess an ID.
        op = next(iter(matched)) if len(matched) == 1 else None
        self.observations.append(Observation(next(self._sequence), t_ms, reported,
                                             readback, op, poll))
        if readback == self.current:
            if op is not None or (reported == readback and passive):
                return op
            p = self.pending
            if p and reported == readback and classify(evidence, p.parent) == (p.source, p.parent):
                return None
            # Unexplained mismatch or same-level collision invalidates the active plan.
            self.revision += 1
            self.prediction = None
            if self.pending:
                self.pending.source, self.pending.parent = Source.UNKNOWN, None
            return None

        self.revision += 1
        p = self.pending
        if reported != readback:
            evidence = Evidence()
        source, parent = classify(evidence, p.parent if p else self.prediction)
        if p and (source, parent) != (p.source, p.parent):
            source, parent = Source.UNKNOWN, None
        self.pending = Pending(p.before if p else self.current, p.first if p else t_ms,
                               t_ms, source, parent)
        self.current = readback
        self.prediction = None
        return None
