"""W4 with the database: stated claims, steering, the profile API, tolerances, and probes."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_llm_client
from app.learning import claims, mastery
from app.learning.claims import Claim
from app.learning.mastery import Observation
from app.learning.posterior import from_json
from app.learning.preferences import HINT_INSTRUCTIONS, PACE_INSTRUCTIONS
from app.learning.profile_estimators import (
    DIMENSION_SPECS,
    EstimatorContext,
    _estimate_format_beliefs,
    _estimate_help_seeking,
    _estimate_steering,
)
from app.llm.registry import fake_llm_client
from app.main import app
from app.models.assessment import Item, ItemType
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearningEvent
from app.models.profile import ProfileDimension
from app.services import claims as claims_svc
from app.services import learner_context, notes, probes
from app.services import preferences as preferences_svc
from app.services import profile as profile_svc
from app.services.lesson_plan import PlanGroundingContext
from tests.test_profile import _rich_learner, _sequenced_client

API = "/api/v1"


async def _learner(session: AsyncSession) -> Learner:
    learner = Learner(handle=f"w4-{uuid.uuid4().hex[:8]}")
    session.add(learner)
    await session.flush()
    return learner


def _ctx(session: AsyncSession, learner: Learner, events: list[LearningEvent]) -> EstimatorContext:
    return EstimatorContext(
        session=session, learner_id=learner.id, events=events, messages=[], llm=fake_llm_client()
    )


def _graded(
    learner: Learner, item: Item, *, score: float, predicted: float, minutes_ago: int
) -> LearningEvent:
    return LearningEvent(
        id=uuid.uuid4(),
        learner_id=learner.id,
        event_type="observation",
        payload={
            "score": score,
            "predicted": predicted,
            "item_id": str(item.id),
            "prior_attempts": 0,
            "hints_used": 0,
        },
        created_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )


# --- a stated claim is a prior that outcomes overturn ----------------------------------------


async def test_outcomes_overturn_a_stated_format_claim(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    mcq = Item(item_type=ItemType.MCQ, stem="Q1", answer_key={"choices": ["A"], "correct": 0})
    short = Item(item_type=ItemType.SHORT, stem="Q2", answer_key={"criteria": ["x"]})
    db_session.add_all([mcq, short])
    claims_svc.record(
        db_session,
        learner.id,
        claims.from_choice("format_beliefs", ["mcq"])
        + claims.from_scale("format_beliefs", 0.1, "short"),
    )
    await db_session.flush()

    # Before any outcome, the claim leans the beliefs the way the learner said, at low weight.
    few = [
        _graded(learner, i, score=0.5, predicted=0.5, minutes_ago=60 + n)
        for n, i in enumerate([mcq] * 3 + [short] * 3)
    ]
    seeded, _ = await _estimate_format_beliefs(_ctx(db_session, learner, few))
    assert seeded is not None
    mean = {t: v["alpha"] / (v["alpha"] + v["beta"]) for t, v in seeded.value.items()}
    assert mean["mcq"] > mean["short"]
    assert seeded.value["mcq"]["stated"] == claims.CHOSEN_MEAN

    # Then multiple choice keeps falling short of the prediction and short answers beat it.
    outcomes = (
        few
        + [_graded(learner, mcq, score=0.2, predicted=0.8, minutes_ago=30 - n) for n in range(6)]
        + [_graded(learner, short, score=0.9, predicted=0.4, minutes_ago=20 - n) for n in range(6)]
    )
    overturned, _ = await _estimate_format_beliefs(_ctx(db_session, learner, outcomes))
    assert overturned is not None
    mean = {t: v["alpha"] / (v["alpha"] + v["beta"]) for t, v in overturned.value.items()}
    assert mean["short"] > mean["mcq"]


async def test_saying_it_again_replaces_what_was_said(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    claims_svc.record(db_session, learner.id, claims.from_choice("steering", ["guru_leads"]))
    await db_session.flush()
    claims_svc.record(db_session, learner.id, claims.from_choice("steering", ["i_lead"]))
    await db_session.flush()
    estimate, _ = await _estimate_steering(_ctx(db_session, learner, []))
    assert estimate is not None and estimate.value < 0.5


# --- steering: seeded by what they say, moved by what they do with offers ---------------------


async def _kcs(session: AsyncSession, n: int = 2) -> list[KC]:
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    session.add(subject)
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    session.add(topic)
    await session.flush()
    kcs = [KC(topic_id=topic.id, slug=f"kc{i}", name=f"kc {i}") for i in range(n)]
    session.add_all(kcs)
    await session.flush()
    return kcs


async def test_steering_needs_something_said_or_done(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    estimate, _ = await _estimate_steering(_ctx(db_session, learner, []))
    assert estimate is None


async def test_declined_offers_overturn_a_wish_for_guru_to_lead(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    prereq, blocked = await _kcs(db_session)
    claims_svc.record(db_session, learner.id, claims.from_choice("steering", ["guru_leads"]))
    await db_session.flush()
    stated, _ = await _estimate_steering(_ctx(db_session, learner, []))
    assert stated is not None and stated.value > 0.5

    for _ in range(6):
        offer = LearningEvent(
            id=uuid.uuid4(),
            learner_id=learner.id,
            kc_id=blocked.id,
            event_type=mastery.PROBE_OFFER_EVENT,
            payload={"prereq_kc_id": str(prereq.id), "auto": False, "switch_offered": False},
        )
        db_session.add(offer)
        db_session.add(probes._response(learner.id, offer, "decline"))
    # And the detours it offered in exploration mode, skipped too.
    mastery.record_detour(
        db_session,
        learner_id=learner.id,
        blocked_kc_id=blocked.id,
        prereq_kc_id=prereq.id,
        reason="stuck",
        consecutive_failures=2,
        proposed=True,
    )
    await db_session.flush()
    mastery.record_detour_outcome(
        db_session,
        learner_id=learner.id,
        blocked_kc_id=blocked.id,
        prereq_kc_id=prereq.id,
        outcome="skipped",
    )
    await db_session.flush()

    acted, _ = await _estimate_steering(_ctx(db_session, learner, []))
    assert acted is not None and acted.value < 0.5
    assert acted.uncertainty < stated.uncertainty


async def test_a_probe_that_ran_by_itself_is_not_a_choice(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    prereq, blocked = await _kcs(db_session)
    claims_svc.record(db_session, learner.id, claims.from_choice("steering", ["together"]))
    offer = LearningEvent(
        id=uuid.uuid4(),
        learner_id=learner.id,
        kc_id=blocked.id,
        event_type=mastery.PROBE_OFFER_EVENT,
        payload={"prereq_kc_id": str(prereq.id), "auto": True, "switch_offered": False},
    )
    db_session.add(offer)
    db_session.add(probes._response(learner.id, offer, "auto"))
    await db_session.flush()
    estimate, _ = await _estimate_steering(_ctx(db_session, learner, []))
    assert estimate is not None and estimate.value == pytest.approx(0.5)


async def test_an_explicit_guidance_setting_is_a_weak_steering_claim(
    db_session: AsyncSession,
) -> None:
    learner = await _learner(db_session)
    await preferences_svc.set_preference(
        db_session, learner.id, "guidance", "exploration", subject_id=None
    )
    estimate, _ = await _estimate_steering(_ctx(db_session, learner, []))
    assert estimate is not None and estimate.value < 0.5
    assert estimate.uncertainty > 0.35  # a setting alone is a starting guess, not a finding


# --- no dimension's uncertainty is a count ----------------------------------------------------


async def test_every_dimension_reports_the_uncertainty_of_its_beliefs(
    db_session: AsyncSession,
) -> None:
    learner = await _rich_learner(db_session)
    claims_svc.record(db_session, learner.id, [Claim("steering", None, 0.8, "choice")])
    await db_session.flush()
    replies = [
        json.dumps({"classifications": [{"item": i, "type": "conceptual"} for i in (1, 2, 3)]}),
        json.dumps({"goals": [{"goal": 1, "orientation": "mastery", "confidence": 0.9}]}),
        json.dumps({"interests": [{"topic": "basketball", "messages": [1]}]}),
    ]
    dims = await profile_svc.refresh_profile(db_session, learner.id, _sequenced_client(replies))

    assert {d.key for d in dims} == {spec.key for spec in DIMENSION_SPECS}
    for dim in dims:
        assert dim.belief, dim.key
        beliefs = [from_json(b) for b in dim.belief.values()]
        assert all(b is not None for b in beliefs), dim.key
        expected = sum(b.uncertainty for b in beliefs if b is not None) / len(beliefs)
        assert dim.uncertainty == pytest.approx(expected, abs=1e-3), dim.key


async def test_the_same_count_of_answers_can_be_sure_or_not(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)

    def answers(hints: list[int]) -> list[LearningEvent]:
        return [
            LearningEvent(
                id=uuid.uuid4(),
                learner_id=learner.id,
                event_type="observation",
                payload={"score": 1.0, "hints_used": h},
                created_at=datetime.now(UTC) - timedelta(minutes=len(hints) - i),
            )
            for i, h in enumerate(hints)
        ]

    steady, _ = await _estimate_help_seeking(_ctx(db_session, learner, answers([1] * 12)))
    erratic, _ = await _estimate_help_seeking(_ctx(db_session, learner, answers([0, 4] * 6)))
    assert steady is not None and erratic is not None
    assert steady.uncertainty < erratic.uncertainty


async def test_a_stated_claim_wakes_the_refresh(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    assert await profile_svc.latest_evidence_at(db_session, learner.id) is None
    claims_svc.record(db_session, learner.id, claims.from_choice("steering", ["i_lead"]))
    await db_session.flush()
    assert await profile_svc.latest_evidence_at(db_session, learner.id) is not None


# --- the API -------------------------------------------------------------------------------


@pytest.fixture
def text_reader() -> Iterator[None]:
    reply = json.dumps(
        {
            "claims": [
                {"dimension": "format_beliefs", "target": "long", "mean": 0.9},
                {"dimension": "steering", "target": None, "mean": 0.3},
                {"dimension": "format_beliefs", "target": "videos", "mean": 1.0},
                {"dimension": "mood", "target": None, "mean": 0.5},
            ]
        }
    )
    app.dependency_overrides[get_llm_client] = lambda: fake_llm_client(reply=reply)
    yield
    app.dependency_overrides.pop(get_llm_client, None)


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (
            {"kind": "choice", "dimension": "format_beliefs", "options": ["short", "cloze"]},
            [("short", 0.7, "choice"), ("cloze", 0.7, "choice")],
        ),
        (
            {"kind": "scale", "dimension": "steering", "value": 0.85},
            [(None, 0.85, "scale")],
        ),
        (
            {"kind": "ranking", "order": ["long", "mcq"]},
            [("long", 0.75, "ranking"), ("mcq", 0.25, "ranking")],
        ),
    ],
)
async def test_each_way_of_saying_it_records_claims(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, statement, expected
) -> None:
    r = await api_client.post(f"{API}/profile/claims", json=statement)
    assert r.status_code == 201, r.text
    assert [(c["target"], c["mean"], c["via"]) for c in r.json()["claims"]] == expected
    rows = (
        await db_session.scalars(
            select(LearningEvent).where(
                LearningEvent.learner_id == api_learner.id,
                LearningEvent.event_type == claims.STATED_CLAIM_EVENT,
            )
        )
    ).all()
    assert len(rows) == len(expected)
    assert all(r.payload["evidence"]["tier"] == "self_reported" for r in rows)


async def test_free_text_keeps_only_the_claims_a_belief_covers(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, text_reader: None
) -> None:
    said = "Writing things out at length helps me; I like to steer myself mostly."
    r = await api_client.post(f"{API}/profile/claims", json={"kind": "text", "text": said})
    assert r.status_code == 201, r.text
    assert [(c["dimension"], c["target"], c["via"]) for c in r.json()["claims"]] == [
        ("format_beliefs", "long", "text"),
        ("steering", None, "text"),
    ]
    payloads = (
        await db_session.scalars(
            select(LearningEvent.payload).where(LearningEvent.learner_id == api_learner.id)
        )
    ).all()
    assert said not in json.dumps(payloads)  # the words themselves are not kept


async def test_free_text_is_refused_while_memory_is_paused(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner, text_reader: None
) -> None:
    api_learner.remember_conversations = False
    await db_session.flush()
    r = await api_client.post(f"{API}/profile/claims", json={"kind": "text", "text": "hi"})
    assert r.status_code == 409
    r = await api_client.post(
        f"{API}/profile/claims",
        json={"kind": "choice", "dimension": "steering", "options": ["i_lead"]},
    )
    assert r.status_code == 201  # choosing still works


@pytest.mark.parametrize(
    "statement",
    [
        {"kind": "choice", "dimension": "format_beliefs", "options": ["videos"]},
        {"kind": "scale", "dimension": "format_beliefs", "value": 0.5},
        {"kind": "scale", "dimension": "steering", "value": 1.5},
        {"kind": "choice", "dimension": "mood", "options": ["x"]},
    ],
)
async def test_a_statement_no_belief_covers_is_refused(
    api_client: AsyncClient, statement: dict
) -> None:
    r = await api_client.post(f"{API}/profile/claims", json=statement)
    assert r.status_code == 422


async def test_the_profile_api_returns_a_confidence_band(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    for key, uncertainty, belief in [
        ("persistence", 0.2, {"persistence": {"family": "beta", "alpha": 30.0, "beta": 3.0}}),
        ("help_seeking", 0.8, {"hints": {"family": "beta", "alpha": 1.0, "beta": 1.0}}),
    ]:
        db_session.add(
            ProfileDimension(
                learner_id=api_learner.id,
                key=key,
                value=0.5,
                uncertainty=uncertainty,
                belief=belief,
                kind="trait",
                source="behavioral",
            )
        )
    await db_session.flush()
    r = await api_client.get(f"{API}/profile")
    assert r.status_code == 200
    by_key = {d["key"]: d for d in r.json()["dimensions"]}
    assert by_key["persistence"]["band"] == "fairly sure"
    assert by_key["persistence"]["beliefs"]["persistence"]["band"] == "fairly sure"
    assert by_key["help_seeking"]["band"] == "still working out"


# --- tolerances always win -------------------------------------------------------------------


def _plan(hint_density: str) -> PlanGroundingContext:
    return PlanGroundingContext(
        subject_name="S",
        kc_id=uuid.uuid4(),
        kc_name="k",
        step_type="new",
        target_difficulty=None,
        hint_density=hint_density,
        preferred_item_type=None,
    )


def test_a_hints_setting_wins_over_a_settled_belief() -> None:
    context = learner_context.LearnerContext(
        goal=None, plan=_plan("high"), memories=[], preferences={"hints": "fewer"}
    )
    prompt = learner_context.compose("base", context)
    assert HINT_INSTRUCTIONS["fewer"] in prompt
    assert "Hint density" not in prompt


def test_a_pace_setting_is_the_pace_instruction() -> None:
    context = learner_context.LearnerContext(
        goal=None, plan=_plan("medium"), memories=[], preferences={"pace": "unhurried"}
    )
    assert PACE_INSTRUCTIONS["unhurried"] in learner_context.compose("base", context)


def test_a_note_format_setting_wins_over_the_learned_format() -> None:
    assert notes._format_from(None, "outline", "narrative", 0.9) == "outline"


async def test_claims_never_move_a_setting(db_session: AsyncSession) -> None:
    """Guidance and explanation level stay what the learner set, whatever they claimed."""
    learner = await _learner(db_session)
    await preferences_svc.set_preference(
        db_session, learner.id, "guidance", "guided", subject_id=None
    )
    await preferences_svc.set_preference(
        db_session, learner.id, "explanation_level", "advanced", subject_id=None
    )
    claims_svc.record(db_session, learner.id, claims.from_scale("steering", 0.0))
    await db_session.commit()
    await profile_svc.refresh_profile(db_session, learner.id, fake_llm_client(), force=True)
    resolved = await preferences_svc.effective(db_session, learner.id, None)
    assert resolved["guidance"].value == "guided"
    assert resolved["explanation_level"].value == "advanced"


# --- probes -----------------------------------------------------------------------------------


async def _gap(session: AsyncSession, *, uncertain_weight: float = 1.0) -> tuple[KC, KC, KC]:
    """``blocked`` needs ``vague`` (never answered) and ``pinned`` (answered, then failed)."""
    vague, pinned, blocked = await _kcs(session, 3)
    session.add_all(
        [
            KCEdge(prereq_kc_id=vague.id, kc_id=blocked.id, weight=uncertain_weight),
            KCEdge(prereq_kc_id=pinned.id, kc_id=blocked.id),
        ]
    )
    await session.flush()
    return vague, pinned, blocked


async def _pin(session: AsyncSession, learner: Learner, kc: KC) -> None:
    """Answered (and failed) twice: measured, so much less uncertain than ``vague``."""
    for _ in range(2):
        await mastery.record_observation(
            session, Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=0.0)
        )


async def test_no_offer_after_a_pass(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    _vague, _pinned, blocked = await _gap(db_session)
    assert (
        await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.9)
        is None
    )


async def test_a_failure_offers_the_least_certain_prerequisite(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    vague, pinned, blocked = await _gap(db_session)
    await _pin(db_session, learner, pinned)
    offer = await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
    assert offer is not None
    assert (offer.kc_id, offer.kc_name, offer.auto) == (vague.id, vague.name, False)
    # Unanswered, it is not offered again; the other prerequisite is next.
    again = await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
    assert again is not None and again.kc_id == pinned.id


async def test_a_declined_route_is_not_offered_again(db_session: AsyncSession) -> None:
    learner = await _learner(db_session)
    vague, pinned, blocked = await _gap(db_session)
    await db_session.delete(
        await db_session.scalar(select(KCEdge).where(KCEdge.prereq_kc_id == pinned.id))
    )
    await db_session.flush()
    offer = await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
    assert offer is not None and offer.kc_id == vague.id
    await probes.decide(db_session, learner.id, offer.offer_id, "decline", fake_llm_client())
    assert (
        await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
        is None
    )


async def test_auto_probe_runs_only_when_the_learner_switched_it_on(
    db_session: AsyncSession,
) -> None:
    learner = await _learner(db_session)
    _vague, _pinned, blocked = await _gap(db_session)
    await preferences_svc.set_preference(
        db_session, learner.id, "auto_probe", "on", subject_id=None
    )
    offer = await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
    assert offer is not None and offer.auto and not offer.offer_auto_switch
    decision = await db_session.scalar(
        select(LearningEvent.payload["decision"].astext).where(
            LearningEvent.learner_id == learner.id,
            LearningEvent.event_type == mastery.PROBE_RESPONSE_EVENT,
        )
    )
    assert decision == "auto"


async def _confident_steering(session: AsyncSession, learner: Learner, value: float) -> None:
    session.add(
        ProfileDimension(
            learner_id=learner.id,
            key="steering",
            value=value,
            uncertainty=0.1,
            belief={"steering": {"family": "beta", "alpha": 90.0, "beta": 10.0}},
            kind="trait",
            source="behavioral",
        )
    )
    await session.flush()


async def test_confident_steering_offers_the_switch_once_and_never_flips_it(
    db_session: AsyncSession,
) -> None:
    learner = await _learner(db_session)
    _vague, _pinned, blocked = await _gap(db_session)
    await _confident_steering(db_session, learner, 0.9)
    first = await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
    second = await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
    assert first is not None and first.offer_auto_switch and not first.auto
    assert second is not None and not second.offer_auto_switch and not second.auto
    resolved = await preferences_svc.effective(db_session, learner.id, None)
    assert resolved["auto_probe"].value == "off"


async def test_unsure_or_self_led_steering_does_not_offer_the_switch(
    db_session: AsyncSession,
) -> None:
    learner = await _learner(db_session)
    _vague, _pinned, blocked = await _gap(db_session)
    await _confident_steering(db_session, learner, 0.2)
    offer = await probes.offer_after_answer(db_session, learner.id, kc_ids=[blocked.id], score=0.1)
    assert offer is not None and not offer.offer_auto_switch


def _mcq(kc_id: uuid.UUID) -> dict:
    return {
        "item_type": "mcq",
        "stem": "2 + 2 = ?",
        "kcs": [{"kc_id": str(kc_id)}],
        "answer_key": {"choices": ["3", "4", "5"], "correct": 1},
        "difficulty": 0.0,
    }


@pytest.fixture
def question_writer() -> Iterator[None]:
    reply = json.dumps({"stem": "Explain why 2 + 2 is 4."})
    app.dependency_overrides[get_llm_client] = lambda: fake_llm_client(reply=reply)
    yield
    app.dependency_overrides.pop(get_llm_client, None)


async def test_a_failed_answer_carries_the_offer_and_accepting_opens_the_probe(
    api_client: AsyncClient, db_session: AsyncSession, question_writer: None
) -> None:
    prereq, blocked = await _kcs(db_session)
    db_session.add(KCEdge(prereq_kc_id=prereq.id, kc_id=blocked.id))
    await db_session.flush()
    probe_id = (await api_client.post(f"{API}/items", json=_mcq(prereq.id))).json()["id"]
    item_id = (await api_client.post(f"{API}/items", json=_mcq(blocked.id))).json()["id"]

    passed = await api_client.post(
        f"{API}/items/{item_id}/answer", json={"response": {"choice": 1}}
    )
    assert passed.json()["probe"] is None
    failed = await api_client.post(
        f"{API}/items/{item_id}/answer", json={"response": {"choice": 0}}
    )
    probe = failed.json()["probe"]
    assert probe is not None and probe["kc_id"] == str(prereq.id) and not probe["auto"]

    r = await api_client.post(
        f"{API}/probe-offers/{probe['offer_id']}", json={"decision": "accept"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["kc_id"] == str(prereq.id)
    assert r.json()["item"]["kcs"][0]["kc_id"] == str(prereq.id)
    # A written answer, as for detours: it says more about a gap than a choice does, so one is
    # generated rather than serving the multiple-choice question already in the bank.
    assert r.json()["item"]["item_type"] == "short"
    assert r.json()["item"]["id"] != probe_id

    # Accepting again repeats the answer; declining now contradicts it.
    again = await api_client.post(
        f"{API}/probe-offers/{probe['offer_id']}", json={"decision": "accept"}
    )
    assert again.status_code == 200
    r = await api_client.post(
        f"{API}/probe-offers/{probe['offer_id']}", json={"decision": "decline"}
    )
    assert r.status_code == 409
    r = await api_client.post(f"{API}/probe-offers/{uuid.uuid4()}", json={"decision": "accept"})
    assert r.status_code == 404


async def test_a_self_rating_offers_no_probe(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    prereq, blocked = await _kcs(db_session)
    db_session.add(KCEdge(prereq_kc_id=prereq.id, kc_id=blocked.id))
    await db_session.flush()
    body = {
        "item_type": "flashcard",
        "stem": "front",
        "kcs": [{"kc_id": str(blocked.id)}],
        "answer_key": {"back": "back"},
    }
    item_id = (await api_client.post(f"{API}/items", json=body)).json()["id"]
    r = await api_client.post(f"{API}/items/{item_id}/answer", json={"response": {"rating": 1}})
    assert r.status_code == 200, r.text
    assert r.json()["probe"] is None


async def test_another_learners_offer_is_not_found(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    other = await _learner(db_session)
    _vague, _pinned, blocked = await _gap(db_session)
    offer = await probes.offer_after_answer(db_session, other.id, kc_ids=[blocked.id], score=0.1)
    assert offer is not None
    r = await api_client.post(f"{API}/probe-offers/{offer.offer_id}", json={"decision": "accept"})
    assert r.status_code == 404
