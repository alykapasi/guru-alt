"""Notes orchestration: staleness, catch-up distillation, edits, history (Phase 8).

Owns transactions and cost logging; all model-reply handling lives in
``app/learning/note_distill.py``. GET-path functions (``note_view``, ``notes_index``) are
pure reads — the work happens behind explicit refresh/edit calls, avoiding the
"GET with generation side-effects" compromise the reviews-due endpoint had to accept.
"""

import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import attempt_text, mastery, note_distill, note_evidence
from app.learning.note_distill import FALLBACK_FORMAT, FORMATS
from app.learning.understanding import State
from app.llm import LLMClient
from app.llm.attribution import metered
from app.llm.meter import CallRefused
from app.models.assessment import RUBRIC_GRADABLE, Item
from app.models.chat import Conversation, Message
from app.models.knowledge import KC, Subject, Topic
from app.models.learning import LearningEvent
from app.models.note import WATERMARK_EPOCH, Note, NoteRender, NoteRevision
from app.models.profile import ProfileDimension
from app.services import analytics as analytics_svc
from app.services import knowledge as knowledge_svc
from app.services import preferences as preferences_svc

log = structlog.get_logger(__name__)

EPOCH = WATERMARK_EPOCH

View = Literal["full", "focus"]
"""``full`` keeps everything covered. ``focus`` shortens what is solid (W10)."""

FULL = "full"


@dataclass(frozen=True)
class NoteView:
    """What the API returns for a note in any state (including 'no note yet')."""

    topic_id: uuid.UUID
    topic_name: str
    content_md: str | None
    format: str | None
    effective_format: str
    stale: bool
    revision_ordinal: int | None
    updated_at: datetime | None
    learner_authored_md: str | None = None
    generated_md: str | None = None
    # Whether the two views differ: some idea in the note is solid, or has more past answers
    # than the focus view shows.
    has_focus: bool = False


def _now() -> datetime:
    # Naive UTC on purpose: LearningEvent/Message.created_at are tz-naive columns; a tz-aware
    # comparison crashes asyncpg (see app/services/analytics.py). Do not "fix" to tz-aware.
    return datetime.now(UTC).replace(tzinfo=None)


async def get_note(
    session: AsyncSession, learner_id: uuid.UUID, topic_id: uuid.UUID
) -> Note | None:
    return await session.scalar(
        select(Note).where(Note.learner_id == learner_id, Note.topic_id == topic_id)
    )


async def _require_visible_topic(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic
) -> None:
    try:
        await knowledge_svc.require_visible_topic(session, topic.id, learner_id)
    except knowledge_svc.NotVisible as exc:
        raise PermissionError("topic not found") from exc


