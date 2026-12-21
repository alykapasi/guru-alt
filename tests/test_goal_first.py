"""Learning from a goal alone (W6): the map, its branches, and what stands behind each piece."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_branch_enqueuer, get_llm_client, get_sourcing_enqueuer
from app.learning import mastery
from app.learning.mastery import Observation
from app.learning.mastery_policy import UNSOURCED_REASON
from app.learning.rollup import KCStatus
from app.llm import LLMClient, ModelRole, WebResult
from app.llm.meter import ProviderUnavailable
from app.llm.providers import FakeProvider, FakeTurn, ShapedProvider
from app.llm.registry import ModelSpec
from app.main import app
from app.models.chat import LLMCall
from app.models.knowledge import KC, KCSource, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearningEvent
from app.models.lesson_plan import LessonPlan
from app.models.source import Chunk, ChunkKC, Source, SourceKind, SourceStatus
from app.rag import retrieval
from app.rag.scope import resolve_scope
from app.services import branches, preferences, publication, sourcing
from tests.embedding import FAKE_SPACE

API = "/api/v1"
NOW = datetime.now(UTC)
GOAL = "The linguistic evolution of South and East Asian languages"

BRANCHES = ("Families", "Tone", "Writing", "Contact", "Change")
OUTLINE = {
    "broad": True,
    "subject_name": "Asian languages",
    "subject_description": "How they changed.",
    "stakes": "curiosity",
    "branches": [{"name": n, "scope": f"All about {n}."} for n in BRANCHES],
    "start": "Tone",
    "left_out": "Languages of Central Asia.",
}
TONE = {
    "kcs": [
        {"name": "What tone is", "description": "Pitch as meaning.", "requires": []},
        {"name": "Tonogenesis", "description": "How it arises.", "requires": ["What tone is"]},
    ]
}
WRITING = {
    "kcs": [
        {"name": "Logographs", "description": "Signs.", "requires": ["What tone is"]},
        # Repeats one the subject has: never made twice.
        {"name": "what tone is", "description": "Again.", "requires": []},
        {
            "name": "Abugidas",
            "description": "Syllables.",
            "requires": ["Logographs"],
            "evidence": "photo",
            "criteria": ["Each vowel mark is in place"],
        },
    ]
}


def _client(provider: FakeProvider, *, search: bool = True) -> LLMClient:
    roles = {
        role: ModelSpec("fake", "fake-1")
        for role in ModelRole
        if search or role is not ModelRole.SEARCH
    }
    return LLMClient({"fake": provider}, roles)


def _scripted(*replies: dict) -> FakeProvider:
    return FakeProvider(script=[FakeTurn(text=json.dumps(r)) for r in replies])


async def _subject(session: AsyncSession, learner: Learner, **fields: object) -> tuple[Subject, KC]:
    """A tracked subject with one mapped branch of one component and one branch still to map."""
    tag = uuid.uuid4().hex[:8]
    subject = Subject(
        slug=tag,
        name=f"Asian languages {tag}",
        owner_learner_id=learner.id,
        goal=GOAL,
        **{"grounding_tracked": True, **fields},
    )
    session.add(subject)
    await session.flush()
    tone = Topic(subject_id=subject.id, slug="tone", name="Tone", position=0)
    writing = Topic(
        subject_id=subject.id,
        slug="writing",
        name="Writing",
        description="Scripts.",
        position=1,
        mapped=False,
    )
    session.add_all([tone, writing])
    await session.flush()
    kc = KC(topic_id=tone.id, slug="what-tone-is", name="What tone is")
    session.add(kc)
    await session.commit()
    return subject, kc


async def _topics(session: AsyncSession, subject: Subject) -> dict[str, Topic]:
    rows = await session.scalars(
        select(Topic)
        .where(Topic.subject_id == subject.id)
        .execution_options(populate_existing=True)
    )
    return {t.name: t for t in rows}


async def _master(session: AsyncSession, learner: Learner, kc: KC) -> None:
    """Enough unaided right answers over enough days to be mastered, if it may be."""
    for i in range(12):
        await mastery.record_observation(
            session,
            Observation(
                learner_id=learner.id,
                kc_weights={kc.id: 1.0},
                score=1.0,
                correct=True,
                item_id=uuid.uuid4(),
                # Hard ones: at half weight, easy ones would need far more to reach the bar.
                difficulty=2.0,
            ),
            now=NOW - timedelta(days=12 - i),
        )


async def _status(session: AsyncSession, learner: Learner, kc: KC) -> tuple[KCStatus, str | None]:
    standing = (await mastery.kc_standings(session, learner.id, [kc.id]))[kc.id]
    found = (await mastery.kc_evidence(session, learner.id, [kc.id])).get(kc.id)
    assert standing.ready  # otherwise the answer is about the bar, not the sources
    return standing.status(found), standing.reason(found, now=NOW)


async def _upload(
    session: AsyncSession, learner: Learner, subject: Subject, kc: KC | None
) -> Chunk:
    source = Source(
        learner_id=learner.id,
        kind=SourceKind.FILE,
        origin="mine.txt",
        content_type="text/plain",
        status=SourceStatus.DONE,
        subject_id=subject.id,
        meta={},
    )
    session.add(source)
    await session.flush()
    text = "What tone is: my own notes on pitch."
    chunk = Chunk(
        source_id=source.id,
        ordinal=0,
        text=text,
        provenance={},
        embedding_space=FAKE_SPACE,
        embedding=(await _client(FakeProvider()).embed(ModelRole.EMBED, [text])).vectors[0],
    )
    session.add(chunk)
    await session.flush()
    if kc is not None:
        session.add(ChunkKC(chunk_id=chunk.id, kc_id=kc.id, confidence=0.9))
        await session.flush()
    return chunk


# --- the map ----------------------------------------------------------------------------------


async def test_a_broad_goal_is_mapped_in_two_calls_with_one_branch_filled_in(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    provider = _scripted(OUTLINE, TONE)
    app.dependency_overrides[get_llm_client] = lambda: _client(provider)
    searched: list[uuid.UUID] = []

    async def note(topic_id: uuid.UUID) -> None:
        searched.append(topic_id)

    app.dependency_overrides[get_sourcing_enqueuer] = lambda: note

    made = (await api_client.post(f"{API}/onboarding/curriculum", json={"goal": GOAL})).json()
    assert len(provider.prompts_sent) == 2
    assert {t["name"]: len(t["kcs"]) for t in made["topics"]} == {
        "Families": 0,
        "Tone": 2,
        "Writing": 0,
        "Contact": 0,
        "Change": 0,
    }
    assert made["left_out"] == "Languages of Central Asia."

    created = await api_client.post(
        f"{API}/subjects/commit",
        json={
            "subject_name": made["subject_name"],
            "topics": made["topics"],
            "proposal_id": made["proposal_id"],
        },
    )
    assert created.status_code == 201, created.text
    subject = created.json()
    # Nothing here is the learner's own, so it can still be shared.
    assert subject["private_source_derived"] is False
    seen = (await api_client.get(f"{API}/subjects/{subject['id']}/map")).json()
    # In teaching order, not alphabetical.
    assert [t["name"] for t in seen["topics"]] == list(BRANCHES)
    assert [t["name"] for t in seen["topics"] if t["mapped"]] == ["Tone"]
    assert [kc["name"] for kc in seen["topics"][1]["kcs"]] == ["What tone is", "Tonogenesis"]
    assert seen["left_out"] == "Languages of Central Asia."
    assert {kc["grounding"]["state"] for t in seen["topics"] for kc in t["kcs"]} == {"model_only"}
    assert [str(t) for t in searched] == [t["id"] for t in seen["topics"] if t["mapped"]]


async def test_a_narrow_goal_is_designed_whole(
    api_client: AsyncClient, api_learner: Learner
) -> None:
    provider = _scripted(
        {**OUTLINE, "broad": False, "branches": []},
        {
            "subject_name": "Fractions",
            "topics": [{"name": "Parts", "kcs": [{"name": "Halves"}, {"name": "Thirds"}]}],
        },
    )
    app.dependency_overrides[get_llm_client] = lambda: _client(provider)
    made = (await api_client.post(f"{API}/onboarding/curriculum", json={"goal": "Add"})).json()
    assert len(provider.prompts_sent) == 2
    assert made["left_out"] is None
    assert [len(t["kcs"]) for t in made["topics"]] == [2]


async def test_the_learner_changes_the_scope_in_a_sentence(
    api_client: AsyncClient, api_learner: Learner
) -> None:
    provider = _scripted(OUTLINE, TONE, {**OUTLINE, "start": "Writing"}, WRITING)
    app.dependency_overrides[get_llm_client] = lambda: _client(provider)
    first = (await api_client.post(f"{API}/onboarding/curriculum", json={"goal": GOAL})).json()
    second = (
        await api_client.post(
            f"{API}/onboarding/curriculum",
            json={
                "goal": GOAL,
                "change": "Start with writing",
                "proposal_id": first["proposal_id"],
            },
        )
    ).json()
    asked = str(provider.prompts_sent[2][1][0].content)
    assert "Start with writing" in asked and "- Contact: All about Contact." in asked
    assert [t["name"] for t in second["topics"] if t["kcs"]] == ["Writing"]


async def test_a_change_cannot_name_someone_elses_proposal(
    api_client: AsyncClient, api_learner: Learner
) -> None:
    app.dependency_overrides[get_llm_client] = lambda: _client(_scripted(OUTLINE, TONE))
    response = await api_client.post(
        f"{API}/onboarding/curriculum",
        json={"goal": GOAL, "change": "x", "proposal_id": str(uuid.uuid4())},
    )
    assert response.status_code == 404


# --- expanding --------------------------------------------------------------------------------


async def test_expanding_a_branch_adds_only_that_branch(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kc = await _subject(db_session, api_learner)
    db_session.add(
        LessonPlan(
            learner_id=api_learner.id,
            subject_id=subject.id,
            goal=GOAL,
            objective_kc_ids=[str(kc.id)],
            steps=[],
        )
    )
    await db_session.commit()
    topic = (await _topics(db_session, subject))["Writing"]
    provider = _scripted(WRITING)
    app.dependency_overrides[get_llm_client] = lambda: _client(provider)
    searched: list[uuid.UUID] = []

    async def note(topic_id: uuid.UUID) -> None:
        searched.append(topic_id)

    app.dependency_overrides[get_sourcing_enqueuer] = lambda: note
    topic_id = topic.id

    seen = (await api_client.post(f"{API}/topics/{topic_id}/expand")).json()
    by_name = {t["name"]: t for t in seen["topics"]}
    assert [k["name"] for k in by_name["Tone"]["kcs"]] == ["What tone is"]
    assert {k["name"] for k in by_name["Writing"]["kcs"]} == {"Logographs", "Abugidas"}
    assert by_name["Writing"]["sourcing"] == "pending"
    assert searched == [topic_id]
    written_out = (await db_session.scalars(select(KC).where(KC.name == "Abugidas"))).one()
    assert (written_out.evidence, written_out.criteria) == (
        "photo",
        ["Each vowel mark is in place"],
    )

    # The plan goes on into the new branch, after what was already there.
    plan = await db_session.scalar(select(LessonPlan).where(LessonPlan.subject_id == subject.id))
    assert plan is not None
    names = {k["id"]: k["name"] for t in seen["topics"] for k in t["kcs"]}
    assert [names[k] for k in plan.objective_kc_ids] == ["What tone is", "Logographs", "Abugidas"]

    # Again: no call, no change.
    again = (await api_client.post(f"{API}/topics/{topic_id}/expand")).json()
    assert again == seen
    assert len(provider.prompts_sent) == 1


async def test_a_branch_the_model_cannot_map_can_be_tried_again(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, _ = await _subject(db_session, api_learner)
    topic_id = (await _topics(db_session, subject))["Writing"].id
    provider = _scripted({"nothing": 1}, WRITING)
    app.dependency_overrides[get_llm_client] = lambda: _client(provider)
    assert (await api_client.post(f"{API}/topics/{topic_id}/expand")).status_code == 502
    assert (await api_client.post(f"{API}/topics/{topic_id}/expand")).status_code == 200


async def test_one_branch_is_not_mapped_twice_at_once(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, _ = await _subject(db_session, api_learner)
    topic = (await _topics(db_session, subject))["Writing"]
    topic.expanding_at = datetime.now(UTC)
    await db_session.commit()
    provider = _scripted(WRITING)
    app.dependency_overrides[get_llm_client] = lambda: _client(provider)
    assert (await api_client.post(f"{API}/topics/{topic.id}/expand")).status_code == 409
    assert provider.prompts_sent == []


async def test_nobody_else_can_expand_a_learners_branch(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    other = Learner(handle=f"o-{uuid.uuid4().hex[:8]}")
    db_session.add(other)
    await db_session.flush()
    subject, _ = await _subject(db_session, other)
    topic_id = (await _topics(db_session, subject))["Writing"].id
    for route in ("expand", "sources"):
        assert (await api_client.post(f"{API}/topics/{topic_id}/{route}")).status_code == 404


async def test_a_plan_running_low_maps_the_next_branch(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, _ = await _subject(db_session, api_learner)
    subject_id = subject.id
    asked: list[uuid.UUID] = []

    async def note(value: uuid.UUID) -> None:
        asked.append(value)

    app.dependency_overrides[get_branch_enqueuer] = lambda: note
    app.dependency_overrides[get_llm_client] = lambda: _client(_scripted({"kcs": []}))
    await api_client.post(f"{API}/subjects/{subject_id}/lesson-plan", json={"goal": None})
    assert (await api_client.get(f"{API}/subjects/{subject_id}/lesson-plan")).status_code == 200
    assert asked == [subject_id]

    topic = await branches.map_next(db_session, _client(_scripted(WRITING)), subject_id)
    assert topic is not None and topic.name == "Writing" and topic.mapped
    plan = (await api_client.get(f"{API}/subjects/{subject_id}/lesson-plan")).json()
    assert len(plan["steps"]) == 3
    assert asked == [subject_id]  # three left, and nothing more to map


async def test_a_background_failure_is_not_retried_on_every_read(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, _ = await _subject(db_session, api_learner)
    subject_id = subject.id
    app.dependency_overrides[get_llm_client] = lambda: _client(_scripted({"kcs": []}))
    await api_client.post(f"{API}/subjects/{subject_id}/lesson-plan", json={"goal": None})
    assert await branches.map_next(db_session, _client(_scripted({})), subject_id) is None
    asked: list[uuid.UUID] = []

    async def note(value: uuid.UUID) -> None:
        asked.append(value)

    app.dependency_overrides[get_branch_enqueuer] = lambda: note
    await api_client.get(f"{API}/subjects/{subject_id}/lesson-plan")
    assert asked == []


# --- sources ----------------------------------------------------------------------------------

PAGES = [
    WebResult(url="https://en.wikipedia.org/wiki/Tone", title="Tone", excerpt="Pitch."),
    WebResult(url="https://www.britannica.com/tone", title="Tone (speech)", excerpt="Voice."),
    WebResult(url="https://ablog.example/tone", title="My view", excerpt="Hm."),
]


def _finds(*urls: str, disagreement: str = "") -> FakeProvider:
    provider = FakeProvider()
    provider.web_results = list(PAGES)
    provider.search_reply = json.dumps(
        {"components": [{"n": 1, "urls": list(urls), "disagreement": disagreement}]}
    )
    return provider


async def test_sources_attach_and_reach_the_api(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kc = await _subject(db_session, api_learner)
    subject_id, kc_id = subject.id, kc.id
    topic_id = (await _topics(db_session, subject))["Tone"].id

    async def tone() -> dict:
        seen = (await api_client.get(f"{API}/subjects/{subject_id}/map")).json()
        return seen["topics"][0]

    assert (await tone())["kcs"][0]["grounding"]["state"] == "model_only"
    provider = _finds(PAGES[0].url)
    await sourcing.source_topic(db_session, _client(provider), topic_id)
    after = await tone()
    assert after["sourcing"] == "done"
    assert after["kcs"][0]["grounding"]["state"] == "partly_sourced"

    second = _finds(PAGES[0].url, PAGES[1].url, disagreement="A says early; B says late.")
    await sourcing.source_topic(db_session, _client(second), topic_id)
    grounding = (await api_client.get(f"{API}/kcs/{kc_id}")).json()["grounding"]
    assert grounding["state"] == "sourced"
    assert [(s["site"], s["tier"]) for s in grounding["sources"]] == [
        ("wikipedia.org", "reference"),
        ("britannica.com", "reference"),
    ]
    assert grounding["contested"] == "A says early; B says late."


async def test_only_pages_the_search_returned_and_the_setting_allows_are_kept(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kc = await _subject(db_session, api_learner)
    subject_id, kc_id = subject.id, kc.id
    topic_id = (await _topics(db_session, subject))["Tone"].id
    provider = _finds("https://en.wikipedia.org/wiki/Made_up", PAGES[2].url)
    await sourcing.source_topic(db_session, _client(provider), topic_id)
    assert await db_session.scalar(select(func.count()).select_from(KCSource)) == 0
    assert "wikipedia.org" in provider.searches_sent[0][1]

    await preferences.set_preference(
        db_session, api_learner.id, "search_depth", "wide", subject_id=subject_id
    )
    await sourcing.source_topic(db_session, _client(provider), topic_id)
    kept = (await db_session.scalars(select(KCSource).where(KCSource.kc_id == kc_id))).all()
    assert [(s.url, s.tier) for s in kept] == [(PAGES[2].url, "wide")]
    assert provider.searches_sent[1][1] == ()


async def test_a_search_sends_names_only_and_is_recorded_as_background_spend(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kc = await _subject(db_session, api_learner)
    kc.description = "a private detail"
    await db_session.commit()
    topic_id = (await _topics(db_session, subject))["Tone"].id
    provider = _finds()
    await sourcing.source_topic(db_session, _client(provider), topic_id)
    query = provider.searches_sent[0][0]
    assert "What tone is" in query
    assert GOAL not in query and "private detail" not in query
    assert api_learner.handle not in query
    call = await db_session.scalar(select(LLMCall).where(LLMCall.role == "search"))
    assert call is not None
    assert (call.feature, call.learner_id, call.status) == ("sourcing", api_learner.id, "ok")


@pytest.mark.parametrize(("search", "state"), [(False, "off"), (True, "failed")])
async def test_no_search_or_a_refused_one_says_so(
    search: bool, state: str, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, _ = await _subject(db_session, api_learner)
    topic_id = (await _topics(db_session, subject))["Tone"].id
    provider = FakeProvider(refuse=ProviderUnavailable("down"))
    await sourcing.source_topic(db_session, _client(provider, search=search), topic_id)
    assert (await _topics(db_session, subject))["Tone"].sourcing == state


# --- mastery ----------------------------------------------------------------------------------


async def test_an_unsourced_answer_counts_half(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    _, tracked = await _subject(db_session, api_learner)
    _, untracked = await _subject(db_session, api_learner, grounding_tracked=False)
    for kc in (tracked, untracked):
        await mastery.record_observation(
            db_session,
            Observation(
                learner_id=api_learner.id, kc_weights={kc.id: 1.0}, score=1.0, correct=True
            ),
        )
    credit = dict(
        (
            await db_session.execute(
                select(LearningEvent.kc_id, LearningEvent.payload["credit"].astext).where(
                    LearningEvent.learner_id == api_learner.id
                )
            )
        )
        .tuples()
        .all()
    )
    assert float(credit[tracked.id]) == 0.5
    assert float(credit[untracked.id]) == 1.0  # a subject from before W6 keeps its rule


async def test_an_unsourced_component_is_not_mastered_until_a_source_attaches(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kc = await _subject(db_session, api_learner)
    await _master(db_session, api_learner, kc)
    assert await _status(db_session, api_learner, kc) == (KCStatus.IN_PROGRESS, UNSOURCED_REASON)
    standing = (await mastery.kc_standings(db_session, api_learner.id, [kc.id]))[kc.id]
    assert standing.achieved_at is None

    topic_id = (await _topics(db_session, subject))["Tone"].id
    await db_session.commit()
    await sourcing.source_topic(db_session, _client(_finds(PAGES[0].url)), topic_id)
    assert await _status(db_session, api_learner, kc) == (KCStatus.MASTERED, None)
    # Recorded when the source landed, not at the next answer.
    standing = (await mastery.kc_standings(db_session, api_learner.id, [kc.id]))[kc.id]
    assert standing.achieved_at is not None


async def test_the_learners_own_material_counts_as_a_source(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kc = await _subject(db_session, api_learner)
    await _master(db_session, api_learner, kc)
    await _upload(db_session, api_learner, subject, kc)
    assert (await _status(db_session, api_learner, kc))[0] is KCStatus.MASTERED


async def test_a_subject_from_before_keeps_its_mastery(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    _, kc = await _subject(db_session, api_learner, grounding_tracked=False)
    await _master(db_session, api_learner, kc)
    assert (await _status(db_session, api_learner, kc))[0] is KCStatus.MASTERED


# --- teaching ---------------------------------------------------------------------------------


async def test_what_the_tutor_is_told_follows_the_sources(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, kc = await _subject(db_session, api_learner)
    learner_id, kc_id = api_learner.id, kc.id

    async def note(*, sources_only: bool = False) -> str | None:
        return await sourcing.teaching_note(
            db_session, learner_id, kc_id, sources_only=sources_only
        )

    assert "general knowledge" in (await note() or "")
    topic_id = (await _topics(db_session, subject))["Tone"].id
    found = _finds(PAGES[0].url, PAGES[1].url, disagreement="A says early; B says late.")
    await sourcing.source_topic(db_session, _client(found), topic_id)
    told = await note() or ""
    assert "No source stands behind" not in told
    assert "Pitch." in told and "A says early; B says late." in told
    # Web pages never reach a subject limited to the learner's own material.
    assert await note(sources_only=True) is None


async def test_uploads_added_later_restrict_retrieval_and_keep_the_map(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, _ = await _subject(db_session, api_learner)
    subject_id = subject.id
    topic_id = (await _topics(db_session, subject))["Tone"].id
    await sourcing.source_topic(db_session, _client(_finds(PAGES[0].url)), topic_id)
    before = (await api_client.get(f"{API}/subjects/{subject_id}/map")).json()

    mine = await _upload(db_session, api_learner, subject, None)
    await db_session.commit()
    mine_id = mine.id
    response = await api_client.patch(
        f"{API}/subjects/{subject_id}/source-settings", json={"sources_only": True}
    )
    assert response.status_code == 200
    scope = await resolve_scope(db_session, learner_id=api_learner.id, subject_id=subject_id)
    assert scope is not None and scope.sources_only
    hits = await retrieval.retrieve(db_session, _client(FakeProvider()), "tone pitch", scope=scope)
    assert [h.chunk_id for h in hits] == [mine_id]
    assert (await api_client.get(f"{API}/subjects/{subject_id}/map")).json() == before


async def test_a_published_copy_leaves_unmapped_branches_behind(
    db_session: AsyncSession, api_learner: Learner
) -> None:
    subject, _ = await _subject(db_session, api_learner)
    snapshot = await publication.snapshot_of(db_session, subject, api_learner)
    assert [t["name"] for t in snapshot["topics"]] == ["Tone"]


# --- end to end -------------------------------------------------------------------------------


async def test_a_goal_alone_reaches_a_first_lesson(
    api_client: AsyncClient, db_session: AsyncSession, api_learner: Learner
) -> None:
    llm = LLMClient(
        {"shaped": ShapedProvider()}, {r: ModelSpec("shaped", "shaped-1") for r in ModelRole}
    )
    app.dependency_overrides[get_llm_client] = lambda: llm
    made = (await api_client.post(f"{API}/onboarding/curriculum", json={"goal": GOAL})).json()
    subject = (
        await api_client.post(
            f"{API}/subjects/commit",
            json={
                "subject_name": made["subject_name"],
                "topics": made["topics"],
                "proposal_id": made["proposal_id"],
            },
        )
    ).json()
    plan = await api_client.post(f"{API}/subjects/{subject['id']}/lesson-plan", json={"goal": GOAL})
    assert any(s["status"] == "active" for s in plan.json()["steps"])
    conversation = (
        await api_client.post(
            f"{API}/conversations", json={"subject_id": subject["id"], "kind": "session"}
        )
    ).json()
    lesson = await api_client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        json={"content": "Let's start", "mode": "workflow"},
    )
    assert lesson.status_code == 200
    events = [json.loads(line[6:]) for line in lesson.text.splitlines() if line.startswith("data:")]
    reply = next(e for e in events if e["type"] == "awaiting_reply")
    assert "### Idea" in reply["text"] and "### Your turn" in reply["text"]
