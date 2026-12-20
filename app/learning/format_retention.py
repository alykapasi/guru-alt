"""What attempts say about question formats, immediately and after a gap (W1).

Part A judges a format by how the learner did on it at the time. Part B judges it by what
they still did days later: a **delayed outcome** is an unaided attempt on a component whose
previous attempt was at least ``min_days`` earlier, and it credits the formats practised on
that component since the last delayed outcome.

Pure and settings-free (the caller passes ``min_days`` and ``probe_days``), so all of the
arithmetic is testable without a database. Nothing here touches mastery: this only steers
which format the planner offers.
"""

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from app.learning import evidence
from app.learning.posterior import Beta

RETAINED_PRIOR_STRENGTH = 3.0
"""How firmly a format's ``retained`` belief starts at its immediate belief's mean. Low, so
delayed outcomes take over as they arrive. Uncalibrated."""


def format_outcome(score: float, predicted: float) -> float:
    """How far the learner beat the tracer's expectation, centred on 0.5.

    0.5 means "did as predicted". Judging a format by raw score would credit whichever format
    happened to be handed the easy questions; ``predicted`` already accounts for the item's
    difficulty and, being taken from the decayed state, for the time since the last attempt.
    """
    return min(1.0, max(0.0, 0.5 + (float(score) - float(predicted))))


@dataclass(frozen=True)
class Attempt:
    """One observation event: one component's row of one graded answer."""

    kc_id: uuid.UUID
    attempt_id: uuid.UUID | None
    observed_at: datetime
    item_type: str
    score: float
    predicted: float | None
    hints_used: int
    prior_attempts: int
    taught_first: bool

    @property
    def unassisted(self) -> bool:
        """The same rule as ``mastery._unassisted_clause``."""
        return self.hints_used == 0 and self.prior_attempts == 0 and not self.taught_first

    @property
    def practice_weight(self) -> float:
        return evidence.weigh(
            evidence.FORMAT_PRACTICE,
            hints_used=self.hints_used,
            prior_attempts=self.prior_attempts,
            taught_first=self.taught_first,
        ).value


@dataclass(frozen=True)
class FormatUpdate:
    """One format's share of one delayed outcome."""

    item_type: str
    outcome: float
    weight: float
    at: datetime


def _order(a: Attempt) -> tuple[datetime, str]:
    return a.observed_at, str(a.attempt_id)


def delayed_updates(
    attempts: Iterable[Attempt],
    *,
    min_days: float,
    probe_days: float,
) -> list[FormatUpdate]:
    """The format updates the delayed outcomes in ``attempts`` produce, oldest first.

    Per component, in time order. Each delayed outcome credits the practice window (every
    attempt since the previous delayed outcome, that outcome included), split by each
    attempt's ``practice_weight`` and summed per format, so a format's share is ``S_f`` and the
    shares total 1. The update's weight is ``S_f · check / n_kc``, where ``check`` is the
    delayed attempt's own weight under ``evidence.FORMAT_CHECK`` (delay and recognition):
    ``n_kc`` is how many rows the delayed answer wrote, so an answer tagged with three
    components counts once, not three times. The window then restarts, so no attempt is
    credited twice.
    """
    rows = sorted(attempts, key=_order)
    fan_out = Counter(a.attempt_id for a in rows if a.attempt_id is not None)
    by_kc: dict[uuid.UUID, list[Attempt]] = defaultdict(list)
    for a in rows:
        by_kc[a.kc_id].append(a)

    updates: list[FormatUpdate] = []
    for history in by_kc.values():
        window: list[Attempt] = []
        for a in history:
            if window and a.unassisted and a.predicted is not None:
                gap = (a.observed_at - window[-1].observed_at).total_seconds() / 86400.0
                if gap >= min_days:
                    total = sum(p.practice_weight for p in window)
                    shares: dict[str, float] = defaultdict(float)
                    for p in window:
                        shares[p.item_type] += p.practice_weight / total
                    check = evidence.weigh(
                        evidence.FORMAT_CHECK,
                        item_type=a.item_type,
                        gap_days=gap,
                        probe_days=probe_days,
                    ).value
                    n_kc = fan_out[a.attempt_id] if a.attempt_id is not None else 1
                    scale = check / n_kc
                    outcome = format_outcome(a.score, a.predicted)
                    updates.extend(
                        FormatUpdate(t, outcome, share * scale, a.observed_at)
                        for t, share in sorted(shares.items())
                    )
                    window = []
            window.append(a)
    return sorted(updates, key=lambda u: (u.at, u.item_type))


def retained_beliefs(
    immediate: Mapping[str, Beta], updates: Sequence[FormatUpdate], *, keep: float = 0.97
) -> dict[str, tuple[Beta, int]]:
    """Each format's ``retained`` belief and how many delayed outcomes credited it.

    Seeded at the immediate belief's mean, held loosely, so with no delayed evidence it is the
    immediate belief widened; delayed outcomes take over as they arrive. Evidence fades toward
    that seed before each update. Only formats with an immediate belief get one.
    """
    seeds = {
        t: Beta.prior(mean=b.mean, strength=RETAINED_PRIOR_STRENGTH) for t, b in immediate.items()
    }
    beliefs = dict(seeds)
    # Delayed attempts, not updates: an answer tagged with two components updates a format
    # once per component, and its rows share one ``observed_at``.
    credited: dict[str, set[datetime]] = defaultdict(set)
    for u in sorted(updates, key=lambda u: (u.at, u.item_type)):
        if u.item_type not in seeds:
            continue
        beliefs[u.item_type] = (
            beliefs[u.item_type].forget(keep, seeds[u.item_type]).observe(u.outcome, u.weight)
        )
        credited[u.item_type].add(u.at)
    return {t: (beliefs[t], len(credited[t])) for t in seeds}