async def _locked_note(session: AsyncSession, note: Note) -> Note:
    current = await session.scalar(
        select(Note)
        .where(Note.id == note.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert current is not None
    return current


async def _dimension_value(session: AsyncSession, learner_id: uuid.UUID, key: str) -> object:
    dim = await session.scalar(
        select(ProfileDimension).where(
            ProfileDimension.learner_id == learner_id, ProfileDimension.key == key
        )
    )
    return dim.value if dim is not None else None


async def _format_inputs(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> tuple[object, object, object]:
    """The subject-wide values the format cascade reads: the learner's setting (S02), the
    learned dimension, and the conceptual-error share.

    Split out so a caller handling many topics fetches them once rather than once per topic —
    they cannot differ between topics of one subject (S62).
    """
    preferred = (await preferences_svc.values_for(session, learner_id, subject_id))["note_format"]
    learned = await _dimension_value(session, learner_id, "note_format")
    errors = await _dimension_value(session, learner_id, "error_type")
    return preferred, learned, errors.get("conceptual", 0) if isinstance(errors, dict) else None


def _format_from(note: Note | None, preferred: object, learned: object, conceptual: object) -> str:
    """The cascade itself, over values already in hand: the note's own choice > the learner's
    setting > learned dimension > heuristic > outline."""
    if note is not None and note.format:
        return note.format
    # "auto" is not a format, so an unset setting falls through.
    if isinstance(preferred, str) and preferred in FORMATS:
        return preferred
    if isinstance(learned, str) and learned in FORMATS:
        return learned
    # Heuristic: a majority-conceptual error profile benefits from example-led notes.
    if isinstance(conceptual, int | float) and conceptual >= 0.5:
        return "worked_examples"
    return FALLBACK_FORMAT


async def effective_format(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic, note: Note | None
) -> str:
    """The cascade: the note's own choice > setting > learned dimension > heuristic > outline."""
    if note is not None and note.format:
        return note.format
    return _format_from(note, *await _format_inputs(session, learner_id, topic.subject_id))


def _cursors(note: Note | None) -> tuple[datetime, datetime]:
    """This note's (messages, events) cursors — EPOCH for a note that does not exist yet."""
    if note is None:
        return EPOCH, EPOCH
    return note.messages_watermark, note.events_watermark


async def _has_new_activity(
    session: AsyncSession,
    learner_id: uuid.UUID,
    topic: Topic,
    messages_watermark: datetime,
    events_watermark: datetime,
) -> bool:
    kc_ids = select(KC.id).where(KC.topic_id == topic.id).scalar_subquery()
    event = await session.scalar(
        select(LearningEvent.id)
        .where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.kc_id.in_(kc_ids),
            LearningEvent.created_at > events_watermark,
            # Both kinds: reviewing flashcards is new activity worth distilling from.
            LearningEvent.event_type.in_(mastery.ATTEMPT_EVENTS),
        )
        .limit(1)
    )
    if event is not None:
        return True
    message = await session.scalar(
        select(Message.id)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(
            Conversation.learner_id == learner_id,
            Conversation.subject_id == topic.subject_id,
            Message.created_at > messages_watermark,
        )
        .limit(1)
    )
    return message is not None


@dataclass(frozen=True)
class _Shown:
    """What one view shows of a note: the atoms a model may write up, the ones it may not touch,
    and the names of the solid ideas shortened to a line."""

    written: list[dict]
    evidence: list[dict]
    solid: list[str]
    selection: str
    """``NoteRender.selection`` for ``written``."""

    @property
    def atoms(self) -> list[dict]:
        return [*self.written, *self.evidence]

    def compose(self, written_md: str) -> str:
        parts = [
            written_md,
            note_distill.mechanical_render(self.evidence),
            note_evidence.solid_md(self.solid),
        ]
        return "\n\n".join(part for part in parts if part)


async def _states(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic
) -> tuple[dict[str, State], dict[str, str]]:
    """Where the learner stands on each of the topic's components, and what each is called."""
    kcs = (await session.scalars(select(KC).where(KC.topic_id == topic.id).order_by(KC.slug))).all()
    reads = await analytics_svc.kc_reads(session, learner_id, kcs, now=datetime.now(UTC))
    return (
        {str(kc.id): reads[kc.id].state for kc in kcs},
        {str(kc.id): kc.name for kc in kcs},
    )


async def _shown(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic, atoms: list[dict], view: View
) -> _Shown:
    """The part of ``atoms`` that ``view`` shows."""
    everything = [a for a in atoms if not note_evidence.is_evidence(a)]
    solid: list[str] = []
    if view == "focus":
        states, names = await _states(session, learner_id, topic)
        atoms, shortened = note_evidence.focus(atoms, states)
        solid = [names[kc] for kc in shortened]
    written = [a for a in atoms if not note_evidence.is_evidence(a)]
    ids = "|".join(a["id"] for a in written)
    return _Shown(
        written=written,
        evidence=[a for a in atoms if note_evidence.is_evidence(a)],
        solid=solid,
        selection=(
            FULL
            if len(written) == len(everything)
            else hashlib.sha256(ids.encode()).hexdigest()[:16]
        ),
    )


async def _current_render(
    session: AsyncSession, note: Note, note_format: str, shown: _Shown
) -> NoteRender | None:
    return await session.scalar(
        select(NoteRender).where(
            NoteRender.note_id == note.id,
            NoteRender.revision_ordinal == note.revision_ordinal,
            NoteRender.format == note_format,
            NoteRender.selection == shown.selection,
        )
    )


async def _needs_render(session: AsyncSession, note: Note, fmt: str, shown: _Shown) -> bool:
    """Whether a view has text for a model to write up and no copy of it. The learner's own
    text is shown as they wrote it, so it never does."""
    if note.revision_ordinal == 0 or note.learner_authored_md is not None or not shown.written:
        return False
    return await _current_render(session, note, fmt, shown) is None


def _unincorporated(atoms: list[dict], baseline: dict) -> list[dict]:
    """The atoms a learner's own text does not carry yet: new since they last took the generated
    note in, or changed since."""
    return [a for a in atoms if baseline.get(a["id"]) != a["md"]]


def _surrounding(atoms: list[dict], baseline: dict) -> str:
    changed = _unincorporated(atoms, baseline)
    additions = [a for a in changed if a["id"] not in baseline]
    suggestions = [a for a in changed if a["id"] in baseline]
    parts = []
    if additions:
        parts.append("## Automatic additions\n\n" + note_distill.mechanical_render(additions))
    if suggestions:
        parts.append(
            "## Suggested updates to your notes\n\n" + note_distill.mechanical_render(suggestions)
        )
    return "\n\n".join(parts)


def _compose(authored: str | None, generated: str) -> str:
    if authored is None:
        return generated
    return authored + ("\n\n" + generated if generated else "")


async def _view(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic, note: Note | None, view: View
) -> NoteView:
    fmt = await effective_format(session, learner_id, topic, note)
    content = generated = authored = None
    stale = await _has_new_activity(session, learner_id, topic, *_cursors(note))
    has_focus = False
    if note is not None and note.revision_ordinal > 0:
        authored = note.learner_authored_md
        # Only what surrounds the learner's own text is ever shortened, never the text.
        atoms = (
            note.substrate
            if authored is None
            else _unincorporated(note.substrate, note.authored_baseline)
        )
        focus = await _shown(session, learner_id, topic, atoms, "focus")
        has_focus = len(focus.atoms) < len(atoms)
        shown = focus if view == "focus" else await _shown(session, learner_id, topic, atoms, view)
        if authored is None:
            render_row = await _current_render(session, note, fmt, shown)
            # No render kept for this revision and format (a refused render, S47, keeps none):
            # the substrate is the note, so show its plain rendering rather than nothing.
            content = generated = shown.compose(
                render_row.content_md
                if render_row is not None
                else note_distill.mechanical_render(shown.written)
            )
        else:
            generated = "\n\n".join(
                part
                for part in (
                    _surrounding(shown.atoms, note.authored_baseline),
                    note_evidence.solid_md(shown.solid),
                )
                if part
            )
            content = _compose(authored, generated)
        # Render-failure recovery, and a focus view whose ideas have moved (W10).
        stale = stale or await _needs_render(session, note, fmt, shown)
    return NoteView(
        topic_id=topic.id,
        topic_name=topic.name,
        content_md=content,
        format=note.format if note is not None else None,
        effective_format=fmt,
        stale=stale,
        revision_ordinal=(
            note.revision_ordinal if note is not None and note.revision_ordinal > 0 else None
        ),
        updated_at=note.updated_at if note is not None else None,
        learner_authored_md=authored,
        generated_md=generated,
        has_focus=has_focus,
    )


async def note_view(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic, view: View = "full"
) -> NoteView:
    """Pure read — never calls a model, never writes."""
    await _require_visible_topic(session, learner_id, topic)
    note = await get_note(session, learner_id, topic.id)
    return await _view(session, learner_id, topic, note, view)


@dataclass(frozen=True)
class _Gathered:
    transcript: str
    outcomes: str
    refs: dict[str, dict]
    """The bracketed labels used in ``transcript``/``outcomes`` -> the durable row behind each,
    so a reference the model cites can be resolved to something that outlives the prompt."""
    evidence: list[dict]
    """The learner's mistakes and explanations among the outcomes, as atoms (W10)."""
    messages_watermark: datetime
    events_watermark: datetime


def _advance(rows: Sequence[Any], limit: int, current: datetime) -> tuple[list[Any], datetime]:
    """Trim one fetched page to a safe boundary and return its new cursor.

    Rows arrive ordered by ``created_at`` with one extra row fetched, so ``len(rows) > limit``
    means more activity is waiting. Two rules keep a cursor from stepping over unread rows:

    * A page that ends mid-timestamp drops that trailing group — ``created_at`` is
      transaction-start time, so one answer tagged to several KCs writes several events at the
      identical instant, and a ``> watermark`` cursor landing inside that group would skip its
      remainder forever. The group is left whole for the next pass.
    * The cursor only ever advances to a row this page actually consumed, never to the newest
      row in some *other* stream.
    """
    if len(rows) <= limit:
        return list(rows), max((r.created_at for r in rows), default=current)
    page = list(rows[:limit])
    boundary = page[-1].created_at
    if rows[limit].created_at > boundary:
        return page, boundary  # the page happens to end on a complete group
    trimmed = [r for r in page if r.created_at < boundary]
    if trimmed:
        return trimmed, trimmed[-1].created_at
    log.warning(  # one instant holds more rows than a whole page; taking it splits the group
        "notes.same_timestamp_group_exceeds_page", limit=limit, at=boundary.isoformat()
    )
    return page, boundary


async def _gather(
    session: AsyncSession,
    learner_id: uuid.UUID,
    topic: Topic,
    messages_watermark: datetime,
    events_watermark: datetime,
) -> _Gathered:
    settings = get_settings()
    kcs = (await session.scalars(select(KC).where(KC.topic_id == topic.id))).all()
    kc_names = {kc.id: kc.name for kc in kcs}

    # Paged over both attempt kinds, then narrowed to observations. The page and the sample are
    # deliberately different sets: the cursor has to consume everything the staleness probe
    # counts (``_has_new_activity`` reads ``ATTEMPT_EVENTS``), or a topic whose only new activity
    # is a flashcard review stays stale forever and re-distills — emptily, and at a model's
    # price — on every visit to its note page. What the model is *shown* is still graded
    # observations alone: a self-rating may ask for help, but it may not make a claim (S56).
    events = (
        await session.scalars(
            select(LearningEvent)
            .where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.kc_id.in_(list(kc_names)),
                LearningEvent.created_at > events_watermark,
                LearningEvent.event_type.in_(mastery.ATTEMPT_EVENTS),
            )
            .order_by(LearningEvent.created_at)
            .limit(settings.note_distill_max_outcome_events + 1)
        )
    ).all()
    events, new_events_watermark = _advance(
        events, settings.note_distill_max_outcome_events, events_watermark
    )
    events = [e for e in events if e.event_type == "observation"]

    item_ids = {uuid.UUID(e.payload["item_id"]) for e in events if e.payload.get("item_id")}
    items: dict[uuid.UUID, Item] = {}
    if item_ids:
        rows = (await session.scalars(select(Item).where(Item.id.in_(item_ids)))).all()
        items = {item.id: item for item in rows}

    # Each line is labelled so an atom can cite the evidence it came from, and each label maps
    # back to a durable row — an attempt id here, a message id below.
    refs: dict[str, dict] = {}
    outcome_lines: list[str] = []
    answers: list[note_evidence.Answer] = []
    for n, event in enumerate(events, start=1):
        label = f"o{n}"
        refs[label] = {
            "kind": "attempt",
            "id": str(event.attempt_id or event.id),
            "kc_id": str(event.kc_id) if event.kc_id else None,
        }
        kc_name = kc_names.get(event.kc_id, "?")
        line = f"[{label}] KC '{kc_name}': score={event.payload.get('score')}, hints={event.payload.get('hints_used', 0)}"
        item_id = event.payload.get("item_id")
        item = items.get(uuid.UUID(item_id)) if item_id else None
        if item is not None:
            line += f"; question: {item.stem!r}"
        if event.payload.get("response") is not None:
            line += f"; their answer: {event.payload['response']!r}"
        cause = attempt_text.cause_text(event.payload.get("diagnosis"))
        if cause is not None:
            line += f"; why it fell short: {cause}"
        outcome_lines.append(line)
        if event.kc_id is not None and event.payload.get("score") is not None:
            answers.append(
                note_evidence.Answer(
                    event_id=event.id,
                    attempt_id=event.attempt_id or event.id,
                    kc_id=event.kc_id,
                    kc_name=kc_name,
                    at=event.created_at,
                    question=item.stem if item is not None else None,
                    written=item is not None and item.item_type in RUBRIC_GRADABLE,
                    response=event.payload.get("response"),
                    answer_key=item.answer_key if item is not None else None,
                    score=float(event.payload["score"]),
                    diagnosis=event.payload.get("diagnosis"),
                )
            )

    messages = (
        await session.scalars(
            select(Message)
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Conversation.learner_id == learner_id,
                Conversation.subject_id == topic.subject_id,
                Message.created_at > messages_watermark,
            )
            .order_by(Message.created_at)
            .limit(settings.note_distill_max_messages + 1)
        )
    ).all()
    messages, new_messages_watermark = _advance(
        messages, settings.note_distill_max_messages, messages_watermark
    )
    transcript_lines: list[str] = []
    for n, message in enumerate(messages, start=1):
        label = f"m{n}"
        refs[label] = {"kind": "message", "id": str(message.id)}
        transcript_lines.append(f"[{label}] {message.role}: {message.content}")

    return _Gathered(
        transcript="\n".join(transcript_lines),
        outcomes="\n".join(outcome_lines),
        refs=refs,
        evidence=note_evidence.atoms_from(answers),
        messages_watermark=new_messages_watermark,
        events_watermark=new_events_watermark,
    )


