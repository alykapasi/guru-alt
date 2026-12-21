"""What a component can be judged from (W8): the rules, with no database."""

import json

import pytest

from app.learning import evidence, skills
from app.learning.curriculum import CURRICULUM_SCHEMA, CURRICULUM_SYSTEM_PROMPT, generate_curriculum
from app.learning.curriculum_map import BRANCH_SCHEMA, BRANCH_SYSTEM_PROMPT
from app.learning.mastery_policy import Stakes, certifiable, uncertifiable_reason
from app.learning.modality import (
    MAX_CRITERIA,
    QUALITY,
    SAFETY_MIN_QUALITY,
    UNSEEN,
    Modality,
    criteria_of,
    judged,
    parse_criteria,
    parse_modality,
)
from app.learning.photo_grading import Criterion, Verdict, criteria_in, grade_photos
from app.learning.rubric_grading import RubricGradingError
from app.llm.registry import fake_llm_client

CRITERIA = ["The white is set", "The yolk is runny", "No loose strands"]


def _reply(*verdicts: tuple[int, str]) -> str:
    return json.dumps({"criteria": [{"n": n, "note": "seen", "verdict": v} for n, v in verdicts]})


async def _check(reply: str):
    result, _ = await grade_photos(
        fake_llm_client(reply), task="Poach an egg", criteria=CRITERIA, photos=[b"jpeg"]
    )
    return result, [c.verdict.value for c in criteria_in(result.detail)]


# --- what can certify -------------------------------------------------------------------------


@pytest.mark.parametrize("stakes", [Stakes.CURIOSITY, Stakes.EXAM])
def test_only_a_form_with_a_grader_can_be_called_mastered(stakes: Stakes) -> None:
    assert {m for m in Modality if certifiable(m, stakes)} == {Modality.WRITTEN, Modality.PHOTO}


def test_a_risky_skill_needs_a_grader_that_has_proved_itself() -> None:
    assert QUALITY[Modality.PHOTO] < SAFETY_MIN_QUALITY
    assert {m for m in Modality if certifiable(m, Stakes.SAFETY)} == {Modality.WRITTEN}


def test_a_risky_photo_skill_opens_up_once_its_grader_is_good_enough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(QUALITY, Modality.PHOTO, SAFETY_MIN_QUALITY)
    assert certifiable(Modality.PHOTO, Stakes.SAFETY)
    assert not certifiable(Modality.VIDEO, Stakes.SAFETY)


def test_every_form_without_a_grader_says_what_guru_would_need_to_do() -> None:
    assert set(UNSEEN) == {m for m in Modality if not judged(m)}
    for modality in UNSEEN:
        assert UNSEEN[modality] in uncertifiable_reason(modality)
    assert "coach" in uncertifiable_reason(Modality.PHOTO)


# --- how much a photo counts ------------------------------------------------------------------


def _grader(*, modality: Modality, unsourced: bool = False) -> float:
    weighed = evidence.weigh(
        evidence.TRACER, item_type="performance", modality=modality, unsourced=unsourced
    )
    return weighed.factors["grader"]


def test_a_photo_counts_half_and_no_less_for_having_no_source() -> None:
    assert _grader(modality=Modality.WRITTEN) == 1.0
    assert _grader(modality=Modality.PHOTO) == 0.5
    assert _grader(modality=Modality.PHOTO, unsourced=True) == 0.5
    assert _grader(modality=Modality.WRITTEN, unsourced=True) == 0.5


# --- reading what a model or a request says -----------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "smell", 3, ["photo"]])
def test_an_unknown_form_is_written(value: object) -> None:
    assert parse_modality(value) is Modality.WRITTEN


def test_criteria_are_short_distinct_and_few() -> None:
    assert parse_criteria("not a list") == []
    assert parse_criteria([" a ", "a", "", 4, "b"]) == ["a", "b"]
    assert len(parse_criteria([str(i) for i in range(20)])) == MAX_CRITERIA
    assert len(parse_criteria(["x" * 999])[0]) == 200


def test_a_skill_with_no_criteria_is_checked_against_its_name() -> None:
    (only,) = criteria_of("Tie a bowline", None)
    assert "Tie a bowline" in only
    assert criteria_of("Tie a bowline", ["The loop holds"]) == ["The loop holds"]


