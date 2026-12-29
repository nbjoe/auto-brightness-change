"""Evidence flags are supplied by the replay, never inferred from timing."""
from dataclasses import dataclass

from ..contracts import Source


@dataclass(frozen=True)
class Evidence:
    manual: bool = False
    system: bool = False
    comparable: bool = False  # Includes scene, profile and causal link.


def classify(evidence: Evidence, prediction: str | None) -> tuple[Source, str | None]:
    if evidence.system and not evidence.manual:
        return Source.SYSTEM, None
    if not evidence.manual or evidence.system:
        return Source.UNKNOWN, None
    if prediction and evidence.comparable:
        return Source.CORRECTION, prediction
    return Source.MANUAL, None