async def _topic_context(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic
) -> note_distill.TopicContext:
    """Name the topic and enumerate its KCs for the merge prompt, with where the learner stands.

    The transcript spans the whole subject (messages are not topic-tagged), so without this the
    model was asked to keep a note about "this topic" with nothing identifying it.
    """
    subject = await session.get(Subject, topic.subject_id)
    states, names = await _states(session, learner_id, topic)
    return note_distill.TopicContext(
        name=topic.name,
        subject_name=subject.name if subject is not None else "?",
        description=topic.description,
        kcs=tuple(names.items()),
        standing={kc: state.value for kc, state in states.items() if state is not State.UNTESTED},
    )


@metered("note_distillation", learner="learner_id")
async def _render_if_needed(
    session: AsyncSession,
    llm: LLMClient,
    learner_id: uuid.UUID,
    topic: Topic,
    note: Note,
    view: View,
) -> bool:
    """Write up what ``view`` shows, if there is no copy of it. Whether anything was kept.

    The substrate is the note; a render is a projection of it. So a failed, empty or severed
    render is never a reason for a learner to be shown a blank or half a note — the
    deterministic ``mechanical_render`` of the same atoms is always available and always
    complete. It reads plainer, and it is the whole note.
    """
    fmt = await effective_format(session, learner_id, topic, note)
    shown = await _shown(session, learner_id, topic, note.substrate, view)
    if not await _needs_render(session, note, fmt, shown):
        return False
    content: str | None = None
    try:
        content, _usage = await note_distill.render(llm, atoms=shown.written, note_format=fmt)
    except CallRefused:
        # Over a usage limit (S47): ``_view`` shows the readable fallback, but it is not kept —
        # cached, it would outlive the limit and stand in for a real render for good.
        return False
    except Exception as exc:
        # A provider outage must not cost the learner the revision this render belongs to.
        log.warning("notes.render_failed", note_id=str(note.id), error=str(exc), exc_info=True)
    if content is None:
        content = note_distill.mechanical_render(shown.written)
    session.add(
        NoteRender(
            note_id=note.id,
            revision_ordinal=note.revision_ordinal,
            format=fmt,
            selection=shown.selection,
            content_md=content,
        )
    )
    await session.flush()
    return True