async def test_the_curriculum_carries_how_each_component_is_shown() -> None:
    def kc(name: str, **shown: object) -> dict:
        return {"name": name, "description": "", "requires": [], **shown}

    reply = json.dumps(
        {
            "subject_name": "Eggs",
            "subject_description": "",
            "topics": [
                {
                    "name": "Poaching",
                    "description": "",
                    "kcs": [
                        kc("Why eggs set"),
                        kc("Poach one", evidence="photo", criteria=["White set"]),
                        kc("Crack by ear", evidence="audio", criteria=["One clean crack"]),
                    ],
                }
            ],
        }
    )
    proposal, _ = await generate_curriculum(fake_llm_client(reply), "Poach an egg", None)
    assert proposal is not None
    assert [(k.evidence, k.criteria) for k in proposal.topics[0].kcs] == [
        (Modality.WRITTEN, ()),
        (Modality.PHOTO, ("White set",)),
        (Modality.AUDIO, ("One clean crack",)),
    ]


def test_both_curriculum_prompts_ask_and_both_shapes_require_it() -> None:
    for prompt in (CURRICULUM_SYSTEM_PROMPT, BRANCH_SYSTEM_PROMPT):
        assert all(f"`{m.value}`" in prompt for m in Modality)
    for schema in (CURRICULUM_SCHEMA, BRANCH_SCHEMA):
        assert '"evidence"' in json.dumps(schema.schema)


# --- marking a photo -----------------------------------------------------------------------------


async def test_the_score_is_the_share_of_criteria_met() -> None:
    result, verdicts = await _check(_reply((1, "met"), (2, "not_met"), (3, "met")))
    assert verdicts == ["met", "not_met", "met"]
    assert result.recorded and result.correct
    assert result.score == pytest.approx(2 / 3)
    assert result.modality is Modality.PHOTO


async def test_one_criterion_the_photo_does_not_show_leaves_it_unmarked() -> None:
    """Scoring the rest would let a photo that hides a fault do better than one showing it."""
    result, verdicts = await _check(_reply((1, "met"), (2, "unclear"), (3, "met")))
    assert verdicts == ["met", "unclear", "met"]
    assert not result.recorded
    assert not result.correct
    assert result.score == 0.0


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (_reply((1, "met"), (2, "met")), ["met", "met", "unclear"]),  # one left out
        (_reply((1, "met"), (1, "not_met"), (2, "met"), (3, "met")), ["unclear", "met", "met"]),
        (_reply((1, "perfect"), (2, "met"), (3, "met")), ["unclear", "met", "met"]),
        (_reply((1, "met"), (2, "met"), (3, "met"), (9, "met")), ["met", "met", "met"]),
    ],
)
async def test_a_muddled_reply_never_becomes_a_pass(reply: str, expected: list[str]) -> None:
    result, verdicts = await _check(reply)
    assert verdicts == expected
    assert result.recorded is ("unclear" not in expected)


@pytest.mark.parametrize("reply", ["", "Looks great!", "{}", '{"criteria": []}', "[1]"])
async def test_a_reply_that_is_not_a_grade_is_an_error(reply: str) -> None:
    with pytest.raises(RubricGradingError):
        await _check(reply)


# --- what the tutor is told ------------------------------------------------------------------


def test_a_written_component_is_taught_as_before() -> None:
    assert skills.teaching_note(Modality.WRITTEN, [], safety=False) == ""


def test_the_tutor_is_told_what_it_cannot_see() -> None:
    photo = skills.teaching_note(Modality.PHOTO, ["White set"], safety=False)
    assert "White set" in photo
    assert skills.SAFETY_NOTE not in photo
    video = skills.teaching_note(Modality.VIDEO, ["Arms straight"], safety=True)
    assert "watch you do it" in video
    assert skills.SAFETY_NOTE in video


def test_what_the_photo_showed_reaches_the_tutor_as_data() -> None:
    checked = [
        Criterion(criterion="White set", verdict=Verdict.MET),
        Criterion(criterion="Yolk runny", verdict=Verdict.UNCLEAR, note="Cut it open."),
    ]
    note = skills.feedback_note(checked, recorded=False)
    assert "White set: met" in note
    assert "could not be seen (Cut it open.)" in note
    assert "nothing counts against them" in note
