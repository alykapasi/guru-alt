"""How an answer on one component informs the components it depends on (W3).

Answering a component that needs ``B`` well is decent evidence that the learner has ``B``. A
wrong answer is weaker evidence against ``B``: the fault may be in the component itself, or in
any of its prerequisites, so the blame is spread in proportion to how unsure we already are of
each — a prerequisite measured many times barely moves, an untested one takes most of it. When
the grader names the prerequisite it blames, that one takes ``NAMED_BLAME_SHARE`` of it.

What this produces is *inferred* evidence. The caller folds it into a component's combined
estimate only, never the measured one mastery reads, and ``allowed`` caps how much of it one
component can carry, so it can shift a prior but never outweigh what was measured there.

The constants are uncalibrated starting points, deliberately conservative.

Pure: no database, settings or clock.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

SUCCESS_SHARE = 1.0 / 3.0
"""The share of a passing answer's weight each direct prerequisite receives."""

FAILURE_SHARE = 0.1
"""The share of a failing answer's weight spread across its direct prerequisites, in total."""

NAMED_BLAME_SHARE = 0.8
"""Of ``FAILURE_SHARE``, how much goes to the prerequisite the grader named, when it named one
of this component's prerequisites. The rest is spread as if none had been named."""

MAX_DEPTH = 2
"""How many prerequisite levels a passing answer reaches. Each level multiplies by
``SUCCESS_SHARE`` again, so a second level gets a ninth. Failure reaches one level only: blame
two levels away from the answer is too ambiguous to be worth recording."""

INFERRED_WEIGHT_FLOOR = 1.0
"""The inferred weight a component can carry with no measured evidence: one direct answer's
worth. Above that, inferred weight may grow only as far as the measured weight does."""


class Direction(StrEnum):
    SUCCESS = "success"
    BLAME = "blame"


@dataclass(frozen=True)
class Edge:
    """``prereq`` should be mastered before ``kc``; ``weight`` scales what flows along it."""

    prereq: uuid.UUID
    kc: uuid.UUID
    weight: float = 1.0


@dataclass(frozen=True)
class Share:
    """The inferred evidence one prerequisite receives from one answer, before the cap."""

    kc: uuid.UUID
    source: uuid.UUID
    direction: Direction
    weight: float
    depth: int
    named: bool = False


def _edge_factor(weight: float) -> float:
    """An edge weight above 1 cannot make a prerequisite receive more than the share."""
    return min(max(weight, 0.0), 1.0)


def blame_mass(uncertainty: float, edge_weight: float = 1.0) -> float:
    """How much of a failure's blame a prerequisite attracts, relative to its siblings: its
    variance, scaled by its edge. Also how the planner ranks the likeliest culprit."""
    return uncertainty**2 * _edge_factor(edge_weight)


def _prereqs_of(edges: Sequence[Edge]) -> dict[uuid.UUID, list[Edge]]:
    by_kc: dict[uuid.UUID, list[Edge]] = {}
    for edge in edges:
        by_kc.setdefault(edge.kc, []).append(edge)
    return by_kc


def success(source: uuid.UUID, weight: float, edges: Sequence[Edge]) -> dict[uuid.UUID, Share]:
    """What a passing answer on ``source``, counted at ``weight``, gives its prerequisites.

    A prerequisite reached along two paths (a diamond) takes the larger share, not the sum:
    it is one answer, and two routes to the same component do not make it stronger evidence.
    """
    prereqs = _prereqs_of(edges)
    shares: dict[uuid.UUID, Share] = {}
    frontier = [(source, weight)]
    for depth in range(1, MAX_DEPTH + 1):
        reached: list[tuple[uuid.UUID, float]] = []
        for kc, carried in frontier:
            for edge in prereqs.get(kc, ()):
                if edge.prereq == source:
                    continue
                given = carried * SUCCESS_SHARE * _edge_factor(edge.weight)
                if given <= 0.0:
                    continue
                held = shares.get(edge.prereq)
                if held is None or given > held.weight:
                    shares[edge.prereq] = Share(
                        edge.prereq, source, Direction.SUCCESS, given, depth
                    )
                reached.append((edge.prereq, given))
        frontier = reached
    return shares


def blame(
    source: uuid.UUID,
    weight: float,
    edges: Sequence[Edge],
    uncertainty: Mapping[uuid.UUID, float],
    *,
    named: uuid.UUID | None = None,
) -> dict[uuid.UUID, Share]:
    """What a failing answer on ``source``, counted at ``weight``, spreads to its prerequisites.

    Each direct prerequisite's share is proportional to its uncertainty squared (its variance)
    times its edge weight. A prerequisite missing from ``uncertainty`` is untested and counts
    at 1.0, the prior's. ``named``, when it is one of these prerequisites, takes
    ``NAMED_BLAME_SHARE`` first.
    """
    direct = [e for e in _prereqs_of(edges).get(source, ()) if _edge_factor(e.weight) > 0.0]
    if not direct:
        return {}
    total = weight * FAILURE_SHARE
    shares: dict[uuid.UUID, float] = {}
    if named is not None and any(e.prereq == named for e in direct):
        others = [e for e in direct if e.prereq != named]
        shares[named] = total * (NAMED_BLAME_SHARE if others else 1.0)
        direct, total = others, total * (1.0 - NAMED_BLAME_SHARE)
    mass = {e.prereq: blame_mass(uncertainty.get(e.prereq, 1.0), e.weight) for e in direct}
    norm = sum(mass.values())
    for kc, m in mass.items():
        if norm > 0.0:
            shares[kc] = shares.get(kc, 0.0) + total * m / norm
    return {
        kc: Share(kc, source, Direction.BLAME, w, 1, named=kc == named)
        for kc, w in shares.items()
        if w > 0.0
    }


def strongest(shares: Sequence[Mapping[uuid.UUID, Share]]) -> dict[uuid.UUID, Share]:
    """One share per prerequisite across an answer's components: the largest. An answer tagged
    to two components that share a prerequisite is still one answer about it."""
    out: dict[uuid.UUID, Share] = {}
    for by_kc in shares:
        for kc, share in by_kc.items():
            if kc not in out or share.weight > out[kc].weight:
                out[kc] = share
    return out


def allowed(requested: float, *, inferred: float, measured: float) -> float:
    """How much of ``requested`` a component may still take, given the inferred and measured
    weight it already carries: never more than the larger of ``INFERRED_WEIGHT_FLOOR`` and its
    measured weight, in total."""
    room = max(INFERRED_WEIGHT_FLOOR, measured) - inferred
    return min(max(requested, 0.0), max(room, 0.0))