class RevisionConflict(Exception):
    """The note moved on since the client last read it. Carries the ordinal it is at now."""

    def __init__(self, current: int) -> None:
        super().__init__(f"note is at revision {current}")
        self.current = current


async def _commit_new_revision(
    session: AsyncSession,
    note: Note,
    atoms: list[dict],
    cause: str,
    *,
    learner_edit_md: str | None = None,
) -> None:
    """Advance the note to a new substrate revision; drops all cached renders."""
    note.substrate = atoms
    note.revision_ordinal += 1
    session.add(
        NoteRevision(
            note_id=note.id,
            ordinal=note.revision_ordinal,
            substrate=atoms,
            cause=cause,
            learner_edit_md=learner_edit_md,
            learner_authored_md=note.learner_authored_md,
            authored_baseline=note.authored_baseline,
        )
    )
    await session.execute(delete(NoteRender).where(NoteRender.note_id == note.id))
    await session.flush()


def _evidence(*groups: Sequence[dict]) -> list[dict]:
    """Every mistake and explanation in ``groups``, once each, oldest group first."""
    found: dict[str, dict] = {}
    for atom in (a for group in groups for a in group if note_evidence.is_evidence(a)):
        found.setdefault(atom["id"], atom)
    return list(found.values())


@metered("note_distillation", learner="learner_id")
async def refresh_note(
    session: AsyncSession,
    llm: LLMClient,
    learner_id: uuid.UUID,
    topic: Topic,
    view: View = "full",
) -> NoteView:
    """The catch-up: distill anything past the per-stream cursors, then ensure a render exists."""
    await _require_visible_topic(session, learner_id, topic)
    note = await get_note(session, learner_id, topic.id)
    base_revision = note.revision_ordinal if note is not None else None
    messages_watermark, events_watermark = _cursors(note)

    if not await _has_new_activity(
        session, learner_id, topic, messages_watermark, events_watermark
    ):
        # Render only (missing for a current substrate, or the first time this view is opened),
        # or nothing to do.
        if note is not None and note.revision_ordinal > 0:
            note = await _locked_note(session, note)
            await _render_if_needed(session, llm, learner_id, topic, note, view)
            await session.commit()
            await session.refresh(note)
        return await _view(session, learner_id, topic, note, view)

    gathered = await _gather(session, learner_id, topic, messages_watermark, events_watermark)
    before = note.substrate if note is not None else []
    atoms = [a for a in before if not note_evidence.is_evidence(a)]
    try:
        result, _usage = await note_distill.distill(
            llm,
            topic=await _topic_context(session, learner_id, topic),
            atoms=atoms,
            transcript=gathered.transcript,
            outcomes=gathered.outcomes,
            refs=gathered.refs,
        )
    except CallRefused:
        raise  # the learner is told why (429), rather than shown the old note in silence
    except Exception as exc:
        log.warning("notes.distill_failed", topic_id=str(topic.id), error=str(exc), exc_info=True)
        if note is not None:
            await session.refresh(note)
        return await _view(session, learner_id, topic, note, view)

    if note is not None:
        note = await _locked_note(session, note)
        if note.revision_ordinal != base_revision:
            # The result was based on an old revision. Keep both activity cursors
            # pending for a new catch-up, and show the edit/restore that won.
            return await _view(session, learner_id, topic, note, view)

    if result is None:
        # Parse failure or learner-atom violation: keep everything, stay stale, retry later.
        # Nothing to commit — the call this paid for is already recorded on its own
        # transaction, which is the point of accounting living outside this one.
        return await _view(session, learner_id, topic, note, view)

    if note is None:
        note = Note(
            learner_id=learner_id,
            topic_id=topic.id,
            substrate=[],
            messages_watermark=gathered.messages_watermark,
            events_watermark=gathered.events_watermark,
        )
        session.add(note)
        await session.flush()
    else:
        note.messages_watermark = gathered.messages_watermark
        note.events_watermark = gathered.events_watermark

    kept = _evidence(before, gathered.evidence)
    if result.no_change and len(kept) == len(before) - len(atoms):
        await session.commit()
        # the note's cursors just changed -> the row's onupdate=func.now() updated_at is expired;
        # refresh before _view reads it (a bare attribute access can't await the reload).
        await session.refresh(note)
        return await _view(session, learner_id, topic, note, view)

    # New mistakes and explanations are worth a revision even where the model saw nothing to add.
    written = atoms if result.atoms is None else result.atoms
    await _commit_new_revision(session, note, [*written, *kept], "distill")
    await _render_if_needed(session, llm, learner_id, topic, note, view)
    await session.commit()
    await session.refresh(note)  # same reason: note was updated, updated_at is expired
    return await _view(session, learner_id, topic, note, view)


