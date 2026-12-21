"""The stakes levels and the reasons, without a database (W5)."""

import pytest

from app.core.config import get_settings
from app.learning.mastery_policy import (
    Stakes,
    effective_stakes,
    mastery_policy,
    parse_stakes,
    status_reason,
)
from app.learning.rollup import KCStatus


def test_exam_is_exactly_the_rule_from_before_stakes() -> None:
    policy, settings = mastery_policy(Stakes.EXAM), get_settings()
    assert policy.bar == settings.mastery_conservative_bar
    assert (policy.min_checks, policy.min_items) == (2, 0)
    assert policy.min_days == settings.retention_min_days


def test_each_level_is_stricter_than_the_one_below() -> None:
    curiosity, exam, safety = (mastery_policy(level) for level in Stakes)
    assert curiosity.bar < exam.bar < safety.bar
    assert curiosity.min_days <= exam.min_days < safety.min_days
    assert exam.min_checks < safety.min_checks


@pytest.mark.parametrize(
    ("checks", "items", "span", "met"),
    [
        (3, 3, 7.0, True),
        (2, 2, 7.0, False),
        (3, 2, 7.0, False),  # the same question twice
        (3, 3, 6.9, False),
        (3, 3, None, False),
    ],
)
def test_safety_asks_for_three_different_questions_over_a_week(
    checks: int, items: int, span: float | None, met: bool
) -> None:
    policy = mastery_policy(Stakes.SAFETY)
    assert policy.evidence_met(checks=checks, items=items, span_days=span) is met


@pytest.mark.parametrize(
    ("subject", "chosen", "expected"),
    [
        (None, None, Stakes.EXAM),
        (Stakes.CURIOSITY, None, Stakes.CURIOSITY),
        (Stakes.CURIOSITY, Stakes.SAFETY, Stakes.SAFETY),
        (Stakes.EXAM, Stakes.CURIOSITY, Stakes.CURIOSITY),
        (Stakes.SAFETY, Stakes.CURIOSITY, Stakes.SAFETY),
        (Stakes.SAFETY, Stakes.EXAM, Stakes.SAFETY),
    ],
)
def test_a_learner_moves_any_level_but_a_safety_floor(
    subject: Stakes | None, chosen: Stakes | None, expected: Stakes
) -> None:
    assert effective_stakes(subject, chosen) is expected


def test_a_level_nobody_defined_is_none() -> None:
    assert parse_stakes("extreme") is None
    assert parse_stakes(None) is None


def _reason(
    status: KCStatus,
    *,
    level: Stakes = Stakes.EXAM,
    ready: bool = False,
    provisional: bool = False,
    checks: int = 0,
    items: int = 0,
    days: float | None = None,
) -> str | None:
    return status_reason(
        status,
        mastery_policy(level),
        ready=ready,
        provisional=provisional,
        checks=checks,
        items=items,
        days_since_first=days,
    )


def test_every_withheld_status_has_a_reason() -> None:
    for status in KCStatus:
        if status is KCStatus.MASTERED:
            continue
        for level in Stakes:
            for ready in (True, False):
                for provisional in (True, False):
                    for checks in range(5):
                        for days in (None, 0.0, 3.0, 40.0):
                            assert _reason(
                                status,
                                level=level,
                                ready=ready,
                                provisional=provisional,
                                checks=checks,
                                items=checks,
                                days=days,
                            )


def test_the_reason_names_what_is_missing() -> None:
    progress = KCStatus.IN_PROGRESS
    assert _reason(progress) == "So far only with help. Try one on your own."
    assert _reason(progress, checks=4) == "A few more correct answers on this."
    assert (
        _reason(progress, ready=True, checks=12, items=12, days=0.01)
        == "One more unaided check on this, a day or more from now."
    )
    assert (
        _reason(progress, ready=True, checks=12, items=12, days=3.0)
        == "One more unaided check on this."
    )
    assert (
        _reason(progress, level=Stakes.SAFETY, ready=True, checks=1, items=1, days=2.0)
        == "2 more unaided checks on this, each a different question, the last one 5 days or "
        "more from now."
    )
    assert "linked concept" in str(_reason(progress, provisional=True, checks=1))


def test_a_mastered_component_says_nothing_until_it_slips() -> None:
    assert _reason(KCStatus.MASTERED, ready=True, checks=9) is None
    assert "refresh" in str(_reason(KCStatus.MASTERED, ready=False, checks=9))
