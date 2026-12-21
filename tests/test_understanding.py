"""The understanding web: four states, measured or inferred, and why each one stands (W10)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import mastery, understanding
from app.learning.mastery import Observation, record_observation
from app.learning.rollup import KCStatus
from app.learning.tracer import Estimate, expected_score
from app.learning.understanding import Basis, State
from app.models.assessment import Item, ItemKC, ItemType
from app.models.knowledge import KC, KCEdge, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent
from app.services import understanding as svc

API = "/api/v1"
NOW = datetime.now(UTC)


# --- the reading ------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "measured", "combined", "lapsed", "state", "basis"),
    [
        (KCStatus.UNTESTED, 0.0, 0.0, False, State.UNTESTED, None),
        (KCStatus.INFERRED, 0.0, -0.4, False, State.WEAK, Basis.INFERRED),
        # However high a guess is, it is never solid.
        (KCStatus.INFERRED, 0.0, 3.0, False, State.SHAKY, Basis.INFERRED),
        (KCStatus.IN_PROGRESS, -0.4, 1.0, False, State.WEAK, Basis.MEASURED),
        (KCStatus.IN_PROGRESS, 0.4, -1.0, False, State.SHAKY, Basis.MEASURED),
        (KCStatus.MASTERED, 1.5, 1.5, False, State.SOLID, Basis.MEASURED),
        (KCStatus.MASTERED, 0.4, 0.4, True, State.SHAKY, Basis.MEASURED),
        (KCStatus.MASTERED, -0.4, 0.4, True, State.WEAK, Basis.MEASURED),
    ],
)
def test_the_state_and_what_it_rests_on(
    status: KCStatus,
    measured: float,
    combined: float,
    lapsed: bool,
    state: State,
    basis: Basis | None,
) -> None:
    reading = understanding.read(
        status,
        measured=Estimate(ability=measured, uncertainty=0.5),
        combined=Estimate(ability=combined, uncertainty=0.5),
        lapsed=lapsed,
    )
    assert (reading.state, reading.basis) == (state, basis)


def test_the_band_narrows_with_evidence_and_is_absent_without_any() -> None:
    def band(uncertainty: float) -> tuple[float, float]:
        r = understanding.read(
            KCStatus.IN_PROGRESS,
            measured=Estimate(ability=0.0, uncertainty=uncertainty),
            combined=Estimate(),
            lapsed=False,
        )
        assert r.band_low is not None and r.band_high is not None
        return r.band_low, r.band_high

    assert band(1.0) == (expected_score(-2.0), expected_score(2.0))
    assert band(0.2)[0] > band(1.0)[0] and band(0.2)[1] < band(1.0)[1]
    untested = understanding.read(
        KCStatus.UNTESTED, measured=Estimate(), combined=Estimate(), lapsed=False
    )
    assert untested.band_low is None and untested.band_high is None


# --- a solid idea that slips -------------------------------------------------


async def _graph(
    session: AsyncSession, learner: Learner, *names: str
) -> tuple[Subject, dict[str, KC]]:
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="Algebra", owner_learner_id=learner.id)
    session.add(subject)
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    session.add(topic)
    await session.flush()
    kcs = {n: KC(topic_id=topic.id, slug=n, name=n) for n in names}
    session.add_all(kcs.values())
    await session.flush()
    return subject, kcs


async def _link(session: AsyncSession, *pairs: tuple[KC, KC]) -> None:
    session.add_all(KCEdge(prereq_kc_id=a.id, kc_id=b.id) for a, b in pairs)
    await session.flush()


async def _achieved(
    session: AsyncSession, learner: Learner, kc: KC, *, days_ago: float, ability: float = 2.0
) -> None:
    at = NOW - timedelta(days=days_ago)
    session.add(
        LearnerKCState(
            learner_id=learner.id,
            kc_id=kc.id,
            ability=ability,
            uncertainty=0.2,
            last_seen_at=at,
            achieved_at=at,
        )
    )
    await session.flush()


async def _state(session: AsyncSession, learner: Learner, kc: KC, *, now: datetime = NOW):
    standing = (await mastery.kc_standings(session, learner.id, [kc.id], now=now))[kc.id]
    fallen = await mastery.lapsed(session, learner.id, [standing])
    return mastery.stand(standing, None, lapsed=kc.id in fallen, now=now)


async def _answer(
    session: AsyncSession, learner: Learner, kc: KC, score: float, *, days_ago: float = 0.0, **kw
) -> None:
    await record_observation(
        session,
        Observation(learner_id=learner.id, kc_weights={kc.id: 1.0}, score=score, **kw),
        now=NOW - timedelta(days=days_ago),
    )


async def test_time_alone_never_makes_a_solid_idea_shaky(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    _, kcs = await _graph(db_session, api_learner, "a")
    await _achieved(db_session, api_learner, kcs["a"], days_ago=900)
    assert (await _state(db_session, api_learner, kcs["a"])).reading.state is State.SOLID


async def test_a_right_answer_after_a_long_gap_never_makes_it_shaky(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    """The gap has widened the estimate, so even a right answer can leave it under the bar."""
    _, kcs = await _graph(db_session, api_learner, "a")
    await _achieved(db_session, api_learner, kcs["a"], days_ago=900, ability=0.95)
    await _answer(db_session, api_learner, kcs["a"], 1.0)
    standing = (await mastery.kc_standings(db_session, api_learner.id, [kcs["a"].id]))[kcs["a"].id]
    assert standing.at_measurement.conservative < standing.policy.bar, "the case is real"
    assert (await _state(db_session, api_learner, kcs["a"])).reading.state is State.SOLID


async def test_answers_going_badly_do_and_recovering_undoes_it(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    _, kcs = await _graph(db_session, api_learner, "a")
    await _achieved(db_session, api_learner, kcs["a"], days_ago=30, ability=1.0)
    for days_ago in (4, 3):
        await _answer(db_session, api_learner, kcs["a"], 0.0, days_ago=days_ago)
    fallen = await _state(db_session, api_learner, kcs["a"])
    assert fallen.reading.state in (State.SHAKY, State.WEAK)
    assert fallen.reason == understanding.LAPSED_REASON
    assert fallen.status is KCStatus.MASTERED, "the achievement is kept"
    for _ in range(40):
        await _answer(db_session, api_learner, kcs["a"], 1.0, days_ago=1)
    assert (await _state(db_session, api_learner, kcs["a"])).reading.state is State.SOLID


# --- the web ----------------------------------------------------------------


async def test_the_web_tells_every_state_and_basis_apart(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kcs = await _graph(
        db_session, api_learner, "untested", "guess", "weak", "shaky", "solid"
    )
    await _link(
        db_session,
        (kcs["guess"], kcs["shaky"]),
        (kcs["shaky"], kcs["solid"]),
        (kcs["untested"], kcs["weak"]),
    )
    await _achieved(db_session, api_learner, kcs["solid"], days_ago=1)
    # Straight to the estimates: what is under test is how they are told apart.
    for name, ability, seen in (("weak", -1.0, True), ("shaky", 0.3, True), ("guess", 0.0, False)):
        db_session.add(
            LearnerKCState(
                learner_id=api_learner.id,
                kc_id=kcs[name].id,
                ability=ability,
                uncertainty=0.5 if seen else 1.0,
                last_seen_at=NOW if seen else None,
                combined_ability=None if seen else 0.6,
                combined_uncertainty=None if seen else 0.8,
                inferred_at=None if seen else NOW,
            )
        )
    await db_session.flush()

    r = await api_client.get(f"{API}/subjects/{subject.id}/understanding")
    assert r.status_code == 200, r.text
    nodes = {n["kc_name"]: n for n in r.json()["nodes"]}
    assert {name: (n["state"], n["basis"]) for name, n in nodes.items()} == {
        "untested": ("untested", None),
        "guess": ("shaky", "inferred"),
        "weak": ("weak", "measured"),
        "shaky": ("shaky", "measured"),
        "solid": ("solid", "measured"),
    }
    assert nodes["untested"]["band_low"] is None
    assert nodes["guess"]["band_low"] < 0.5 < nodes["guess"]["band_high"]
    assert {n: nodes[n]["level"] for n in nodes} == {
        "untested": 0, "guess": 0, "weak": 1, "shaky": 1, "solid": 2,
    }  # fmt: skip
    edges = {(e["prereq_kc_id"], e["kc_id"]) for e in r.json()["edges"]}
    assert (str(kcs["guess"].id), str(kcs["shaky"].id)) in edges and len(edges) == 3


async def test_a_cycle_still_gives_a_web(db_session: AsyncSession, api_learner: Learner) -> None:
    subject, kcs = await _graph(db_session, api_learner, "a", "b")
    await _link(db_session, (kcs["a"], kcs["b"]), (kcs["b"], kcs["a"]))
    web = await svc.subject_web(db_session, api_learner.id, subject.id)
    assert len(web.edges) == 1 and sorted(n.level for n in web.nodes) == [0, 1]


async def test_a_prerequisite_from_another_subject_is_shown_only_if_visible(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kcs = await _graph(db_session, api_learner, "a")
    mine, my_kcs = await _graph(db_session, api_learner, "mine")
    mine.name = "Geometry"
    stranger = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    db_session.add(stranger)
    await db_session.flush()
    _, hidden = await _graph(db_session, stranger, "hidden")
    await _link(db_session, (my_kcs["mine"], kcs["a"]), (hidden["hidden"], kcs["a"]))
    web = await svc.subject_web(db_session, api_learner.id, subject.id)
    assert {n.kc_name: n.other_subject for n in web.nodes} == {"a": None, "mine": "Geometry"}
    assert len(web.edges) == 1


async def test_strangers_see_nothing(api_client: AsyncClient, db_session: AsyncSession) -> None:
    stranger = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    db_session.add(stranger)
    await db_session.flush()
    subject, kcs = await _graph(db_session, stranger, "a")
    for path in (f"subjects/{subject.id}", f"kcs/{kcs['a'].id}"):
        assert (await api_client.get(f"{API}/{path}/understanding")).status_code == 404


# --- why --------------------------------------------------------------------


async def test_why_is_the_stored_evidence(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    _, kcs = await _graph(db_session, api_learner, "base", "top")
    await _link(db_session, (kcs["base"], kcs["top"]))
    item = Item(item_type=ItemType.SHORT, stem="What is top?")
    item.kc_links = [ItemKC(kc_id=kcs["top"].id)]
    db_session.add(item)
    await db_session.flush()
    top = kcs["top"]
    await _answer(
        db_session, api_learner, top, 1.0, days_ago=3, item_id=item.id, response={"text": "It is."}
    )
    diagnosis = {"kind": "careless", "evidence": "minus", "evidence_verbatim": True}
    await _answer(
        db_session,
        api_learner,
        top,
        0.2,
        days_ago=1,
        item_id=item.id,
        response={"text": "minus two"},
        hints_used=1,
        kc_diagnoses={top.id: diagnosis},
    )

    why = (await api_client.get(f"{API}/kcs/{top.id}/understanding")).json()
    latest, first = why["attempts"]
    assert latest["answer"] == "minus two" and latest["question"] == "What is top?"
    assert latest["cause"].startswith("careless") and latest["quote"] == "minus"
    assert (latest["correct"], latest["unaided"], latest["tier"]) == (False, False, "measured")
    assert (first["correct"], first["unaided"], first["cause"]) == (True, True, None)
    assert why["total_attempts"] == 2 and why["inferred"] == []
    assert why["last_unaided_success_at"] is not None
    assert (
        datetime.fromisoformat(why["last_unaided_success_at"]).date()
        == (NOW - timedelta(days=3)).date()
    )
    assert why["prerequisites"] == [str(kcs["base"].id)]

    # The prerequisite was never asked about: what it has came from the answers above.
    why = (await api_client.get(f"{API}/kcs/{kcs['base'].id}/understanding")).json()
    assert why["kc"]["basis"] == "inferred" and why["attempts"] == []
    assert why["last_unaided_success_at"] is None
    down, up = why["inferred"]
    assert (up["source_name"], up["kind"]) == ("top", "answered_well") and up["after"] > up[
        "before"
    ]
    assert down["kind"] == "answered_badly" and down["after"] < down["before"]
    assert why["next_action"] == "test_out"


async def test_a_self_rating_is_listed_as_one(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    _, kcs = await _graph(db_session, api_learner, "a")
    db_session.add(
        LearningEvent(
            learner_id=api_learner.id,
            kc_id=kcs["a"].id,
            event_type=mastery.SELF_REPORT_EVENT,
            attempt_id=uuid.uuid4(),
            payload={"score": 1.0},
        )
    )
    await db_session.flush()
    (attempt,) = (await svc.kc_why(db_session, api_learner.id, kcs["a"])).attempts
    assert attempt.tier == "self_reported"
    assert (attempt.score, attempt.correct, attempt.unaided) == (None, None, False)


@pytest.mark.parametrize(
    ("ability", "days_ago", "shown_by", "expected"),
    [
        (2.0, 1, "written", None),
        (2.0, 2000, "written", "review"),  # solid, but a check is due
    ],
)
async def test_what_to_do_about_a_solid_idea(
    db_session: AsyncSession,
    api_learner: Learner,
    ability: float,
    days_ago: float,
    shown_by: str,
    expected: str | None,
) -> None:
    _, kcs = await _graph(db_session, api_learner, "a")
    await _achieved(db_session, api_learner, kcs["a"], days_ago=days_ago, ability=ability)
    why = await svc.kc_why(db_session, api_learner.id, kcs["a"])
    assert why.kc.state is State.SOLID
    assert why.next_action == expected and why.kc.check_due is (expected == "review")


async def test_what_to_do_about_the_rest(db_session: AsyncSession, api_learner: Learner) -> None:
    _, kcs = await _graph(db_session, api_learner, "new", "weak", "handstand")
    kcs["handstand"].evidence = "video"
    await _answer(db_session, api_learner, kcs["weak"], 0.0)
    found = {
        n: (await svc.kc_why(db_session, api_learner.id, kc)).next_action for n, kc in kcs.items()
    }
    assert found == {"new": "test_out", "weak": "review", "handstand": "review"}