async def absorb_edit(
    session: AsyncSession,
    llm: LLMClient,
    learner_id: uuid.UUID,
    topic: Topic,
    content_md: str,
    *,
    expected_revision_ordinal: int | None = None,
    include_generated: bool = True,
) -> NoteView | None:
    """Save exact learner Markdown independently of the generated atom substrate.

    Adopting the generated display resets its baseline; editing only the authored
    section leaves automatic additions visible. Saving never needs an LLM.
    """
    await _require_visible_topic(session, learner_id, topic)
    note = await get_note(session, learner_id, topic.id)
    if note is None or note.revision_ordinal == 0:
        return None
    if expected_revision_ordinal is not None and note.revision_ordinal != expected_revision_ordinal:
        raise RevisionConflict(note.revision_ordinal)
    # Lock the revision through the write; saving exact learner text needs no model call.
    note = await session.scalar(
        select(Note)
        .where(Note.id == note.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert note is not None
    if expected_revision_ordinal is not None and note.revision_ordinal != expected_revision_ordinal:
        raise RevisionConflict(note.revision_ordinal)
    if include_generated or note.learner_authored_md is None:
        note.authored_baseline = {a["id"]: a["md"] for a in note.substrate}
    note.learner_authored_md = content_md
    await _commit_new_revision(
        session, note, note.substrate, "learner_edit", learner_edit_md=content_md
    )
    await session.commit()
    await session.refresh(note)  # note was updated; onupdate=func.now() expired updated_at
    return await _view(session, learner_id, topic, note, "full")


async def set_format(
    session: AsyncSession,
    llm: LLMClient,
    learner_id: uuid.UUID,
    topic: Topic,
    note_format: str | None,
    view: View = "full",
) -> NoteView:
    """Set (or clear, None=auto) the explicit format; render the new format if missing."""
    await _require_visible_topic(session, learner_id, topic)
    note = await get_note(session, learner_id, topic.id)
    if note is None:
        note = Note(
            learner_id=learner_id,
            topic_id=topic.id,
            substrate=[],
            messages_watermark=EPOCH,
            events_watermark=EPOCH,
        )
        session.add(note)
        await session.flush()
    else:
        note = await _locked_note(session, note)
    note.format = note_format
    await _render_if_needed(session, llm, learner_id, topic, note, view)
    await session.commit()
    await session.refresh(note)  # note.format was set; onupdate=func.now() expired updated_at
    return await _view(session, learner_id, topic, note, view)


async def list_revisions(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic
) -> list[NoteRevision]:
    await _require_visible_topic(session, learner_id, topic)
    note = await get_note(session, learner_id, topic.id)
    if note is None:
        return []
    rows = await session.scalars(
        select(NoteRevision).where(NoteRevision.note_id == note.id).order_by(NoteRevision.ordinal)
    )
    return list(rows.all())


async def _revision(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic, ordinal: int
) -> NoteRevision | None:
    await _require_visible_topic(session, learner_id, topic)
    note = await get_note(session, learner_id, topic.id)
    if note is None:
        return None
    return await session.scalar(
        select(NoteRevision).where(NoteRevision.note_id == note.id, NoteRevision.ordinal == ordinal)
    )


async def revision_source(
    session: AsyncSession, learner_id: uuid.UUID, topic: Topic, ordinal: int
) -> tuple[str, str | None] | None:
    """Compose a saved authored snapshot with its independently generated surroundings."""
    revision = await _revision(session, learner_id, topic, ordinal)
    if revision is None:
        return None
    return _compose(
        revision.learner_authored_md,
        _surrounding(revision.substrate, revision.authored_baseline)
        if revision.learner_authored_md is not None
        else note_distill.mechanical_render(revision.substrate),
    ), revision.learner_edit_md


async def restore_revision(
    session: AsyncSession,
    llm: LLMClient,
    learner_id: uuid.UUID,
    topic: Topic,
    ordinal: int,
    *,
    expected_revision_ordinal: int | None = None,
) -> NoteView | None:
    """Copy authored text and generated substrate forward as a new revision. Mistakes and
    explanations recorded since stay: they are a record, and are gathered only once."""
    revision = await _revision(session, learner_id, topic, ordinal)
    if revision is None:
        return None
    note = await get_note(session, learner_id, topic.id)
    assert note is not None  # _revision resolved through it
    note = await session.scalar(
        select(Note)
        .where(Note.id == note.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert note is not None
    if expected_revision_ordinal is not None and note.revision_ordinal != expected_revision_ordinal:
        raise RevisionConflict(note.revision_ordinal)
    note.learner_authored_md = revision.learner_authored_md
    note.authored_baseline = revision.authored_baseline
    written = [a for a in revision.substrate if not note_evidence.is_evidence(a)]
    kept = _evidence(revision.substrate, note.substrate)
    await _commit_new_revision(session, note, [*written, *kept], "restore")
    await _render_if_needed(session, llm, learner_id, topic, note, "full")
    await session.commit()
    await session.refresh(note)  # note was updated; onupdate=func.now() expired updated_at
    return await _view(session, learner_id, topic, note, "full")


async def notes_index(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> list[dict]:
    """Every topic in a subject with its note's freshness — a fixed number of queries (S62).

    This used to run six or so per topic: the note, two profile dimensions (both
    learner-global, so identical every time round the loop), two existence probes for new
    activity, and a render lookup. The probes are the interesting ones — the message probe's
    condition is subject-wide, so it asked the same question once per topic and got the same
    answer.

    Each per-topic question is now asked once for the whole subject and compared in memory:
    an existence test against a watermark is exactly a comparison against the newest row, and
    one grouped `max` answers it for every topic at once.
    """
    subject = await knowledge_svc.get_subject(session, subject_id)
    if subject is None or not knowledge_svc.is_visible_to(subject, learner_id):
        raise PermissionError("subject not found")
    topics = (
        await session.scalars(
            select(Topic).where(Topic.subject_id == subject_id).order_by(Topic.name)
        )
    ).all()
    if not topics:
        return []
    topic_ids = [topic.id for topic in topics]

    notes = {
        note.topic_id: note
        for note in (
            await session.scalars(
                select(Note).where(Note.learner_id == learner_id, Note.topic_id.in_(topic_ids))
            )
        ).all()
    }
    preferred_format, learned_format, conceptual_share = await _format_inputs(
        session, learner_id, subject_id
    )
    latest_event = {
        topic_id: at
        for topic_id, at in (
            await session.execute(
                select(KC.topic_id, func.max(LearningEvent.created_at))
                .join(LearningEvent, LearningEvent.kc_id == KC.id)
                .where(
                    KC.topic_id.in_(topic_ids),
                    LearningEvent.learner_id == learner_id,
                    # Both kinds: this is "when did anything last happen in this topic".
                    LearningEvent.event_type.in_(mastery.ATTEMPT_EVENTS),
                )
                .group_by(KC.topic_id)
            )
        ).all()
    }
    # Subject-wide, so one answer serves every topic — which is what the per-topic probe was
    # computing over and over.
    latest_message = await session.scalar(
        select(func.max(Message.created_at))
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(Conversation.learner_id == learner_id, Conversation.subject_id == subject_id)
    )
    rendered = {
        (render.note_id, render.revision_ordinal, render.format)
        for render in (
            await session.scalars(
                select(NoteRender).where(NoteRender.note_id.in_([n.id for n in notes.values()]))
            )
        ).all()
    }

    entries: list[dict] = []
    for topic in topics:
        note = notes.get(topic.id)
        fmt = _format_from(note, preferred_format, learned_format, conceptual_share)
        messages_watermark, events_watermark = _cursors(note)
        has_note = note is not None and note.revision_ordinal > 0
        stale = (latest_event.get(topic.id) or EPOCH) > events_watermark or (
            latest_message or EPOCH
        ) > messages_watermark
        if not stale and has_note and note is not None and note.learner_authored_md is None:
            # Render-failure recovery: substrate current but nothing written up in this format,
            # in either view.
            stale = (note.id, note.revision_ordinal, fmt) not in rendered
        entries.append(
            {
                "topic_id": topic.id,
                "topic_name": topic.name,
                "has_note": has_note,
                "stale": stale,
                "updated_at": note.updated_at if note is not None else None,
            }
        )
    return entries
