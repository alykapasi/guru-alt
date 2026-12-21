"""Notes orchestration: staleness, catch-up refresh, absorb, restore, format cascade."""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import mastery, note_distill
from app.llm import LLMClient
from app.llm.meter import BudgetExceeded, ProviderUnavailable
from app.llm.providers.fake import FakeProvider, FakeTurn
from app.llm.registry import ModelSpec, fake_llm_client
from app.llm.types import ChatMessage, ChatResponse, ModelRole, ToolDef
from app.models.chat import Conversation, Message
from app.models.knowledge import KC, Subject, Topic
from app.models.learner import Learner
from app.models.learning import LearningEvent
from app.models.note import Note, NoteRevision
from app.models.profile import ProfileDimension
from app.services import notes as notes_svc

ATOMS = [
    {
        "id": "a-1",
        "kind": "concept",
        "kc_ids": [],
        "md": "Vectors add tip-to-tail.",
        "provenance": {},
    }
]
LEARNER_ATOM = {
    "id": "a-L1",
    "kind": "learner",
    "kc_ids": [],
    "md": "My own mnemonic.",
    "provenance": {},
}
RENDERED = "# Vectors\n\nThey add tip-to-tail."


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _distill_then_render(atoms: list[dict]) -> LLMClient:
    """Fake LLM scripted for one refresh: distill reply, then render reply."""
    return fake_llm_client(
        script=[FakeTurn(text=json.dumps({"atoms": atoms})), FakeTurn(text=RENDERED)]
    )


async def _seed(db_session: AsyncSession) -> tuple[Learner, Topic, KC]:
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    db_session.add_all([learner, subject])
    await db_session.flush()
    topic = Topic(subject_id=subject.id, slug=f"t-{uuid.uuid4().hex[:8]}", name="Vectors")
    db_session.add(topic)
    await db_session.flush()
    kc = KC(topic_id=topic.id, slug=f"k-{uuid.uuid4().hex[:8]}", name="Vector addition")
    db_session.add(kc)
    await db_session.flush()
    return learner, topic, kc


async def _add_observation(
    db_session: AsyncSession, learner: Learner, kc: KC, *, score: float = 0.0
) -> None:
    db_session.add(
        LearningEvent(
            learner_id=learner.id,
            kc_id=kc.id,
            event_type="observation",
            payload={
                "score": score,
                "item_id": None,
                "response": {"text": "wrong"},
                "hints_used": 1,
            },
        )
    )
    await db_session.flush()


async def _add_placement_seed(db_session: AsyncSession, learner: Learner, kc: KC) -> None:
    db_session.add(
        LearningEvent(
            learner_id=learner.id,
            kc_id=kc.id,
            event_type="placement_seed",
            payload={"ability": 0.0, "uncertainty": 1.0, "source": "placement"},
        )
    )
    await db_session.flush()


async def _add_self_report(db_session: AsyncSession, learner: Learner, kc: KC) -> None:
    db_session.add(
        LearningEvent(
            learner_id=learner.id,
            kc_id=kc.id,
            event_type=mastery.SELF_REPORT_EVENT,
            attempt_id=uuid.uuid4(),
            payload={"score": 1.0},
        )
    )
    await db_session.flush()


async def _add_message(db_session: AsyncSession, learner: Learner, topic: Topic) -> None:
    conv = Conversation(learner_id=learner.id, subject_id=topic.subject_id)
    db_session.add(conv)
    await db_session.flush()
    db_session.add(
        Message(conversation_id=conv.id, role="assistant", content="Vectors add tip-to-tail.")
    )
    await db_session.flush()


