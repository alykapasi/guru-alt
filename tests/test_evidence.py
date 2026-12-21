"""Evidence weights (W2): one function, its factors, and the rule sets that keep old numbers.

Pure: no database. The tracer's use of these is in ``test_evidence_tracer.py``.
"""

import pytest

from app.learning import evidence
from app.learning.evidence import Rules, Tier, cap_factor, outcome, tier_of, weigh


def _tracer(
    *, hints_used: int | None = None, prior_attempts: int = 0, taught_first: bool = False
) -> float:
    return weigh(
        evidence.TRACER,
        hints_used=hints_used,
        prior_attempts=prior_attempts,
        taught_first=taught_first,
    ).value


# --- assistance: the tracer's discount, as it was in app/learning/assistance.py ---------


def test_an_unaided_attempt_counts_fully() -> None:
    assert _tracer() == 1.0
    assert _tracer(hints_used=0, prior_attempts=0) == 1.0


def test_each_scaffold_dilutes_the_evidence() -> None:
    assert _tracer(hints_used=1) == pytest.approx(0.5)
    assert _tracer(hints_used=2) == pytest.approx(1 / 3)
    assert _tracer(prior_attempts=1) == pytest.approx(0.5)


def test_hints_and_repeat_exposure_compound() -> None:
    """Guided practice supplies both at once: a hint, then the same question again."""
    assert _tracer(hints_used=1, prior_attempts=1) == pytest.approx(1 / 3)


def test_credit_never_reaches_zero() -> None:
    """A heavily helped attempt is weak evidence, not the absence of evidence."""
    assert _tracer(hints_used=50, prior_attempts=50) > 0.0


def test_unreported_or_nonsense_assistance_is_treated_as_none() -> None:
    assert _tracer(hints_used=None) == 1.0
    assert _tracer(hints_used=-3, prior_attempts=-3) == 1.0


def test_the_tracer_does_not_discount_a_worked_example_yet() -> None:
    """Guided practice teaches before every question; W2 kept that at full weight."""
    assert _tracer(taught_first=True) == 1.0


def test_a_worked_example_can_cost_a_hint() -> None:
    rules = Rules(taught_first_scaffolds=1.0)
    assert weigh(rules, taught_first=True).value == weigh(rules, hints_used=1).value


def test_every_other_factor_is_neutral_in_the_tracer() -> None:
    factors = weigh(
        evidence.TRACER, item_type="mcq", gap_days=30.0, probe_days=7.0, new_setting=True
    ).factors
    assert factors == {
        "production": 1.0,
        "assistance": 1.0,
        "delay": 1.0,
        "transfer": 1.0,
        "grader": 1.0,
        "independence": 1.0,
    }


def test_the_weight_is_the_product_of_its_factors() -> None:
    rules = Rules(
        recognition_weight=0.5,
        delay_floor=0.0,
        new_setting_weight=2.0,
        grader_reliability={"mcq": 0.8},
    )
    w = weigh(rules, hints_used=1, item_type="mcq", gap_days=3.5, probe_days=7.0, new_setting=True)
    assert w.factors["production"] == 0.5
    assert w.factors["assistance"] == pytest.approx(0.5)
    assert w.factors["delay"] == pytest.approx(0.5)
    assert w.factors["transfer"] == 2.0
    assert w.factors["grader"] == 0.8
    assert w.value == pytest.approx(0.5 * 0.5 * 0.5 * 2.0 * 0.8)


# --- production vs recognition -----------------------------------------------------------


def test_choosing_an_answer_can_count_less_than_producing_one() -> None:
    rules = Rules(recognition_weight=0.5)
    assert weigh(rules, item_type="mcq").value == 0.5
    assert weigh(rules, item_type="short").value == 1.0
    assert weigh(rules, item_type="cloze").value == 1.0


def test_a_guess_floor_removes_what_chance_scores() -> None:
    rules = Rules(guess_floor=0.25)
    assert outcome(rules, 0.25, "mcq") == 0.0
    assert outcome(rules, 1.0, "mcq") == 1.0
    assert outcome(rules, 0.625, "mcq") == pytest.approx(0.5)
    assert outcome(rules, 0.0, "mcq") == 0.0
    assert outcome(rules, 0.25, "short") == 0.25


def test_without_a_floor_the_score_is_the_outcome() -> None:
    assert outcome(evidence.TRACER, 0.3, "mcq") == 0.3


# --- delay ---------------------------------------------------------------------------------


def test_a_longer_gap_counts_more_up_to_the_probe() -> None:
    """The numbers W1's ``gap_weight`` had: about 0.14 at a day, full from 7 days."""
    rules = Rules(delay_floor=0.0)

    def delay(days: float) -> float:
        return weigh(rules, gap_days=days, probe_days=7.0).factors["delay"]

    assert delay(1.0) == pytest.approx(1 / 7, abs=0.01)
    assert delay(7.0) == pytest.approx(1.0)
    assert delay(30.0) == pytest.approx(1.0)


