"""What a note takes from the learner's own answers, and what each view shows (W10)."""

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning import attempt_text, note_evidence
from app.learning.mastery import Observation, record_observation
from app.learning.note_evidence import Answer
from app.learning.understanding import State
from app.llm.providers.fake import FakeTurn
from app.llm.registry import fake_llm_client
from app.models.assessment import Item, ItemKC, ItemType
from app.models.knowledge import KC, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearnerKCState, LearningEvent
from app.models.note import NoteRender
from app.services import notes as notes_svc

NOW = datetime.now(UTC)
WRONG = "An eigenvalue is a kind of vector\nthat never changes length."
RIGHT = "It is the factor a matrix stretches its own eigenvector by."
CONCEPTUAL = {
    "kind": "conceptual",
    "confidence": 0.9,
    "evidence": "a kind of vector",
    "evidence_verbatim": True,
    "prerequisite": "",
}
CARELESS = {**CONCEPTUAL, "kind": "careless", "evidence": "", "evidence_verbatim": False}


def _answer(
    score: float,
    text: str = WRONG,
    diagnosis: object = None,
    *,
    kc: uuid.UUID | None = None,
    attempt: uuid.UUID | None = None,
    written: bool = True,
    response: object = None,
    answer_key: object = None,
) -> Answer:
    return Answer(
        event_id=uuid.uuid4(),
        attempt_id=attempt or uuid.uuid4(),
        kc_id=kc or uuid.uuid4(),
        kc_name="Eigenvalues",
        at=datetime(2026, 3, 4, 9),
        question="What is an eigenvalue?",
        written=written,
        response=response or {"text": text},
        answer_key=answer_key,
        score=score,
        diagnosis=diagnosis,
    )


# --- atoms ------------------------------------------------------------------


def test_a_mistake_keeps_the_exact_words_the_cause_and_where_it_came_from() -> None:
    answer = _answer(0.2, diagnosis=CONCEPTUAL)
    (atom,) = note_evidence.atoms_from([answer])
    assert atom["kind"] == "mistake"
    assert "> An eigenvalue is a kind of vector\n> that never changes length." in atom["md"]
    assert "What is an eigenvalue?" in atom["md"] and "4 March 2026" in atom["md"]
    assert "Why it fell short: conceptual" in atom["md"]
    assert "“a kind of vector”" in atom["md"]
    (source,) = atom["provenance"]["evidence"]
    assert source["id"] == str(answer.attempt_id)


@pytest.mark.parametrize(
    ("kind", "words"),
    [("conceptual", "conceptual ("), ("procedural", "procedural ("), ("careless", "careless (")],
)
def test_each_cause_is_named(kind: str, words: str) -> None:
    (atom,) = note_evidence.atoms_from([_answer(0.2, diagnosis={"kind": kind})])
    assert words in atom["md"]


def test_a_choice_shows_what_was_picked_and_never_guesses_a_cause() -> None:
    (atom,) = note_evidence.atoms_from(
        [
            _answer(
                0.0,
                written=False,
                response={"choice": 1},
                answer_key={"choices": ["A scale factor", "A length"], "correct": 0},
            )
        ]
    )
    assert "> A length" in atom["md"]
    assert attempt_text.CAUSE_UNKNOWN in atom["md"]
    assert "A scale factor" not in atom["md"]


def test_an_invented_quote_is_not_shown_as_theirs() -> None:
    made_up = {**CONCEPTUAL, "evidence": "something else", "evidence_verbatim": False}
    (atom,) = note_evidence.atoms_from([_answer(0.2, diagnosis=made_up)])
    assert "something else" not in atom["md"]


def test_nothing_shown_is_not_a_mistake() -> None:
    assert note_evidence.atoms_from([_answer(0.0, diagnosis={"kind": "incomplete"})]) == []
    assert note_evidence.atoms_from([_answer(0.0, text="  ")]) == []


def test_a_good_written_answer_is_their_explanation_and_a_word_is_not() -> None:
    (atom,) = note_evidence.atoms_from([_answer(0.9, RIGHT)])
    assert atom["kind"] == "explanation" and f"> {RIGHT}" in atom["md"]
    assert note_evidence.atoms_from([_answer(1.0, "yes")]) == []
    assert note_evidence.atoms_from([_answer(1.0, RIGHT, written=False)]) == []


