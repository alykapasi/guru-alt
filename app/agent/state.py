"""LangGraph state for the tutor turn and the refinement gate.

Checkpoint-serializable by construction — only Pydantic/primitive fields, never an
AsyncSession, ORM row, or LLMClient.
"""

from typing import Any, NotRequired, TypedDict

from pydantic import BaseModel

from app.llm.types import ChatMessage, ToolCall, Usage


class TutorState(TypedDict):
    messages: list[ChatMessage]  # full context incl. the new user turn
    system: str
    max_tokens: int
    reply: str  # filled by the generate node
    usage: Usage  # filled by the generate node


class RefinementState(TypedDict):
    """State for the interactive prompt-refinement gate (HITL loop).

    ``messages`` grows each round: the learner's raw goal, each proposal, each round of
    feedback. Must stay checkpoint-serializable across the ``ask_learner`` interrupt.
    """

    messages: list[ChatMessage]
    system: str
    max_tokens: int
    max_rounds: int
    proposal: str  # filled by the propose node each round
    usage: Usage  # filled by the propose node each round
    rounds: int  # rounds completed (incremented by ask_learner on resume)
    satisfied: bool  # explicit learner acceptance
    auto_committed: bool  # true if committed by hitting max_rounds, not explicit acceptance
    agreed_goal: str  # filled by the commit node


class ToolEvent(BaseModel):
    """One tool-execution result — the "tool_call" SSE event's payload + a test-friendly trace."""

    name: str
    input: dict[str, Any]
    result: str
    is_error: bool


class WorkflowState(TypedDict):
    """State for the guided-practice workflow graph (present -> await_response -> grade ->
    respond, looping until correct or capped).

    ``item_id`` is stored as ``str(uuid.UUID)``, never a UUID object or ORM row — the same
    checkpoint-serializable-primitives rule as everything else in this module.
    """

    messages: list[ChatMessage]
    system: str
    max_tokens: int
    item_id: str
    response_text: str  # the learner's latest attempt, filled by await_response on resume
    last_message: str  # this round's full presented/feedback text (present's or respond's)
    score: float  # filled by grade
    correct: bool  # filled by grade
    # The learner-facing report for the attempt `grade` just marked, as a plain JSON dict
    # (``CheckResultRead.model_dump(mode="json")``) — the same checkpoint-serializable-
    # primitives rule as ``item_id``. NotRequired rather than defaulted: it is genuinely
    # absent on the opening round, which presents a question and has graded nothing, and on
    # any checkpoint written before this field existed (S17 made those durable).
    check_result: NotRequired[dict[str, Any]]
    # The graded note handed to ``respond`` — the per-component split plus the repair the
    # failure kind calls for (``app.learning.feedback``). Absent on a checkpoint written
    # before this field existed, which is why ``respond`` reads it with ``.get``.
    diagnosis_note: NotRequired[str]
    # The learner's flashcard self-rating for this round, when they gave one (1-4). NotRequired
    # because it is genuinely absent on every non-flashcard round and on checkpoints written
    # before this field existed.
    rating: NotRequired[int | None]
    # The photos answering a hands-on task this round (W8), as id strings.
    photo_ids: NotRequired[list[str] | None]
    # Set by ``grade`` when the learner only told Guru how a task went (W8): the round is over,
    # because there is nothing to mark and so nothing to try again.
    reported: NotRequired[bool]
    # Set by ``grade`` when a flashcard round arrived without a rating: it graded nothing and
    # the graph must ask again rather than invent one. Read only by the router that runs
    # immediately after, and cleared by ``await_response`` when the next reply supersedes it.
    awaiting_rating: NotRequired[bool]
    # Tutor replies given while this question was paused for a side discussion (S52), carried
    # in on the resume payload from ``Conversation.practice_scaffolds``. NotRequired: absent on
    # the opening round, which has never been paused, and on checkpoints written before this
    # field existed. ``grade`` adds it to ``rounds`` — help given before an attempt discounts it
    # the same way regardless of which of the two counts it as.
    scaffolds: NotRequired[int]
    # The idempotency key for the answer this round grades (S34), carried in on the resume
    # payload. NotRequired: absent on the opening round and on older checkpoints.
    attempt_id: NotRequired[str | None]
    # Whether this question opened with a worked example (S11/S24). False only on a
    # check-first step, which poses the problem cold. NotRequired: absent on checkpoints
    # written before this existed, which all opened with one.
    taught_first: NotRequired[bool]
    usage: Usage  # this call's LLM usage (present's or respond's — grade's own call self-logs)
    rounds: int  # graded attempts completed so far
    max_rounds: int


class AgenticState(TypedDict):
    """State for the bounded tool-calling loop (call_model <-> execute_tools).

    No checkpointer, like ``TutorState`` — a single read-only tool needs no HITL pause. A
    future side-effecting tool wanting an approval gate would add one the way
    ``RefinementState``'s ``ask_learner`` interrupt does, without touching this shape.
    """

    messages: list[ChatMessage]
    system: str
    max_tokens: int
    max_iterations: int  # cap on tool-execution rounds this turn
    iterations: int  # tool-execution rounds completed so far
    reply: str  # filled by call_model each pass
    usage: Usage  # accumulated across every call_model invocation this turn
    pending_tool_calls: list[ToolCall]  # set by call_model, drained by execute_tools
    tool_events: list[ToolEvent]  # append-only trace