def test_a_delay_floor_keeps_a_short_gap_worth_something() -> None:
    rules = Rules(delay_floor=0.5)
    assert weigh(rules, gap_days=0.0, probe_days=7.0).factors["delay"] == 0.5
    assert weigh(rules, gap_days=3.5, probe_days=7.0).factors["delay"] == pytest.approx(0.75)


def test_a_first_exposure_has_no_gap_to_discount() -> None:
    assert weigh(Rules(delay_floor=0.0), gap_days=None).factors["delay"] == 1.0


def test_a_delay_factor_needs_a_probe() -> None:
    with pytest.raises(ValueError):
        weigh(Rules(delay_floor=0.0), gap_days=2.0)


# --- transfer, grader, independence --------------------------------------------------------


def test_a_new_setting_can_count_more() -> None:
    rules = Rules(new_setting_weight=1.5)
    assert weigh(rules, new_setting=True).value == 1.5
    assert weigh(rules, new_setting=False).value == 1.0
    assert weigh(rules, new_setting=None).value == 1.0


def test_grader_reliability_scales_by_item_type() -> None:
    rules = Rules(grader_reliability={"short": 0.6})
    assert weigh(rules, item_type="short").value == 0.6
    assert weigh(rules, item_type="long").value == 1.0
    assert weigh(rules).value == 1.0


def test_a_flat_repeat_discount_applies_once() -> None:
    rules = Rules(repeats_are_scaffolds=False, repeat_weight=0.5)
    assert weigh(rules, prior_attempts=1).value == 0.5
    assert weigh(rules, prior_attempts=3).value == 0.5


def test_the_sitting_cap_admits_only_what_is_left() -> None:
    rules = Rules(session_cap=1.0)
    assert cap_factor(rules, 0.5, used=0.0) == 1.0
    assert cap_factor(rules, 0.5, used=0.75) == pytest.approx(0.5)
    assert cap_factor(rules, 0.5, used=1.0) == 0.0
    assert cap_factor(rules, 0.5, used=3.0) == 0.0


def test_without_a_cap_everything_is_admitted() -> None:
    assert cap_factor(evidence.TRACER, 5.0, used=100.0) == 1.0


# --- the question-format rule sets keep W1's numbers -----------------------------------------


def test_format_answers_discount_hints_and_halve_repeats() -> None:
    def w(hints: int, repeats: int) -> float:
        return weigh(evidence.FORMAT_ANSWER, hints_used=hints, prior_attempts=repeats).value

    assert w(0, 0) == pytest.approx(1.0)
    assert w(1, 0) == pytest.approx(0.5)
    assert w(0, 1) == pytest.approx(0.5)
    assert w(1, 1) == pytest.approx(0.25)
    assert w(0, 3) == pytest.approx(0.5)


def test_format_practice_counts_a_worked_example_as_a_hint() -> None:
    practice = evidence.FORMAT_PRACTICE
    assert weigh(practice, taught_first=True).value == weigh(practice, hints_used=1).value
    assert weigh(evidence.FORMAT_ANSWER, taught_first=True).value == 1.0


def test_a_format_check_halves_recognition_and_scales_with_the_gap() -> None:
    check = evidence.FORMAT_CHECK
    full = weigh(check, item_type="short", gap_days=7.0, probe_days=7.0).value
    assert full == 1.0
    assert weigh(check, item_type="mcq", gap_days=7.0, probe_days=7.0).value == 0.5
    assert weigh(check, item_type="short", gap_days=3.5, probe_days=7.0).value == 0.5


# --- tiers and validation -------------------------------------------------------------------


def test_a_recorded_tier_wins_and_older_rows_read_theirs_from_the_event_type() -> None:
    assert tier_of("observation", {"evidence": {"tier": "inferred"}}) is Tier.INFERRED
    assert tier_of("observation", {}) is Tier.MEASURED
    assert tier_of("self_report", {}) is Tier.SELF_REPORTED
    assert tier_of("placement_seed", {}) is Tier.SELF_REPORTED
    assert tier_of("transfer_seed", {}) is Tier.INFERRED
    assert tier_of("detour", {}) is None
    assert tier_of("admin_observation", {}) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"guess_floor": 1.0},
        {"guess_floor": -0.1},
        {"delay_floor": 1.5},
        {"recognition_weight": 0.0},
        {"repeat_weight": -1.0},
        {"grader_reliability": {"mcq": 0.0}},
        {"taught_first_scaffolds": -1.0},
        {"session_cap": -1.0},
    ],
)
def test_rules_refuse_values_that_would_break_the_arithmetic(bad: dict) -> None:
    with pytest.raises(ValueError):
        Rules(**bad)
