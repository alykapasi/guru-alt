"""W4: profile dimensions as beliefs — the posteriors, aging, stated claims and the planner.

Pure: no database. The estimators and the API are in ``test_profile_beliefs_db.py``.
"""

import random
from datetime import UTC, datetime, timedelta

import pytest

from app.learning import claims
from app.learning.lesson_plan import APPROACH_NOTE, scaffolding_from_profile
from app.learning.posterior import (
    CONFIDENT_UNCERTAINTY,
    EVIDENCE_HALF_LIFE_DAYS,
    NEW_SUBJECT_KEEP,
    Beta,
    Dirichlet,
    NormalGamma,
    age_weight,
    band,
    from_json,
    to_json,
)

# --- posteriors: confidence from consistency, not from a count ------------------------------


def _normal(xs: list[float], *, scale: float = 1.0) -> NormalGamma:
    belief = NormalGamma.prior(0.0, scale)
    for x in xs:
        belief = belief.observe(x)
    return belief


def test_a_normal_belief_starts_wholly_uncertain() -> None:
    assert NormalGamma.prior(3.0, 2.0).uncertainty == pytest.approx(1.0)


def test_consistent_evidence_settles_a_normal_belief_faster_than_scattered() -> None:
    """The same twelve observations' worth of count, two very different confidences: the
    thing a ``1 / (1 + 0.3 n)`` uncertainty could not tell apart."""
    consistent = _normal([0.5, 0.6, 0.4] * 4)
    scattered = _normal([2.0, -1.5, 0.5] * 4)
    assert consistent.uncertainty < scattered.uncertainty
    assert band(consistent.uncertainty) == "fairly sure"


def test_a_normal_belief_moves_toward_what_it_sees() -> None:
    belief = _normal([2.0] * 10)
    assert 1.5 < belief.mean < 2.0  # most of the way, the prior still counting a little


def test_a_dirichlet_is_surer_when_one_category_dominates() -> None:
    lopsided = Dirichlet.prior(["a", "b", "c"]).observe("a", 9.0).observe("b", 1.0)
    even = Dirichlet.prior(["a", "b", "c"]).observe("a", 5.0).observe("b", 5.0)
    assert lopsided.mode == "a"
    assert lopsided.uncertainty < even.uncertainty


def test_a_dirichlet_ignores_categories_it_does_not_know() -> None:
    belief = Dirichlet.prior(["a", "b"])
    assert belief.observe("z", 5.0) == belief


@pytest.mark.parametrize(
    "belief",
    [Beta(3.0, 2.0), NormalGamma.prior(1.0, 2.0).observe(1.5), Dirichlet({"a": 2.0, "b": 1.0})],
)
def test_beliefs_round_trip_through_json(belief: Beta | NormalGamma | Dirichlet) -> None:
    assert from_json(to_json(belief)) == belief


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "beta",
        {"family": "beta", "alpha": -1.0, "beta": 1.0},
        {"family": "normal", "mu": 0.0},
        {"family": "dirichlet", "counts": {}},
        {"family": "unknown"},
    ],
)
def test_a_malformed_stored_belief_reads_as_none(raw: object) -> None:
    assert from_json(raw) is None


def test_draws_are_reproducible_from_the_seed() -> None:
    belief = NormalGamma.prior(0.0, 1.0).observe(1.0)
    assert belief.draw(random.Random(7)) == belief.draw(random.Random(7))
    dirichlet = Dirichlet({"a": 3.0, "b": 1.0})
    assert dirichlet.draw(random.Random(3)) == dirichlet.draw(random.Random(3))


# --- aging ------------------------------------------------------------------------------------

NOW = datetime(2026, 6, 1, tzinfo=UTC)


def test_evidence_halves_over_the_half_life() -> None:
    assert age_weight(NOW, NOW) == pytest.approx(1.0)
    then = NOW - timedelta(days=EVIDENCE_HALF_LIFE_DAYS)
    assert age_weight(then, NOW) == pytest.approx(0.5)