def test_one_answer_on_two_ideas_is_quoted_once_per_reason() -> None:
    attempt = uuid.uuid4()
    same = [_answer(0.2, diagnosis=CONCEPTUAL, attempt=attempt) for _ in range(2)]
    (atom,) = note_evidence.atoms_from(same)
    assert len(atom["kc_ids"]) == 2
    other = _answer(0.2, diagnosis=CARELESS, attempt=attempt)
    assert len(note_evidence.atoms_from([same[0], other])) == 2


# --- focus ------------------------------------------------------------------


def _atom(id_: str, kind: str, *kcs: str) -> dict:
    return {"id": id_, "kind": kind, "kc_ids": list(kcs), "md": id_, "provenance": {}}


def _focus(atoms: list[dict], states: Mapping[str, State]) -> tuple[list[str], list[str]]:
    kept, solid = note_evidence.focus(atoms, states)
    return [a["id"] for a in kept], solid


def test_a_solid_idea_shrinks_and_everything_else_stays() -> None:
    atoms = [
        _atom("solid", "concept", "k1"),
        _atom("shared", "concept", "k1", "k2"),
        _atom("weak", "callout", "k2"),
        _atom("untagged", "concept"),
        _atom("mine", "learner", "k1"),
        _atom("mistake", "mistake", "k1"),
    ]
    kept, solid = _focus(atoms, {"k1": State.SOLID, "k2": State.WEAK})
    assert kept == ["shared", "weak", "untagged", "mine"]
    assert solid == ["k1"]
    # It slips: all of it comes back.
    kept, solid = _focus(atoms, {"k1": State.SHAKY, "k2": State.WEAK})
    assert kept == [a["id"] for a in atoms] and solid == []


def test_focus_keeps_the_newest_mistakes_of_an_idea() -> None:
    atoms = [_atom(f"m{i}", "mistake", "k1") for i in range(5)]
    kept, _ = _focus(atoms, {"k1": State.WEAK})
    assert kept == ["m2", "m3", "m4"]


# --- a real note ------------------------------------------------------------

DISTILLED = (
    '{"atoms": [{"kind": "concept", "kc_ids": ["%s"], "md": "Eigenvalues scale."},'
    ' {"kind": "concept", "kc_ids": ["%s"], "md": "Traces add up."}]}'
)


class _Seeded:
    def __init__(self, learner: Learner, topic: Topic, eigen: KC, trace: KC, item: Item) -> None:
        self.learner, self.topic, self.item = learner, topic, item
        self.eigen, self.trace = eigen, trace

    @property
    def distilled(self) -> str:
        return DISTILLED % (self.eigen.id, self.trace.id)


async def _seed(session: AsyncSession) -> _Seeded:
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="Algebra")
    session.add_all([learner, subject])
    await session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="Eigen")
    session.add(topic)
    await session.flush()
    eigen = KC(topic_id=topic.id, slug="a", name="Eigenvalues")
    trace = KC(topic_id=topic.id, slug="b", name="Trace")
    session.add_all([eigen, trace])
    await session.flush()
    item = Item(item_type=ItemType.SHORT, stem="What is an eigenvalue?")
    item.kc_links = [ItemKC(kc_id=eigen.id)]
    session.add(item)
    await session.flush()
    return _Seeded(learner, topic, eigen, trace, item)


async def _record(
    session: AsyncSession,
    seeded: _Seeded,
    learner: Learner,
    score: float,
    text: str,
    diagnosis: dict | None = None,
) -> None:
    await record_observation(
        session,
        Observation(
            learner_id=learner.id,
            kc_weights={seeded.eigen.id: 1.0},
            score=score,
            item_id=seeded.item.id,
            response={"text": text},
            kc_diagnoses={seeded.eigen.id: diagnosis} if diagnosis else None,
        ),
    )
    # ``created_at`` is the transaction's clock, which a whole test shares; a later answer has
    # to look later to the note's cursor.
    mine = LearningEvent.learner_id == learner.id
    latest = await session.scalar(
        select(LearningEvent)
        .where(mine)
        .order_by(LearningEvent.payload["observed_at"].astext.desc())
    )
    count = await session.scalar(select(func.count()).select_from(LearningEvent).where(mine))
    assert latest is not None and count is not None
    latest.created_at += timedelta(seconds=count)
    await session.flush()


