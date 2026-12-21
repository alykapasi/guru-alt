"""Request/response schemas for chat."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from app.learning.lesson_blocks import LessonBlock
from app.learning.photo_grading import MAX_PHOTOS, Criterion
from app.learning.rollup import KCStatus
from app.learning.understanding import Basis, State
from app.rag import coverage as coverage_rules
from app.rag.coverage import Coverage
from app.schemas.assessment import ItemRead, ProbeOfferRead


class ConversationCreate(BaseModel):
    title: str | None = None
    # "session" conversations (created by the Lessons page's "Start practice") always run the
    # guided-practice workflow and are never shown behind the plain chat gate/composer — see
    # Conversation.kind. Set once at creation, never changed.
    kind: Literal["chat", "session"] = "chat"
    # Set once at creation, never changed. Scopes plan grounding + the session runner's
    # practice item to this exact subject instead of a cross-subject heuristic. Also the hard
    # retrieval/citation boundary (Phase 7): None = "general", no library grounding at all.
    subject_id: uuid.UUID | None = None
    # Narrows retrieval to specific sources within `subject_id`'s materials — empty means "all
    # sources under this subject." Must be empty when subject_id is None (nothing to narrow).
    source_ids: list[uuid.UUID] = Field(default_factory=list)


class ConversationUpdate(BaseModel):
    title: str = Field(min_length=1)


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    learner_id: uuid.UUID
    title: str | None
    kind: str
    goal: str | None
    subject_id: uuid.UUID | None
    source_ids: list[uuid.UUID]
    # What the conversation is waiting for, and the practice item in play if it is waiting on
    # one — recorded by the turn that produced the last reply, so a reload restores what the
    # live stream showed instead of guessing from the transcript's shape (S52).
    phase: str
    active_item_id: uuid.UUID | None
    archived_at: datetime | None = None
    created_at: datetime


class CheckComponentRead(BaseModel):
    """One knowledge component of a graded conversational answer, as the learner sees it.

    Every optional field is optional because the evidence genuinely may not exist, not because
    it was inconvenient to fill in. ``score`` is null when the grader could not tell the
    components apart — an MCQ has one outcome (S10) — and ``failure_kind`` is null when nothing
    diagnosed it, which is every deterministic path (S09). Rendering must keep that difference:
    "we could not tell" and "it was fine" are not the same thing to say to a learner.
    """

    kc_id: uuid.UUID
    kc_name: str
    score: float | None = None
    # Ability on the logit scale, before and after this answer. Both, because a posterior on
    # its own gives the learner no baseline to read it against.
    prior_ability: float
    ability: float
    uncertainty: float
    failure_kind: str | None = None
    # The grader's own sentence about what went wrong. Shown as written rather than
    # paraphrased; confidence is deliberately not exposed, because a language model's
    # self-reported confidence is not calibrated and a number implies it is (S09).
    failure_detail: str | None = None
    # How many *earlier* attempts on this component failed the same way. Null when nothing was
    # diagnosed or nothing matches; 0 when this is the first time. It is here rather than only
    # in the tutor's instruction because a learner is owed the same distinction the teaching
    # makes: a slip and a settled wrong idea look identical on one attempt, and knowing which
    # one this is changes what they should do about it.
    recurrence: int | None = None
    # Where the component stands after this answer and why, and where it stood before (W9).
    # Null on a result stored before these existed.
    status: KCStatus | None = None
    status_reason: str | None = None
    prior_status: KCStatus | None = None
    # The same two, in the terms the learner is shown (W10): state, and measured or inferred.
    state: State | None = None
    basis: Basis | None = None
    prior_state: State | None = None
    prior_basis: Basis | None = None
    # Nothing had been measured before this answer, so ``prior_ability`` is only the default
    # and must not be shown as a level the learner moved from.
    first_evidence: bool = False


class CheckResultRead(BaseModel):
    """What happened to an answer the learner gave in conversation (S15).

    Until this existed, a conversational answer was graded, updated mastery, rescheduled the
    card and revised the plan — and the learner was told none of it. The tutor's reply was the
    only evidence anything had happened, and a reply is not a record.
    """

    item_id: uuid.UUID
    score: float
    correct: bool
    components: list[CheckComponentRead]
    # What a photo showed, criterion by criterion (W8). Empty for every other kind of answer.
    criteria: list[Criterion] = []
    # False when the photo did not show enough to mark: nothing was recorded either way.
    recorded: bool = True
    # The learner's own word for how it went. It never counts as shown.
    self_reported: bool = False
    # Guru's offer to check the likeliest prerequisite after a failed answer (W3, W9).
    probe: ProbeOfferRead | None = None


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    model: str | None
    admin_actor_id: uuid.UUID | None = None
    admin_action_id: uuid.UUID | None = None
    # Each entry: {"marker": int, "chunk_id": str, "source_id": str} — see Message.citations.
    citations: list[dict]
    # The grade this reply reported, for the turns that marked an answer (S15). Null on every
    # other message, and on every message written before this was stored — an older transcript
    # legitimately has no report, and inventing one from the event log would be reconstructing
    # a statement rather than recalling it.
    check_result: CheckResultRead | None = None
    created_at: datetime
    # Passages offered for this reply (S28); NULL = no library scope, or written before S28.
    grounding_count: int | None = None
    # ``stopped`` | ``timed_out`` when the reply was cut short (S47); null otherwise.
    interrupted: str | None = None
    # A presented lesson's blocks (idea, worked example, your turn); null when the message is
    # not one, or the model did not lay it out in blocks — see ``app.learning.lesson_blocks``.
    blocks: list[LessonBlock] | None = None

    @computed_field
    @property
    def coverage(self) -> Coverage | None:
        """How much of this the learner's sources carried (S28), from what was recorded."""
        return coverage_rules.coverage(self.grounding_count, self.citations)

    @computed_field
    @property
    def cited_source_count(self) -> int:
        return coverage_rules.cited_source_count(self.citations)