def test_each_subject_started_since_discounts_evidence() -> None:
    then = NOW - timedelta(days=1)
    fresh = age_weight(then, NOW)
    starts = [NOW - timedelta(hours=12), NOW - timedelta(hours=2)]
    before_both = age_weight(then, NOW, starts)
    assert before_both == pytest.approx(fresh * NEW_SUBJECT_KEEP**2)
    # A subject started before the evidence does not discount it.
    assert age_weight(then, NOW, [NOW - timedelta(days=3)]) == pytest.approx(fresh)


def test_evidence_from_the_future_counts_in_full() -> None:
    assert age_weight(NOW + timedelta(days=1), NOW) == pytest.approx(1.0)


def test_the_band_splits_at_the_named_threshold() -> None:
    assert band(CONFIDENT_UNCERTAINTY) == "fairly sure"
    assert band(CONFIDENT_UNCERTAINTY + 0.01) == "still working out"


# --- stated claims: several ways to say one thing ---------------------------------------------


def test_choosing_formats_claims_each_helps() -> None:
    stated = claims.from_choice("format_beliefs", ["short", "mcq", "short"])
    assert [(c.target, c.mean, c.via) for c in stated] == [
        ("short", claims.CHOSEN_MEAN, "choice"),
        ("mcq", claims.CHOSEN_MEAN, "choice"),
    ]


def test_choosing_who_leads_is_a_steering_claim() -> None:
    (claim,) = claims.from_choice("steering", ["i_lead"])
    assert (claim.dimension, claim.target, claim.mean) == ("steering", None, 0.2)


def test_a_ranking_spreads_its_formats_best_first() -> None:
    stated = claims.from_ranking(["long", "short", "mcq"])
    assert [c.mean for c in stated] == [claims.RANKING_TOP, 0.5, claims.RANKING_BOTTOM]
    assert all(c.via == "ranking" for c in stated)


def test_a_scale_states_its_own_strength() -> None:
    (claim,) = claims.from_scale("format_beliefs", 0.9, "cloze")
    assert (claim.target, claim.mean, claim.via) == ("cloze", 0.9, "scale")


@pytest.mark.parametrize(
    "make",
    [
        lambda: claims.from_choice("format_beliefs", ["flashcard"]),
        lambda: claims.from_choice("format_beliefs", []),
        lambda: claims.from_choice("steering", ["guru_leads", "i_lead"]),
        lambda: claims.from_scale("steering", 0.5, "mcq"),
        lambda: claims.from_scale("format_beliefs", 0.5, None),
        lambda: claims.from_ranking([]),
    ],
)
def test_a_claim_no_belief_covers_is_refused(make) -> None:
    with pytest.raises(claims.InvalidClaim):
        make()


# --- the planner: thin beliefs stay at the default, settled ones steer -------------------------


def _beliefs(**named: Beta | NormalGamma | Dirichlet) -> dict:
    return {name: to_json(b) for name, b in named.items()}


THIN_HINTS = NormalGamma.prior(1.0, 1.0).observe(2.5)
SETTLED_HINTS = _normal([2.5, 2.4, 2.6] * 6)
SETTLED_LOW_PERSISTENCE = Beta(2.0, 30.0)


def test_a_thin_belief_leaves_the_planner_at_its_default() -> None:
    values = {"help_seeking": 2.5, "persistence": 0.06, "optimal_challenge": 1.2}
    beliefs = {
        "help_seeking": _beliefs(hints=THIN_HINTS),
        "persistence": _beliefs(persistence=Beta(1.0, 2.0)),
        "optimal_challenge": _beliefs(difficulty=NormalGamma.prior(0.0, 1.0).observe(1.2)),
    }
    hints = scaffolding_from_profile(values, beliefs=beliefs, rng=random.Random(1))
    assert hints.hint_density is None
    assert hints.target_difficulty is None