async def _set_state(
    session: AsyncSession, seeded: _Seeded, *, ability: float, achieved: datetime | None
) -> None:
    state = await session.scalar(
        select(LearnerKCState).where(
            LearnerKCState.learner_id == seeded.learner.id,
            LearnerKCState.kc_id == seeded.eigen.id,
        )
    )
    assert state is not None
    state.ability, state.uncertainty, state.achieved_at = ability, 0.2, achieved
    await session.flush()


async def test_a_note_holds_the_recorded_mistake_and_its_cause(db_session: AsyncSession) -> None:
    """The spec's own check: seeded events in, the mistakes and causes out."""
    seeded = await _seed(db_session)
    await _record(db_session, seeded, seeded.learner, 0.2, WRONG, CONCEPTUAL)
    llm = fake_llm_client(script=[FakeTurn(text=seeded.distilled), FakeTurn(text="Written up.")])
    view = await notes_svc.refresh_note(db_session, llm, seeded.learner.id, seeded.topic)
    assert view.content_md is not None
    assert view.content_md.startswith("Written up.")
    assert "> An eigenvalue is a kind of vector" in view.content_md
    assert "conceptual (the idea itself needs another look)" in view.content_md
    # The revision keeps it too, whatever a later merge does.
    llm = fake_llm_client(script=[FakeTurn(text='{"no_change": true}')])
    await _record(db_session, seeded, seeded.learner, 0.9, RIGHT)
    view = await notes_svc.refresh_note(db_session, llm, seeded.learner.id, seeded.topic)
    assert view.revision_ordinal == 2, "a new explanation is a revision on its own"
    assert view.content_md is not None
    assert "> An eigenvalue is a kind of vector" in view.content_md
    assert f"> {RIGHT}" in view.content_md


async def test_two_histories_give_two_notes_from_the_same_model_text(
    db_session: AsyncSession,
) -> None:
    seeded = await _seed(db_session)
    other = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    db_session.add(other)
    await db_session.flush()
    await _record(db_session, seeded, seeded.learner, 0.2, WRONG, CONCEPTUAL)
    await _record(db_session, seeded, other, 0.9, RIGHT)
    notes = []
    for learner in (seeded.learner, other):
        llm = fake_llm_client(script=[FakeTurn(text=seeded.distilled), FakeTurn(text="Same.")])
        view = await notes_svc.refresh_note(db_session, llm, learner.id, seeded.topic)
        notes.append(view.content_md or "")
    struggled, explained = notes
    assert "## Where it went wrong" in struggled and "conceptual" in struggled
    assert "## In your own words" in explained and RIGHT in explained
    assert "Where it went wrong" not in explained and RIGHT not in struggled


async def test_the_distiller_is_told_the_cause_and_where_they_stand(
    db_session: AsyncSession,
) -> None:
    seeded = await _seed(db_session)
    await _record(db_session, seeded, seeded.learner, 0.0, WRONG, CARELESS)
    gathered = await notes_svc._gather(
        db_session, seeded.learner.id, seeded.topic, notes_svc.EPOCH, notes_svc.EPOCH
    )
    assert "why it fell short: careless" in gathered.outcomes
    prompt = (
        await notes_svc._topic_context(db_session, seeded.learner.id, seeded.topic)
    ).as_prompt()
    assert f"{seeded.eigen.id}: Eigenvalues (weak)" in prompt
    assert f"{seeded.trace.id}: Trace\n" in prompt + "\n"


