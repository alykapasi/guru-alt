"""Topic and subject summaries that say how much they rest on (W3).

A roll-up is a distribution, not a single number: the precision-weighted estimate with its
spread (``tracer.aggregate``), how many components sit in each ``KCStatus``, and the
``coverage`` — the fraction measured. A component nobody has measured enters the estimate at
the prior with full uncertainty, which barely moves the mean and widens the spread; coverage is
what says how much of the number is that prior.

Pure: no database.
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from app.learning.tracer import Estimate, aggregate


class KCStatus(StrEnum):
    """What we know about one component. ``untested`` and ``in_progress`` are different
    states, not a low number and a slightly higher one."""

    UNTESTED = "untested"
    """No evidence about ability: never answered, and nothing inferred."""
    INFERRED = "inferred"
    """Never answered here, but something suggests a level: propagated evidence from the
    components that depend on it, or a provisional head start over a concept link (S24)."""
    IN_PROGRESS = "in_progress"
    """Measured, and not (or not yet) shown well enough to claim."""
    MASTERED = "mastered"
    """At the bar with the unaided evidence its stakes level asks for (W5), or achieved
    earlier. Only measured evidence can put a component here."""


MEASURED_STATUSES = frozenset({KCStatus.IN_PROGRESS, KCStatus.MASTERED})


class Rollup(BaseModel):
    """A topic's or subject's summary: estimate, spread, coverage, and where its parts stand."""

    model_config = ConfigDict(frozen=True)

    estimate: Estimate
    total: int
    counts: dict[KCStatus, int]

    @property
    def measured(self) -> int:
        return sum(self.counts.get(status, 0) for status in MEASURED_STATUSES)

    @property
    def all_mastered(self) -> bool:
        return self.total > 0 and self.counts.get(KCStatus.MASTERED, 0) == self.total

    @property
    def coverage(self) -> float:
        """The fraction of components with measured evidence; 0.0 for an empty node."""
        return self.measured / self.total if self.total else 0.0


def _counts(statuses: Sequence[KCStatus]) -> dict[KCStatus, int]:
    return {status: sum(1 for s in statuses if s is status) for status in KCStatus}


def components(entries: Sequence[tuple[Estimate, KCStatus]]) -> Rollup:
    """Roll components up into a topic, each counting equally."""
    return Rollup(
        estimate=aggregate([estimate for estimate, _ in entries]),
        total=len(entries),
        counts=_counts([status for _, status in entries]),
    )


def nodes(parts: Sequence[Rollup]) -> Rollup:
    """Roll topics up into a subject, each weighted by its number of components."""
    counts: Mapping[KCStatus, int] = {
        status: sum(part.counts.get(status, 0) for part in parts) for status in KCStatus
    }
    return Rollup(
        estimate=aggregate([part.estimate for part in parts], [float(p.total) for p in parts]),
        total=sum(part.total for part in parts),
        counts=dict(counts),
    )