class TurnRead(BaseModel):
    """One recorded attempt at answering one learner message (S51).

    ``status`` is what makes an interruption visible: a turn that ended without producing a
    reply reads as ``failed`` or ``cancelled`` here, where the transcript alone would just
    stop. Re-sending the message with the same ``client_turn_id`` retries *this* turn.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    client_turn_id: uuid.UUID | None
    flow: str  # refinement | tutor | agentic | workflow
    status: str  # pending | completed | failed | cancelled | stopped
    content: str
    assistant_message_id: uuid.UUID | None
    error: str | None
    created_at: datetime


Door = Literal["problem", "explain", "quiz", "teach_back"]


class ChatTurnRequest(BaseModel):
    # A maximum as well as a minimum: an unbounded message is a paid call whose size the
    # learner chooses. Rejected here, before the turn reaches a provider. The bound is a
    # config value (`chat_max_input_chars`) mirrored as a literal because Pydantic
    # constraints are class-level; the two are kept in step by test_chat_budget.py.
    content: str = Field(min_length=1, max_length=20_000)
    # Explicit learner acceptance of the refinement gate's latest proposal. Ignored once a
    # conversation's goal is already committed (or no gate is in progress).
    satisfied: bool = False
    # The learner's self-rating for a flashcard they have just revealed (1=Again … 4=Easy),
    # following `satisfied` above: a structured reply to a structured question, not prose the
    # server has to parse. Ignored unless the paused workflow is holding a flashcard.
    rating: int | None = Field(default=None, ge=1, le=4)
    # The photos that answer a hands-on task (W8), already uploaded. Ignored unless the paused
    # workflow is holding one. A ``rating`` instead is the learner's own word for how it went.
    photo_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=MAX_PHOTOS)
    # "agentic" is a one-off tool-using action for this turn only — it bypasses the
    # refinement gate regardless of the conversation's goal/gate state. "workflow" starts (or,
    # if already sent, is overridden by) the guided-practice workflow, which likewise
    # presupposes a committed goal + plan and so also bypasses the gate. Per-turn rather than
    # persisted on the conversation: no migration, and a learner can mix one tool-using or
    # workflow turn into an otherwise plain conversation.
    mode: Literal["chat", "agentic", "workflow"] = "chat"
    # The client's idempotency key for this turn, so a retry after a dropped stream is *this*
    # turn again rather than a second turn asking the same thing (S51). Optional: a turn sent
    # without one is unconstrained, exactly as before this existed.
    client_turn_id: uuid.UUID | None = None
    # How the learner chose to begin (W9): they know what they want, so the goal gate is
    # skipped. "quiz" and "teach_back" put a graded question on the table; "problem" and
    # "explain" put none. A chat turn only, and only where no question is already open.
    door: Door | None = None


class StartingPointSubmit(BaseModel):
    """What the learner did while Guru finds where to start (W7). ``open`` only asks which
    question is waiting; ``unknown`` steers the search and is not evidence."""

    action: Literal["open", "answer", "unknown", "beginning"]
    text: str = Field(default="", max_length=10_000)
    # Reuse across retries: the answer is graded once.
    attempt_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _an_answer_says_something(self) -> "StartingPointSubmit":
        if self.action == "answer" and not self.text.strip():
            raise ValueError("an answer needs text")
        return self


class StartingPointRead(BaseModel):
    """The question being asked, or no ``item`` when the lesson can open."""

    item: ItemRead | None
    number: int
    max_questions: int


class PracticeActionSubmit(BaseModel):
    action: Literal["pause", "resume", "skip"]


class PracticeStateRead(BaseModel):
    """Where practice stands after a pause/resume/skip (S52). ``ended`` is true when a resume
    found the paused question no longer fits the plan — not an error, the learner did nothing
    wrong."""

    phase: str
    item: ItemRead | None
    prompt: str | None
    ended: bool