async def test_the_focus_view_shrinks_what_is_solid_and_grows_what_slips(
    db_session: AsyncSession,
) -> None:
    seeded = await _seed(db_session)
    learner, topic = seeded.learner, seeded.topic
    await _record(db_session, seeded, learner, 0.2, WRONG, CONCEPTUAL)
    llm = fake_llm_client(script=[FakeTurn(text=seeded.distilled), FakeTurn(text="Everything.")])
    full = await notes_svc.refresh_note(db_session, llm, learner.id, topic)

    # Nothing solid: the views are the same, and the second costs no model call.
    focus = await notes_svc.note_view(db_session, learner.id, topic, "focus")
    assert (focus.content_md, focus.stale, focus.has_focus) == (full.content_md, False, False)

    await _set_state(db_session, seeded, ability=2.0, achieved=NOW + timedelta(minutes=1))
    focus = await notes_svc.note_view(db_session, learner.id, topic, "focus")
    assert focus.stale and focus.has_focus
    llm = fake_llm_client(script=[FakeTurn(text="Just the trace.")])
    focus = await notes_svc.refresh_note(db_session, llm, learner.id, topic, "focus")
    assert not focus.stale
    assert focus.content_md == "Just the trace.\n\n## Solid for now\n\n- Eigenvalues"
    # The full view did not shrink, and neither view replaced the other.
    again = await notes_svc.note_view(db_session, learner.id, topic)
    assert (again.content_md, again.stale) == (full.content_md, False)
    assert len((await db_session.scalars(select(NoteRender))).all()) == 2

    # A later answer goes badly: the idea comes back whole, mistake and all.
    db_session.add(
        LearningEvent(
            learner_id=learner.id,
            kc_id=seeded.eigen.id,
            event_type="observation",
            attempt_id=uuid.uuid4(),
            payload={
                "score": 0.0,
                "observed_at": (NOW + timedelta(days=1)).isoformat(),
                "posterior_ability": 0.1,
                "posterior_uncertainty": 0.4,
                "item_id": str(seeded.item.id),
                "response": {"text": "No idea at all, sorry about that."},
            },
        )
    )
    await _set_state(db_session, seeded, ability=0.1, achieved=NOW + timedelta(minutes=1))
    llm = fake_llm_client(script=[FakeTurn(text=seeded.distilled), FakeTurn(text="Everything.")])
    slipped = await notes_svc.refresh_note(db_session, llm, learner.id, topic, "focus")
    assert slipped.content_md is not None
    assert "Solid for now" not in slipped.content_md
    assert "> An eigenvalue is a kind of vector" in slipped.content_md


async def test_the_learners_own_text_is_never_shortened(db_session: AsyncSession) -> None:
    seeded = await _seed(db_session)
    learner, topic = seeded.learner, seeded.topic
    await _record(db_session, seeded, learner, 0.2, WRONG, CONCEPTUAL)
    llm = fake_llm_client(script=[FakeTurn(text=seeded.distilled), FakeTurn(text="Everything.")])
    await notes_svc.refresh_note(db_session, llm, learner.id, topic)
    await notes_svc.absorb_edit(db_session, llm, learner.id, topic, "My eigenvalue notes.")
    await _set_state(db_session, seeded, ability=2.0, achieved=NOW + timedelta(minutes=1))
    focus = await notes_svc.note_view(db_session, learner.id, topic, "focus")
    assert focus.learner_authored_md == "My eigenvalue notes."
    assert focus.content_md == "My eigenvalue notes." and not focus.stale


async def test_restoring_an_old_note_keeps_mistakes_recorded_since(
    db_session: AsyncSession,
) -> None:
    seeded = await _seed(db_session)
    learner, topic = seeded.learner, seeded.topic
    await _record(db_session, seeded, learner, 0.9, RIGHT)
    llm = fake_llm_client(script=[FakeTurn(text=seeded.distilled), FakeTurn(text="One.")])
    await notes_svc.refresh_note(db_session, llm, learner.id, topic)
    await _record(db_session, seeded, learner, 0.2, WRONG, CONCEPTUAL)
    llm = fake_llm_client(script=[FakeTurn(text='{"no_change": true}'), FakeTurn(text="Two.")])
    await notes_svc.refresh_note(db_session, llm, learner.id, topic)
    llm = fake_llm_client(script=[FakeTurn(text="Back.")])
    view = await notes_svc.restore_revision(db_session, llm, learner.id, topic, 1)
    assert view is not None and view.content_md is not None
    assert view.content_md.startswith("Back.")
    assert "> An eigenvalue is a kind of vector" in view.content_md
