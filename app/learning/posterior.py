"""Beliefs with their confidence built in: Beta for rates (W1), and for W4 a Normal-Gamma for
unbounded quantities and a Dirichlet for categories, plus aging and the confidence band.

A ``Beta(alpha, beta)`` is a belief about how often something happens, with its confidence
built in: a run of consistent outcomes narrows it, a mixed run leaves it wide, which a
count-based uncertainty cannot tell apart. Partial outcomes are split between the two counts.

Pure, like ``tracer.py``: no database, LLM, settings or clock. Counts are floats throughout
(the package is beartype-checked, and an ``int`` is not a ``float``).
"""

import hashlib
import math
import random
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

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


# --- W4: more families, aging, and the confidence band --------------------------------------

CONFIDENT_UNCERTAINTY = 0.35
"""At or below this a belief is "fairly sure": the planner acts on it. Above it the belief is
"still working out" and the planner uses its plain default. Uncalibrated."""

Band = Literal["fairly sure", "still working out"]


def band(uncertainty: float) -> Band:
    return "fairly sure" if uncertainty <= CONFIDENT_UNCERTAINTY else "still working out"


@dataclass(frozen=True)
class NormalGamma:
    """A belief about an unbounded quantity's typical value, with its spread unknown.

    Its uncertainty is the spread of the belief about the mean, scaled by ``scale`` (how
    widely the quantity plausibly ranges), so consistent observations narrow it faster than
    scattered ones: the same number of answers can leave it settled or still wide.
    """

    mu: float
    kappa: float
    alpha: float
    beta: float
    scale: float

    def __post_init__(self) -> None:
        if not (self.kappa > 0.0 and self.alpha > 1.0 and self.beta > 0.0 and self.scale > 0.0):
            raise ValueError(f"invalid NormalGamma {self}")

    @classmethod
    def prior(cls, mu: float, scale: float) -> "NormalGamma":
        """Centred on ``mu``; its uncertainty starts at 1. Uncalibrated."""
        scale = float(scale)
        return cls(float(mu), 1.0, 3.0, 2.0 * scale * scale, scale)

    def observe(self, x: float, weight: float = 1.0) -> "NormalGamma":
        if weight <= 0.0:
            return self
        w, x = float(weight), float(x)
        kappa = self.kappa + w
        return NormalGamma(
            (self.kappa * self.mu + w * x) / kappa,
            kappa,
            self.alpha + w / 2.0,
            self.beta + self.kappa * w * (x - self.mu) ** 2 / (2.0 * kappa),
            self.scale,
        )

    @property
    def mean(self) -> float:
        return self.mu

    @property
    def sd(self) -> float:
        """Of the belief about the mean (the Student-t marginal)."""
        return math.sqrt(self.beta / ((self.alpha - 1.0) * self.kappa))

    @property
    def uncertainty(self) -> float:
        return min(1.0, self.sd / self.scale)

    def draw(self, rng: random.Random) -> float:
        precision = rng.gammavariate(self.alpha, 1.0 / self.beta)
        return rng.gauss(self.mu, 1.0 / math.sqrt(precision * self.kappa))


DIRICHLET_PRIOR = 1.0
"""Pseudo-count each category starts with."""


@dataclass(frozen=True)
class Dirichlet:
    """A belief about which of several categories is typical, and how often each occurs."""

    counts: Mapping[str, float]

    def __post_init__(self) -> None:
        if not self.counts or any(c <= 0.0 for c in self.counts.values()):
            raise ValueError(f"Dirichlet counts must be positive, got {dict(self.counts)}")

    @classmethod
    def prior(cls, categories: Iterable[str]) -> "Dirichlet":
        return cls(dict.fromkeys(categories, DIRICHLET_PRIOR))

    def observe(self, category: str, weight: float = 1.0) -> "Dirichlet":
        if weight <= 0.0 or category not in self.counts:
            return self
        return Dirichlet({**self.counts, category: self.counts[category] + float(weight)})

    @property
    def means(self) -> dict[str, float]:
        total = sum(self.counts.values())
        return {k: c / total for k, c in self.counts.items()}

    @property
    def mode(self) -> str:
        return max(sorted(self.counts), key=lambda k: self.counts[k])

    @property
    def uncertainty(self) -> float:
        """The uncertainty of the leading category's share, as a Beta."""
        top = self.counts[self.mode]
        return Beta(top, sum(self.counts.values()) - top).uncertainty

    def draw(self, rng: random.Random) -> str:
        draws = {k: rng.gammavariate(c, 1.0) for k, c in sorted(self.counts.items())}
        return max(draws, key=lambda k: draws[k])


Belief = Beta | NormalGamma | Dirichlet


def to_json(belief: Belief) -> dict[str, Any]:
    if isinstance(belief, Beta):
        return {"family": "beta", "alpha": belief.alpha, "beta": belief.beta}
    if isinstance(belief, NormalGamma):
        return {
            "family": "normal",
            "mu": belief.mu,
            "kappa": belief.kappa,
            "alpha": belief.alpha,
            "beta": belief.beta,
            "scale": belief.scale,
        }
    return {"family": "dirichlet", "counts": dict(belief.counts)}


def from_json(raw: Any) -> Belief | None:
    """A stored belief, or ``None`` for anything malformed: rows outlive the code."""
    if not isinstance(raw, Mapping):
        return None
    try:
        match raw.get("family"):
            case "beta":
                return Beta(float(raw["alpha"]), float(raw["beta"]))
            case "normal":
                return NormalGamma(
                    float(raw["mu"]),
                    float(raw["kappa"]),
                    float(raw["alpha"]),
                    float(raw["beta"]),
                    float(raw["scale"]),
                )
            case "dirichlet":
                return Dirichlet({str(k): float(v) for k, v in dict(raw["counts"]).items()})
    except (KeyError, TypeError, ValueError):
        return None
    return None


EVIDENCE_HALF_LIFE_DAYS = 60.0
"""Evidence about how someone learns loses half its weight in this many days, so a stale
belief looks stale and Guru tries alternatives again. Uncalibrated."""

NEW_SUBJECT_KEEP = 0.8
"""What evidence keeps each time the learner starts a new subject after it. Uncalibrated."""


def age_weight(at: datetime, now: datetime, subject_starts: Iterable[datetime] = ()) -> float:
    """How much evidence from ``at`` still counts at ``now``: 1 when fresh, halving every
    ``EVIDENCE_HALF_LIFE_DAYS``, and discounted once per subject started since."""
    days = max(0.0, (now - at).total_seconds() / 86400.0)
    starts = sum(1 for s in subject_starts if at < s <= now)
    return 0.5 ** (days / EVIDENCE_HALF_LIFE_DAYS) * NEW_SUBJECT_KEEP**starts
