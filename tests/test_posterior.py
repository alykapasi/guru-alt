"""Beta beliefs, the Thompson draw, and the per-attempt evidence for question formats (W1).

No database: ``app.learning.posterior`` and the two evidence helpers are pure.
"""

import random

import pytest

from app.learning.format_retention import format_outcome, format_weight
from app.learning.posterior import Beta, seeded_rng, thompson_choice


def test_a_belief_needs_positive_counts() -> None:
    with pytest.raises(ValueError):
        Beta(0.0, 1.0)
    with pytest.raises(ValueError):
        Beta(1.0, -2.0)


def test_a_prior_splits_its_strength_by_its_mean() -> None:
    prior = Beta.prior(mean=0.75, strength=4.0)
    assert (prior.alpha, prior.beta) == (3.0, 1.0)
    assert Beta.prior(mean=2.0).mean == pytest.approx(0.99)  # clamped


def test_a_flat_belief_is_fully_uncertain() -> None:
    assert Beta(1.0, 1.0).uncertainty == pytest.approx(1.0)
    assert Beta(50.0, 50.0).uncertainty < 0.2


def test_a_consistent_run_narrows_a_belief_more_than_a_mixed_one() -> None:
    """Count-based uncertainty gives both the same number; a posterior does not."""
    consistent, mixed = Beta.prior(), Beta.prior()
    for i in range(10):
        consistent = consistent.observe(1.0)
        mixed = mixed.observe(float(i % 2))
    assert consistent.uncertainty < mixed.uncertainty


def test_partial_credit_splits_between_the_counts() -> None:
    after = Beta(1.0, 1.0).observe(0.7)
    assert (after.alpha, after.beta) == pytest.approx((1.7, 1.3))
    assert Beta(1.0, 1.0).observe(0.7, weight=0.5).alpha == pytest.approx(1.35)


def test_a_weight_of_zero_or_less_changes_nothing() -> None:
    belief = Beta(2.0, 3.0)
    assert belief.observe(1.0, weight=0.0) == belief
    assert belief.observe(1.0, weight=-1.0) == belief


def test_an_outcome_outside_zero_to_one_is_clamped() -> None:
    assert Beta(1.0, 1.0).observe(1.8) == Beta(2.0, 1.0)


def test_forget_widens_without_moving_the_centre_toward_a_prior_of_the_same_mean() -> None:
    belief = Beta(30.0, 10.0)
    forgotten = belief.forget(0.5, Beta.prior(mean=belief.mean))
    assert forgotten.mean == pytest.approx(belief.mean)
    assert forgotten.uncertainty > belief.uncertainty


def test_forgetting_everything_returns_the_prior() -> None:
    prior = Beta.prior()
    assert Beta(30.0, 10.0).forget(0.0, prior) == prior


def test_thompson_tries_an_under_sampled_format_often() -> None:
    beliefs = {"settled": Beta(50.0, 50.0), "untried": Beta(1.0, 1.0)}
    rng = random.Random(7)
    picks = [thompson_choice(beliefs, rng) for _ in range(1000)]
    assert 0.3 < picks.count("untried") / len(picks) < 0.7


def test_thompson_settles_on_a_well_evidenced_winner() -> None:
    beliefs = {"works": Beta(90.0, 10.0), "does_not": Beta(10.0, 90.0)}
    rng = random.Random(7)
    picks = [thompson_choice(beliefs, rng) for _ in range(1000)]
    assert picks.count("works") > 990


def test_thompson_ignores_mapping_order() -> None:
    beliefs = {"a": Beta(2.0, 3.0), "b": Beta(3.0, 2.0), "c": Beta(1.0, 1.0)}
    reordered = dict(reversed(list(beliefs.items())))
    for seed in range(20):
        assert thompson_choice(beliefs, random.Random(seed)) == thompson_choice(
            reordered, random.Random(seed)
        )


def test_thompson_on_nothing_chooses_nothing() -> None:
    assert thompson_choice({}, random.Random(1)) is None


def test_a_seeded_rng_is_stable_for_the_same_parts() -> None:
    assert (
        seeded_rng("learner", "2026-12-21").random() == seeded_rng("learner", "2026-12-21").random()
    )
    assert (
        seeded_rng("learner", "2026-12-21").random() != seeded_rng("learner", "2026-12-22").random()
    )


def test_doing_as_predicted_is_an_even_outcome() -> None:
    assert format_outcome(0.6, 0.6) == pytest.approx(0.5)
    assert format_outcome(0.9, 0.4) == pytest.approx(1.0)
    assert format_outcome(0.0, 0.9) == pytest.approx(0.0)


def test_hints_and_repeats_lower_an_attempts_weight() -> None:
    clean = format_weight(0, 0)
    assert clean == pytest.approx(1.0)
    assert format_weight(1, 0) == pytest.approx(0.5)
    assert format_weight(0, 1) == pytest.approx(0.5)
    assert format_weight(1, 1) == pytest.approx(0.25)
    assert format_weight(0, 0, taught_first=True) == format_weight(1, 0)