def test_a_settled_belief_steers_the_planner() -> None:
    values = {"help_seeking": 2.5, "persistence": 0.06, "optimal_challenge": 1.2}
    beliefs = {
        "help_seeking": _beliefs(hints=SETTLED_HINTS),
        "persistence": _beliefs(persistence=SETTLED_LOW_PERSISTENCE),
        "optimal_challenge": _beliefs(difficulty=_normal([1.2, 1.1, 1.3] * 6)),
    }
    hints = scaffolding_from_profile(values, beliefs=beliefs, rng=random.Random(1))
    assert hints.hint_density == "high"
    assert hints.target_difficulty == pytest.approx(1.2, abs=0.3)


def test_exploration_fades_as_a_belief_settles() -> None:
    """Draws from a settled belief stay close together; from a thinner one they scatter."""

    def spread(belief: NormalGamma) -> float:
        draws = [
            scaffolding_from_profile(
                {"optimal_challenge": 0.0},
                beliefs={"optimal_challenge": _beliefs(difficulty=belief)},
                rng=random.Random(seed),
            ).target_difficulty
            for seed in range(200)
        ]
        assert all(d is not None for d in draws)
        return max(draws) - min(draws)  # type: ignore[type-var]

    fairly_settled = _normal([1.0, 0.6, 1.4] * 3)
    settled = _normal([1.0, 0.9, 1.1] * 20)
    assert band(fairly_settled.uncertainty) == "fairly sure"
    assert spread(settled) < spread(fairly_settled)


def test_pacing_and_examples_wait_for_a_settled_belief() -> None:
    values = {"pace": {"median_seconds": 5.0, "trend": "speeding_up"}, "interests": ["chess"]}
    thin = {
        "pace": _beliefs(early=_normal([3.0]), late=_normal([1.0])),
        "interests": _beliefs(chess=Beta(2.0, 1.0)),
    }
    settled = {
        "pace": _beliefs(early=_normal([3.0, 3.1, 2.9] * 6), late=_normal([1.0, 1.1, 0.9] * 6)),
        "interests": _beliefs(chess=Beta(30.0, 2.0)),
    }
    thin_hints = scaffolding_from_profile(values, beliefs=thin, rng=random.Random(1))
    settled_hints = scaffolding_from_profile(values, beliefs=settled, rng=random.Random(1))
    assert (thin_hints.pacing, thin_hints.example_tags) == ("standard", [])
    assert (settled_hints.pacing, settled_hints.example_tags) == ("brisk", ["chess"])


def test_without_beliefs_the_point_values_decide_as_before() -> None:
    hints = scaffolding_from_profile({"help_seeking": 2.0, "persistence": 0.1})
    assert hints.hint_density == "high"


def test_a_malformed_belief_leaves_the_default() -> None:
    beliefs = {"help_seeking": {"hints": {"family": "normal"}}}
    hints = scaffolding_from_profile({"help_seeking": 2.5}, beliefs=beliefs, rng=random.Random(1))
    assert hints.hint_density is None


# --- the override line -----------------------------------------------------------------------


def _formats(stated_mcq: float, mcq: tuple[float, float], short: tuple[float, float]) -> dict:
    return {
        "mcq": {"alpha": mcq[0], "beta": mcq[1], "n": 9, "stated": stated_mcq},
        "short": {"alpha": short[0], "beta": short[1], "n": 9},
    }


def test_going_against_a_stated_format_says_why() -> None:
    """They said multiple choice helps; their own outcomes favour short answers."""
    values = {"format_beliefs": _formats(0.9, mcq=(10.0, 90.0), short=(90.0, 10.0))}
    hints = scaffolding_from_profile(values, rng=random.Random(1))
    assert hints.preferred_item_type == "short"
    assert hints.approach_note == APPROACH_NOTE


def test_no_line_when_the_stated_format_is_chosen() -> None:
    values = {"format_beliefs": _formats(0.9, mcq=(90.0, 10.0), short=(10.0, 90.0))}
    hints = scaffolding_from_profile(values, rng=random.Random(1))
    assert hints.preferred_item_type == "mcq"
    assert hints.approach_note is None


def test_no_line_for_a_format_they_said_does_not_help() -> None:
    values = {"format_beliefs": _formats(0.2, mcq=(10.0, 90.0), short=(90.0, 10.0))}
    assert scaffolding_from_profile(values, rng=random.Random(1)).approach_note is None