async def test_first_refresh_creates_note_revision_and_render(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    view = await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    assert view.content_md is not None and view.content_md.startswith(RENDERED)
    assert "> wrong" in view.content_md  # the mistake itself, which no model wrote (W10)
    assert view.revision_ordinal == 1
    assert view.stale is False
    note = await notes_svc.get_note(db_session, learner.id, topic.id)
    assert note is not None and note.events_watermark > notes_svc.EPOCH


async def test_message_activity_marks_stale(db_session: AsyncSession) -> None:
    learner, topic, _kc = await _seed(db_session)
    await _add_message(db_session, learner, topic)
    view = await notes_svc.note_view(db_session, learner.id, topic)
    assert view.stale is True and view.content_md is None


async def test_no_activity_is_not_stale_and_refresh_is_noop(db_session: AsyncSession) -> None:
    learner, topic, _kc = await _seed(db_session)
    view = await notes_svc.note_view(db_session, learner.id, topic)
    assert view.stale is False
    # refresh with no activity must not call the LLM at all: a script would raise if consumed
    view = await notes_svc.refresh_note(db_session, fake_llm_client(script=[]), learner.id, topic)
    assert view.content_md is None and view.revision_ordinal is None


async def test_placement_seed_alone_is_not_stale_and_refresh_is_noop(
    db_session: AsyncSession,
) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_placement_seed(db_session, learner, kc)
    view = await notes_svc.note_view(db_session, learner.id, topic)
    assert view.stale is False
    # refresh with only placement_seed activity must not call the LLM: a script would raise if consumed
    view = await notes_svc.refresh_note(db_session, fake_llm_client(script=[]), learner.id, topic)
    assert view.content_md is None and view.revision_ordinal is None
    # sanity: an observation event on the same topic still marks it stale (filter isn't over-broad)
    await _add_observation(db_session, learner, kc)
    view = await notes_svc.note_view(db_session, learner.id, topic)
    assert view.stale is True


async def test_a_flashcard_review_makes_a_topic_worth_redistilling(
    db_session: AsyncSession,
) -> None:
    """The probe that decides *whether* to distill counts a review, even though the sample
    the model is later shown does not (see the exclusion test)."""
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    db_session.add_all([learner, subject])
    await db_session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    db_session.add(topic)
    await db_session.flush()
    kc = KC(topic_id=topic.id, slug="kc", name="KC")
    db_session.add(kc)
    await db_session.flush()
    watermark = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    db_session.add(
        LearningEvent(
            learner_id=learner.id,
            kc_id=kc.id,
            event_type=mastery.SELF_REPORT_EVENT,
            payload={"score": 1.0},
        )
    )
    await db_session.flush()

    assert await notes_svc._has_new_activity(db_session, learner.id, topic, watermark, watermark)


async def test_the_distilled_note_does_not_source_outcomes_from_self_ratings(
    db_session: AsyncSession,
) -> None:
    """A note telling a learner "you struggled with photosynthesis" on the strength of their
    own rating misrepresents them to themselves. The probe that decides *whether* to distill
    still counts the review (see test_a_flashcard_review_makes_a_topic_worth_redistilling);
    the sample the model is shown does not.

    `_Gathered` carries no `events` field — the row-level objects never leave `_gather`. What
    does leave is `refs`: the label -> durable-row map behind the outcome lines the model is
    handed (see test_evidence_is_labelled_so_atoms_can_cite_it), keyed by attempt id. Checking
    which attempt ids appear there is checking exactly what the model gets to see.
    """
    learner = Learner(handle=f"l-{uuid.uuid4().hex[:8]}")
    subject = Subject(slug=f"s-{uuid.uuid4().hex[:8]}", name="S")
    db_session.add_all([learner, subject])
    await db_session.flush()
    topic = Topic(subject_id=subject.id, slug="t", name="T")
    db_session.add(topic)
    await db_session.flush()
    kc = KC(topic_id=topic.id, slug="kc", name="KC")
    db_session.add(kc)
    await db_session.flush()
    watermark = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    attempt_ids = {}
    for event_type in ("observation", mastery.SELF_REPORT_EVENT):
        attempt_id = uuid.uuid4()
        attempt_ids[event_type] = attempt_id
        db_session.add(
            LearningEvent(
                learner_id=learner.id,
                kc_id=kc.id,
                event_type=event_type,
                attempt_id=attempt_id,
                payload={"score": 0.2},
            )
        )
    await db_session.flush()

    gathered = await notes_svc._gather(db_session, learner.id, topic, watermark, watermark)
    attempt_refs = [v["id"] for v in gathered.refs.values() if v["kind"] == "attempt"]
    assert attempt_refs == [str(attempt_ids["observation"])]


class _CountingProvider(FakeProvider):
    """A canned reply that also counts the model calls made through it."""

    def __init__(self, reply: str) -> None:
        super().__init__(reply=reply)
        self.calls = 0

    async def complete(self, **kwargs) -> ChatResponse:
        self.calls += 1
        return await super().complete(**kwargs)


async def test_a_lone_flashcard_review_distills_once_and_then_clears(
    db_session: AsyncSession,
) -> None:
    """The cursor has to consume everything the staleness probe counts.

    The probe reads both attempt kinds; the sample the model is shown reads observations
    alone. Advance the cursor from only what the sample consumed and a topic whose one piece
    of new activity is a flashcard review never clears: ``_has_new_activity`` keeps saying
    yes, ``_gather`` keeps handing the model nothing, and ``NoteView`` auto-refreshes a stale
    note on read — one paid, empty distillation per visit to that note page, forever. Which is
    exactly the flow S54 ships, so it would be the common case, not the edge one.

    The same shape as test_placement_seed_alone_is_not_stale_and_refresh_is_noop, one step
    later: that one keeps an unconsumable event from starting the work, this one makes sure a
    consumable-as-*activity*-only event finishes it.
    """
    learner, topic, kc = await _seed(db_session)
    await _add_self_report(db_session, learner, kc)
    assert (await notes_svc.note_view(db_session, learner.id, topic)).stale is True

    first = _CountingProvider('{"no_change": true}')
    await notes_svc.refresh_note(db_session, _client(first), learner.id, topic)
    assert first.calls == 1  # reviewing is activity: worth one look at the topic

    second = _CountingProvider('{"no_change": true}')
    view = await notes_svc.refresh_note(db_session, _client(second), learner.id, topic)

    assert second.calls == 0  # ...and that look consumed the review, so there is nothing left
    assert view.stale is False


async def test_no_change_advances_watermark_without_revision(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc, score=1.0)
    llm = fake_llm_client('{"no_change": true}')
    view = await notes_svc.refresh_note(db_session, llm, learner.id, topic)
    assert view.stale is False  # watermark advanced past the event
    note = await notes_svc.get_note(db_session, learner.id, topic.id)
    assert note is not None and note.revision_ordinal == 0
    assert note.events_watermark > notes_svc.EPOCH


async def test_distill_failure_keeps_substrate_and_watermark(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    view = await notes_svc.refresh_note(db_session, fake_llm_client("garbage"), learner.id, topic)
    assert view.stale is True  # nothing advanced; retried on next refresh
    assert await notes_svc.get_note(db_session, learner.id, topic.id) is None


async def test_learner_atom_survives_or_merge_rejected(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    note = Note(
        learner_id=learner.id,
        topic_id=topic.id,
        substrate=[*ATOMS, LEARNER_ATOM],
        revision_ordinal=1,
        messages_watermark=notes_svc.EPOCH,
        events_watermark=notes_svc.EPOCH,
    )
    db_session.add(note)
    await (
        db_session.flush()
    )  # assigns note.id (Note.id default is applied at flush, not construction)
    db_session.add(
        NoteRevision(note_id=note.id, ordinal=1, substrate=note.substrate, cause="distill")
    )
    await db_session.flush()
    await _add_observation(db_session, learner, kc)
    # distill reply drops the learner atom -> merge rejected, substrate intact
    view = await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    assert view.stale is True
    refreshed = await notes_svc.get_note(db_session, learner.id, topic.id)
    assert refreshed is not None
    assert any(a["id"] == "a-L1" for a in refreshed.substrate)


async def test_absorb_edit_creates_learner_edit_revision(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    edited_atoms = [*ATOMS, LEARNER_ATOM]
    llm = fake_llm_client(
        script=[FakeTurn(text=json.dumps({"atoms": edited_atoms})), FakeTurn(text=RENDERED)]
    )
    view = await notes_svc.absorb_edit(db_session, llm, learner.id, topic, "my edited note")
    assert view is not None and view.revision_ordinal == 2
    revs = await notes_svc.list_revisions(db_session, learner.id, topic)
    assert [r.cause for r in revs] == ["distill", "learner_edit"]


async def test_restore_copies_forward_as_new_revision(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    llm = fake_llm_client(
        script=[
            FakeTurn(text=json.dumps({"atoms": [*ATOMS, LEARNER_ATOM]})),
            FakeTurn(text=RENDERED),
        ]
    )
    await notes_svc.absorb_edit(db_session, llm, learner.id, topic, "edit")
    view = await notes_svc.restore_revision(
        db_session, fake_llm_client(script=[FakeTurn(text=RENDERED)]), learner.id, topic, 1
    )
    assert view is not None and view.revision_ordinal == 3
    note = await notes_svc.get_note(db_session, learner.id, topic.id)
    assert note is not None and not any(a["kind"] == "learner" for a in note.substrate)


async def test_revision_source_is_mechanical(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    src = await notes_svc.revision_source(db_session, learner.id, topic, 1)
    assert src is not None
    content_md, learner_edit_md = src
    assert "## Concepts" in content_md
    assert learner_edit_md is None  # a distilled revision is not the learner's own writing


async def test_format_cascade(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    # fallback
    view = await notes_svc.note_view(db_session, learner.id, topic)
    assert view.effective_format == note_distill.FALLBACK_FORMAT
    # learned dimension wins over fallback
    db_session.add(
        ProfileDimension(
            learner_id=learner.id,
            key="note_format",
            value="narrative",
            uncertainty=0.2,
            kind="trait",
            source="behavioral",
        )
    )
    await db_session.flush()
    view = await notes_svc.note_view(db_session, learner.id, topic)
    assert view.effective_format == "narrative"
    # explicit choice wins over everything; set_format also renders the new format
    await _add_observation(db_session, learner, kc, score=1.0)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    llm = fake_llm_client(script=[FakeTurn(text="mnemonic render")])
    view = await notes_svc.set_format(db_session, llm, learner.id, topic, "mnemonic")
    assert view.effective_format == "mnemonic" and view.content_md == "mnemonic render"


async def test_conceptual_error_share_biases_worked_examples(db_session: AsyncSession) -> None:
    learner, topic, _kc = await _seed(db_session)
    db_session.add(
        ProfileDimension(
            learner_id=learner.id,
            key="error_type",
            value={"conceptual": 0.6, "procedural": 0.3, "careless": 0.1},
            uncertainty=0.3,
            kind="trait",
            source="behavioral",
        )
    )
    await db_session.flush()
    view = await notes_svc.note_view(db_session, learner.id, topic)
    assert view.effective_format == "worked_examples"


async def test_notes_index(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    entries = await notes_svc.notes_index(db_session, learner.id, topic.subject_id)
    assert len(entries) == 1
    assert entries[0]["topic_id"] == topic.id
    assert entries[0]["has_note"] is False and entries[0]["stale"] is True


# --- S38: per-stream catch-up cursors ---------------------------------------
#
# created_at is server_default=func.now(), i.e. transaction-start time, so rows written
# together share a timestamp. These tests set it explicitly to control ordering.


async def _msg_at(db_session: AsyncSession, learner: Learner, topic: Topic, at: datetime) -> None:
    conv = Conversation(learner_id=learner.id, subject_id=topic.subject_id)
    db_session.add(conv)
    await db_session.flush()
    db_session.add(Message(conversation_id=conv.id, role="user", content="q", created_at=at))
    await db_session.flush()


async def _event_at(db_session: AsyncSession, learner: Learner, kc: KC, at: datetime) -> None:
    db_session.add(
        LearningEvent(
            learner_id=learner.id,
            kc_id=kc.id,
            event_type="observation",
            payload={"score": 1.0, "item_id": None, "response": {"text": "x"}, "hints_used": 0},
            created_at=at,
        )
    )
    await db_session.flush()


async def test_gather_does_not_skip_messages_when_events_run_ahead(
    db_session: AsyncSession, monkeypatch
) -> None:
    """The bug: one watermark advanced to the max across BOTH streams.

    With messages truncated by their limit and an event timestamped later, the shared
    watermark jumped past the unread messages, skipping them permanently.
    """
    learner, topic, kc = await _seed(db_session)
    base = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(3):  # 3 messages, limit will be 2
        await _msg_at(db_session, learner, topic, base + timedelta(minutes=i))
    await _event_at(db_session, learner, kc, base + timedelta(hours=1))  # later than every message

    monkeypatch.setattr(get_settings(), "note_distill_max_messages", 2)
    monkeypatch.setattr(get_settings(), "note_distill_max_outcome_events", 50)
    gathered = await notes_svc._gather(
        db_session, learner.id, topic, notes_svc.EPOCH, notes_svc.EPOCH
    )

    # the third message is still pending: its cursor must not pass it
    assert gathered.messages_watermark < base + timedelta(minutes=2)
    # the event stream, fully consumed, advances independently
    assert gathered.events_watermark == base + timedelta(hours=1)


async def test_gather_leaves_a_split_timestamp_group_for_the_next_pass(
    db_session: AsyncSession, monkeypatch
) -> None:
    """A multi-KC answer writes several events with one timestamp; a page must not split it."""
    learner, topic, kc = await _seed(db_session)
    base = datetime(2026, 1, 1, 12, 0, 0)
    await _event_at(db_session, learner, kc, base)
    await _event_at(db_session, learner, kc, base + timedelta(minutes=5))  # tied pair
    await _event_at(db_session, learner, kc, base + timedelta(minutes=5))

    monkeypatch.setattr(get_settings(), "note_distill_max_outcome_events", 2)
    gathered = await notes_svc._gather(
        db_session, learner.id, topic, notes_svc.EPOCH, notes_svc.EPOCH
    )

    # stops below the tied group so both of its rows are read together next time
    assert gathered.events_watermark == base


async def test_gather_advances_both_cursors_when_nothing_is_truncated(
    db_session: AsyncSession,
) -> None:
    learner, topic, kc = await _seed(db_session)
    base = datetime(2026, 1, 1, 12, 0, 0)
    await _msg_at(db_session, learner, topic, base)
    await _event_at(db_session, learner, kc, base + timedelta(minutes=1))

    gathered = await notes_svc._gather(
        db_session, learner.id, topic, notes_svc.EPOCH, notes_svc.EPOCH
    )

    assert gathered.messages_watermark == base
    assert gathered.events_watermark == base + timedelta(minutes=1)


async def test_refresh_stays_stale_while_truncated_activity_remains(
    db_session: AsyncSession, monkeypatch
) -> None:
    """End-to-end: a backlog bigger than one page leaves the note stale, not silently done."""
    learner, topic, kc = await _seed(db_session)
    base = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(3):
        await _msg_at(db_session, learner, topic, base + timedelta(minutes=i))
    await _event_at(db_session, learner, kc, base + timedelta(hours=1))

    monkeypatch.setattr(get_settings(), "note_distill_max_messages", 2)
    view = await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)

    assert view.stale is True  # the unread third message is still waiting


# --- the merge knows which topic it is for (S39) ------------------------------


class _PromptRecordingProvider(FakeProvider):
    """Records every user prompt the notes role is given."""

    def __init__(self, prompts: list[str], *, script: list[FakeTurn]) -> None:
        super().__init__(script=script)
        self._prompts = prompts

    async def complete(
        self,
        *,
        model: str,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[ToolDef] | None = None,
    ) -> ChatResponse:
        self._prompts.append(str(messages[-1].content))
        return await super().complete(
            model=model, messages=messages, system=system, max_tokens=max_tokens, tools=tools
        )


def _recording_llm(prompts: list[str], atoms: list[dict]) -> LLMClient:
    provider = _PromptRecordingProvider(
        prompts, script=[FakeTurn(text=json.dumps({"atoms": atoms})), FakeTurn(text=RENDERED)]
    )
    return LLMClient(
        {"fake": provider}, {role: ModelSpec(provider="fake", model="fake-1") for role in ModelRole}
    )


async def test_the_distill_prompt_names_the_topic_and_its_kcs(db_session: AsyncSession) -> None:
    """Transcripts are gathered subject-wide, so the merge has to be told what it is filing.

    Without this the prompt said "this topic" and never named one — and on an empty note the
    atom list carried no hint either, so a conversation about one topic could be filed into
    every sibling topic's note.
    """
    learner, topic, kc = await _seed(db_session)
    await _add_message(db_session, learner, topic)
    prompts: list[str] = []

    await notes_svc.refresh_note(db_session, _recording_llm(prompts, ATOMS), learner.id, topic)

    distill_prompt = prompts[0]
    assert "'Vectors'" in distill_prompt  # the topic, by name
    assert str(kc.id) in distill_prompt and "Vector addition" in distill_prompt  # its KC catalog
    assert "whole subject" in distill_prompt  # the transcript's scope is stated, not implied


async def test_evidence_is_labelled_so_atoms_can_cite_it(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_message(db_session, learner, topic)
    await _add_observation(db_session, learner, kc)
    prompts: list[str] = []

    await notes_svc.refresh_note(db_session, _recording_llm(prompts, ATOMS), learner.id, topic)

    distill_prompt = prompts[0]
    assert "[m1] assistant: Vectors add tip-to-tail." in distill_prompt
    assert "[o1] KC 'Vector addition': score=0.0" in distill_prompt


async def test_stored_atoms_only_reference_evidence_that_was_supplied(
    db_session: AsyncSession,
) -> None:
    """The model cites transient labels; what is stored is the durable row behind them."""
    learner, topic, _kc = await _seed(db_session)
    await _add_message(db_session, learner, topic)
    message_id = await db_session.scalar(select(Message.id))
    cited = [{**ATOMS[0], "provenance": {"refs": ["m1", "m404"]}}]

    await notes_svc.refresh_note(db_session, _distill_then_render(cited), learner.id, topic)

    note = await notes_svc.get_note(db_session, learner.id, topic.id)
    assert note is not None
    assert note.substrate[0]["provenance"] == {
        "evidence": [{"kind": "message", "id": str(message_id)}]
    }


# --- a render that cannot be trusted never becomes the note ------------------------------------


class _BrokenRender(FakeProvider):
    """Distils normally, then fails on the render call."""

    def __init__(self, atoms: list[dict]) -> None:
        super().__init__(reply=json.dumps({"atoms": atoms}))
        self._calls = 0

    async def complete(self, **kwargs) -> ChatResponse:
        self._calls += 1
        if self._calls > 1:
            raise RuntimeError("provider is down")
        return await super().complete(**kwargs)


def _client(provider: FakeProvider) -> LLMClient:
    return LLMClient({"fake": provider}, {r: ModelSpec("fake", "fake-1") for r in ModelRole})


async def test_a_provider_failure_during_render_still_leaves_a_readable_note(
    db_session: AsyncSession,
) -> None:
    """The substrate is the note; a render is a projection of it, and a failed projection is
    not a reason to show the learner nothing."""
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)

    view = await notes_svc.refresh_note(
        db_session, _client(_BrokenRender(ATOMS)), learner.id, topic
    )

    assert view.revision_ordinal == 1  # the revision was not lost with the render
    assert "Vectors add tip-to-tail." in (view.content_md or "")


async def test_an_empty_render_does_not_become_the_learners_note(
    db_session: AsyncSession,
) -> None:
    """Free-text markdown has no parse step to fail, so an empty reply used to be cached."""
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)

    llm = fake_llm_client(
        script=[FakeTurn(text=json.dumps({"atoms": ATOMS})), FakeTurn(text="   \n ")]
    )
    view = await notes_svc.refresh_note(db_session, llm, learner.id, topic)

    assert (view.content_md or "").strip() != ""
    assert "Vectors add tip-to-tail." in (view.content_md or "")


async def test_edit_is_exact_without_model_reinterpretation(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    typed = "# 私の notes 🧠\n\n2. β before \u03b1  \n1. e\u0301 ≠ é\n\n```py\nx = '<raw>'\n```\n\n"
    view = await notes_svc.absorb_edit(
        db_session,
        fake_llm_client('{"atoms": []}'),
        learner.id,
        topic,
        typed,
        expected_revision_ordinal=1,
    )
    assert view is not None
    assert view.content_md == typed


async def test_private_topic_cannot_generate_another_learners_notes(
    db_session: AsyncSession,
) -> None:
    import pytest

    owner, topic, _kc = await _seed(db_session)
    subject = await db_session.get(Subject, topic.subject_id)
    assert subject is not None
    subject.owner_learner_id = owner.id
    stranger = Learner(handle=f"other-{uuid.uuid4().hex[:8]}")
    db_session.add(stranger)
    await db_session.flush()
    with pytest.raises(PermissionError):
        await notes_svc.refresh_note(db_session, fake_llm_client(script=[]), stranger.id, topic)


async def test_catchup_keeps_exact_edit_and_records_suggestions(db_session: AsyncSession) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    typed = "# e\u0301 手書き 🧠\n\n- second  \n- first\n\n"
    await notes_svc.absorb_edit(db_session, fake_llm_client(script=[]), learner.id, topic, typed)
    await _event_at(db_session, learner, kc, _now() + timedelta(seconds=1))
    changed = [
        {**ATOMS[0], "md": "A proposed rewording."},
        {**ATOMS[0], "id": "a-new", "md": "New learning."},
    ]
    view = await notes_svc.refresh_note(
        db_session, _distill_then_render(changed), learner.id, topic
    )
    assert view.learner_authored_md == typed
    assert (view.content_md or "").startswith(typed)
    assert "Automatic additions" in (view.generated_md or "")
    assert "Suggested updates" in (view.generated_md or "")
    assert "New learning." in (view.generated_md or "")
    assert "A proposed rewording." in (view.generated_md or "")
    source = await notes_svc.revision_source(db_session, learner.id, topic, 3)
    assert source is not None and source[0].startswith(typed)
    restored = await notes_svc.restore_revision(
        db_session, fake_llm_client(script=[]), learner.id, topic, 2, expected_revision_ordinal=3
    )
    assert restored is not None and restored.content_md == typed
    assert restored.generated_md == ""


async def test_catchup_discards_result_if_an_edit_wins_during_model_call(
    db_session: AsyncSession, monkeypatch
) -> None:
    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    await _event_at(db_session, learner, kc, _now() + timedelta(seconds=1))
    note = await notes_svc.get_note(db_session, learner.id, topic.id)
    assert note is not None
    old_cursor = note.events_watermark
    original_distill = note_distill.distill

    async def edit_then_return(*args, **kwargs):
        # Independent identity map on the same fixture transaction simulates an edit
        # committing while this refresh retains the old Note object across its model call.
        async with AsyncSession(
            bind=db_session.bind, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as other:
            saved = await notes_svc.absorb_edit(
                other,
                fake_llm_client(script=[]),
                learner.id,
                topic,
                "exact winner 🧠\n",
                expected_revision_ordinal=1,
            )
            assert saved is not None
        return await original_distill(*args, **kwargs)

    monkeypatch.setattr(note_distill, "distill", edit_then_return)
    view = await notes_svc.refresh_note(
        db_session, _distill_then_render([{**ATOMS[0], "md": "stale rewrite"}]), learner.id, topic
    )
    assert view.revision_ordinal == 2
    assert view.content_md == "exact winner 🧠\n"
    assert view.stale is True
    assert note.events_watermark == old_cursor
    assert [rev.cause for rev in await notes_svc.list_revisions(db_session, learner.id, topic)] == [
        "distill",
        "learner_edit",
    ]


async def test_provider_outage_during_catchup_preserves_exact_authored_note(
    db_session: AsyncSession,
) -> None:
    class UnavailableProvider(FakeProvider):
        async def complete(self, **kwargs) -> ChatResponse:
            raise RuntimeError("offline provider outage")

    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner.id, topic)
    typed = "# exact 🧠\n\n\tkeep these spaces  \n"
    await notes_svc.absorb_edit(db_session, fake_llm_client(script=[]), learner.id, topic, typed)
    await _event_at(db_session, learner, kc, _now() + timedelta(seconds=1))
    view = await notes_svc.refresh_note(
        db_session, _client(UnavailableProvider()), learner.id, topic
    )
    assert view.content_md == typed and view.stale is True
    assert view.revision_ordinal == 2
    source = await notes_svc.revision_source(db_session, learner.id, topic, 2)
    assert source == (typed, typed)


async def test_the_learners_setting_sits_between_the_note_and_the_inference(
    db_session: AsyncSession,
) -> None:
    """The note's own format > the learner's setting (S02) > the inferred format."""
    from app.services import preferences

    learner, topic, kc = await _seed(db_session)
    learner_id = learner.id
    db_session.add(
        ProfileDimension(
            learner_id=learner_id,
            key="note_format",
            value="mnemonic",
            uncertainty=0.2,
            kind="trait",
            source="behavioral",
        )
    )
    await db_session.flush()
    assert (await notes_svc.note_view(db_session, learner_id, topic)).effective_format == "mnemonic"

    await preferences.set_preference(
        db_session, learner_id, "note_format", "narrative", subject_id=topic.subject_id
    )
    assert (
        await notes_svc.note_view(db_session, learner_id, topic)
    ).effective_format == "narrative"

    await _add_observation(db_session, learner, kc)
    await notes_svc.refresh_note(db_session, _distill_then_render(ATOMS), learner_id, topic)
    llm = fake_llm_client(script=[FakeTurn(text="worked render")])
    view = await notes_svc.set_format(db_session, llm, learner_id, topic, "worked_examples")
    assert view.effective_format == "worked_examples"


# --- a refused call (S47) --------------------------------------------------------------------


class _RefusedRender(_BrokenRender):
    """Distils normally, then the render is refused by the spend guard."""

    async def complete(self, **kwargs) -> ChatResponse:
        self._calls += 1
        if self._calls > 1:
            raise BudgetExceeded("learner")
        return await FakeProvider.complete(self, **kwargs)


async def test_a_refused_render_is_shown_but_not_kept(db_session: AsyncSession) -> None:
    """The fallback is readable today; caching it would keep it after the limit resets."""
    from app.models.note import NoteRender

    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)

    view = await notes_svc.refresh_note(
        db_session, _client(_RefusedRender(ATOMS)), learner.id, topic
    )

    assert "Vectors add tip-to-tail." in (view.content_md or "")
    assert (await db_session.scalars(select(NoteRender))).all() == []


class _DroppedRender(_BrokenRender):
    """Distils normally, then the provider is down for the render (S49)."""

    async def complete(self, **kwargs) -> ChatResponse:
        self._calls += 1
        if self._calls > 1:
            raise ProviderUnavailable("down")
        return await FakeProvider.complete(self, **kwargs)


async def test_a_render_the_provider_dropped_is_shown_but_not_kept(
    db_session: AsyncSession,
) -> None:
    """Cached, the fallback would stand in for a real render after the provider is back."""
    from app.models.note import NoteRender

    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)

    view = await notes_svc.refresh_note(
        db_session, _client(_DroppedRender(ATOMS)), learner.id, topic
    )

    assert "Vectors add tip-to-tail." in (view.content_md or "")
    assert (await db_session.scalars(select(NoteRender))).all() == []


async def test_a_refused_distill_says_why(db_session: AsyncSession) -> None:
    class Refused(FakeProvider):
        async def complete(self, **kwargs) -> ChatResponse:
            raise BudgetExceeded("learner")

    learner, topic, kc = await _seed(db_session)
    await _add_observation(db_session, learner, kc)

    with pytest.raises(BudgetExceeded):
        await notes_svc.refresh_note(db_session, _client(Refused()), learner.id, topic)
