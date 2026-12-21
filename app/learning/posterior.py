"""Beta beliefs about a rate, and a Thompson draw over them (W1).

A ``Beta(alpha, beta)`` is a belief about how often something happens, with its confidence
built in: a run of consistent outcomes narrows it, a mixed run leaves it wide, which a
count-based uncertainty cannot tell apart. Partial outcomes are split between the two counts.

Pure, like ``tracer.py``: no database, LLM, settings or clock. Counts are floats throughout
(the package is beartype-checked, and an ``int`` is not a ``float``).
"""

import hashlib
import math
import random
from collections.abc import Hashable, Mapping
from dataclasses import dataclass

PRIOR_STRENGTH = 4.0
"""How many outcomes' worth of weight a default prior carries. Uncalibrated."""

_FLAT_SD = math.sqrt(1.0 / 12.0)
"""The standard deviation of the flat ``Beta(1, 1)``: the most uncertain belief."""


@dataclass(frozen=True)
class Beta:
    alpha: float
    beta: float

    def __post_init__(self) -> None:
        if not (self.alpha > 0.0 and self.beta > 0.0):
            raise ValueError(f"Beta counts must be positive, got ({self.alpha}, {self.beta})")

    @classmethod
    def prior(cls, mean: float = 0.5, strength: float = PRIOR_STRENGTH) -> "Beta":
        """A belief centred on ``mean`` worth ``strength`` outcomes. A stated preference would
        seed here, at a low strength, so outcomes soon outweigh it."""
        mean = min(0.99, max(0.01, float(mean)))
        strength = float(strength)
        return cls(mean * strength, (1.0 - mean) * strength)

    @property
    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)

    @property
    def sd(self) -> float:
        total = self.alpha + self.beta
        return math.sqrt(self.alpha * self.beta / (total * total * (total + 1.0)))

    @property
    def uncertainty(self) -> float:
        """``sd`` scaled so a flat belief scores 1."""
        return min(1.0, self.sd / _FLAT_SD)

    def observe(self, outcome: float, weight: float = 1.0) -> "Beta":
        """Fold in one outcome in 0..1 at ``weight``. A weight of 0 or less changes nothing."""
        if weight <= 0.0:
            return self
        outcome = min(1.0, max(0.0, float(outcome)))
        return Beta(self.alpha + weight * outcome, self.beta + weight * (1.0 - outcome))

    def forget(self, keep: float, toward: "Beta") -> "Beta":
        """Shrink the evidence toward ``toward``, keeping ``keep`` of what separates them.

        Widens the belief. Its centre stays put only when ``toward`` shares it; toward a
        different prior it also drifts there, so stale evidence fades back to the prior.
        """
        keep = float(keep)
        return Beta(
            toward.alpha + keep * (self.alpha - toward.alpha),
            toward.beta + keep * (self.beta - toward.beta),
        )

    def draw(self, rng: random.Random) -> float:
        return rng.betavariate(self.alpha, self.beta)


def thompson_choice[K: Hashable](beliefs: Mapping[K, Beta], rng: random.Random) -> K | None:
    """The key whose belief draws highest, one draw each.

    Keys are visited in sorted-by-``repr`` order, so the same ``rng`` gives the same answer
    however the mapping was built. A belief with thin evidence draws widely and so still wins
    sometimes; one the evidence has settled wins about as often as it deserves.
    """
    best: K | None = None
    best_draw = -1.0
    for key in sorted(beliefs, key=repr):
        drawn = beliefs[key].draw(rng)
        if drawn > best_draw:
            best, best_draw = key, drawn
    return best


def seeded_rng(*parts: object) -> random.Random:
    """A generator seeded from the parts, so the same parts always draw the same sequence."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))
