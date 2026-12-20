"""Delayed-retention credit for question formats (W1 Part B). Pure module, no database."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.learning.format_retention import (
    Attempt,
    delayed_updates,
    gap_weight,
    retained_beliefs,
)
from app.learning.posterior import Beta

T0 = datetime(2026, 12, 1, tzinfo=UTC)
KC = uuid.uuid4()
RECOGNITION = frozenset({"mcq"})


def _at(
    days: float,
    item_type: str = "short",
    *,
    kc: uuid.UUID = KC,
    score: float = 0.8,
    predicted: float | None = 0.5,
    hints: int = 0,
    prior: int = 0,
    taught_first: bool = False,
    attempt_id: uuid.UUID | None = None,
) -> Attempt:
    return Attempt(
        kc_id=kc,
        attempt_id=attempt_id or uuid.uuid4(),
        observed_at=T0 + timedelta(days=days),
        item_type=item_type,
        score=score,
        predicted=predicted,
        hints_used=hints,
        prior_attempts=prior,
        taught_first=taught_first,
    )


def _updates(attempts: list[Attempt]):
    return delayed_updates(attempts, min_days=1.0, probe_days=7.0, recognition=RECOGNITION)


def test_a_gap_shorter_than_min_days_is_not_a_delayed_outcome() -> None:
    assert _updates([_at(0.0), _at(0.5)]) == []


@pytest.mark.parametrize("assisted", [{"hints": 1}, {"prior": 1}, {"taught_first": True}])
def test_an_assisted_attempt_is_never_a_delayed_outcome(assisted: dict) -> None:
    assert _updates([_at(0.0), _at(8.0, **assisted)]) == []


def test_a_delayed_outcome_credits_the_practice_before_it() -> None:
    (update,) = _updates([_at(0.0, "cloze"), _at(8.0, score=0.9, predicted=0.5)])
    assert update.item_type == "cloze"
    assert update.outcome == pytest.approx(0.9)
    assert update.weight == pytest.approx(1.0)
    assert update.at == T0 + timedelta(days=8.0)


def test_the_practice_window_restarts_so_nothing_is_credited_twice() -> None:
    """Day 2 credits the cloze practice. Day 4 credits day 2's attempt, which was practice
    too, and not the cloze again. Spaced practice is a chain of delayed outcomes, and each
    is the practice the next one judges."""
    attempts = [_at(0.0, "cloze"), _at(2.0, "long"), _at(4.0)]
    credited = [(u.item_type, u.at) for u in _updates(attempts)]
    assert credited == [("cloze", T0 + timedelta(days=2.0)), ("long", T0 + timedelta(days=4.0))]


def test_shares_sum_to_one_and_a_hinted_attempt_gets_less() -> None:
    attempts = [_at(0.0, "cloze"), _at(0.1, "long", hints=1), _at(8.0)]
    weights = {u.item_type: u.weight for u in _updates(attempts)}
    assert sum(weights.values()) == pytest.approx(1.0)
    assert weights["cloze"] == pytest.approx(2 / 3)
    assert weights["long"] < weights["cloze"]


def test_gap_weight_grows_to_the_probe_and_stops() -> None:
    assert gap_weight(1.0, 7.0) == pytest.approx(1 / 7, abs=0.01)
    assert gap_weight(7.0, 7.0) == pytest.approx(1.0)
    assert gap_weight(30.0, 7.0) == pytest.approx(1.0)


def test_an_attempt_tagged_with_several_components_counts_once() -> None:
    other = uuid.uuid4()
    shared = uuid.uuid4()
    single = _updates([_at(0.0, "cloze"), _at(8.0)])
    fanned = _updates(
        [
            _at(0.0, "cloze"),
            _at(0.0, "cloze", kc=other),
            _at(8.0, attempt_id=shared),
            _at(8.0, kc=other, attempt_id=shared),
        ]
    )
    assert sum(u.weight for u in fanned) == pytest.approx(sum(u.weight for u in single))


def test_a_recognition_check_weighs_half_a_production_one() -> None:
    (production,) = _updates([_at(0.0, "cloze"), _at(8.0, "short")])
    (recognition,) = _updates([_at(0.0, "cloze"), _at(8.0, "mcq")])
    assert recognition.weight == pytest.approx(production.weight / 2)


def test_a_delayed_attempt_without_a_prediction_credits_nothing() -> None:
    assert _updates([_at(0.0), _at(8.0, predicted=None)]) == []


# --- folding into beliefs ------------------------------------------------------------------


IMMEDIATE = {"cloze": Beta(6.0, 4.0), "long": Beta(6.0, 4.0)}


def test_with_no_delayed_evidence_retained_is_the_immediate_belief_held_loosely() -> None:
    retained = retained_beliefs(IMMEDIATE, [])
    for item_type, (belief, n) in retained.items():
        assert belief.mean == pytest.approx(IMMEDIATE[item_type].mean)
        assert belief.uncertainty > IMMEDIATE[item_type].uncertainty
        assert n == 0


def test_delayed_evidence_moves_retained_toward_the_outcomes_and_narrows_it() -> None:
    before = retained_beliefs(IMMEDIATE, [])["cloze"][0]
    updates = _updates([_at(d * 8.0, "cloze") for d in range(6)] + [_at(48.0, score=1.0)])
    after, n = retained_beliefs(IMMEDIATE, updates)["cloze"]
    assert after.mean > before.mean
    assert after.uncertainty < before.uncertainty
    assert n == len(updates)


def test_a_practised_format_gains_more_than_one_that_was_not() -> None:
    updates = _updates([_at(0.0, "cloze"), _at(8.0, score=1.0, predicted=0.5)])
    retained = retained_beliefs(IMMEDIATE, updates)
    assert retained["cloze"][0].mean > retained["long"][0].mean


def test_recomputing_from_the_same_attempts_gives_the_same_beliefs() -> None:
    attempts = [
        _at(0.0, "cloze"),
        _at(0.1, "long", hints=1),
        _at(8.0),
        _at(9.5, "cloze"),
        _at(20.0),
    ]
    assert retained_beliefs(IMMEDIATE, _updates(attempts)) == retained_beliefs(
        IMMEDIATE, _updates(list(reversed(attempts)))
    )
