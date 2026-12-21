"""The learner-profile dimension catalog: pure/LLM estimators over a learner's history.

Same shape as ``kc_tagging.py``/``placement_inference.py``: numbered-list prompts for the
LLM-backed estimators, tolerant parsing, best-effort (an estimator that can't produce a
confident value returns ``None`` rather than fabricating one). ``DIMENSION_SPECS`` is the
single source of truth for the dimension catalog — adding or dropping a dimension is a change
to this list only, never a migration (see ``app/models/profile.py``).
"""

import hashlib
import json
import math
import statistics
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any, Literal

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.learning import claims as stated
from app.learning import evidence, mastery
from app.learning.format_retention import (
    Attempt,
    FormatUpdate,
    delayed_updates,
    format_outcome,
    retained_beliefs,
)
from app.learning.lesson_plan import pace_trend
from app.learning.posterior import Belief, Beta, Dirichlet, NormalGamma, age_weight, to_json
from app.learning.preferences import AUTO, CATALOG
from app.llm import ChatMessage, ChatRole, LLMClient, ModelRole, Usage
from app.models.assessment import Item, ItemType
from app.models.chat import Conversation, Message
from app.models.learning import LearningEvent
from app.models.note import Note
from app.models.preference import LearnerPreference

PROFILE_LLM_ROLE = ModelRole.FAST
"""Every LLM-backed profile estimator is a cheap classification task — the FAST tier."""

Kind = Literal["trait", "state"]
Source = Literal["behavioral", "self_report"]


@dataclass(frozen=True)
class DimensionEstimate:
    """One estimator's output: a JSON-serializable value, its uncertainty, and the beliefs
    behind it (W4), by name.

    ``value`` is what was observed, as the dimension's ``observation`` describes it. The
    beliefs are the aged posterior over the same evidence: the uncertainty always comes from
    them, never from a count of answers, and the planner draws from them."""

    value: Any
    uncertainty: float
    belief: dict[str, Any] | None = None


def _estimate(
    value: Any, beliefs: Mapping[str, Belief], uncertainty: float | None = None
) -> DimensionEstimate:
    """A value with its beliefs; the uncertainty is theirs, averaged, unless one is named."""
    if uncertainty is None:
        uncertainty = statistics.mean(b.uncertainty for b in beliefs.values())
    return DimensionEstimate(
        value=value,
        uncertainty=round(uncertainty, 4),
        belief={name: to_json(b) for name, b in beliefs.items()},
    )


@dataclass(frozen=True)
class EstimatorContext:
    """Everything an estimator might need, pre-loaded once and shared across the catalog.

    ``events``/``messages`` are the learner's most recent history (the refresh's window, S43) —
    trait estimators read them
    as-is, state estimators (e.g. ``engagement``) window down to the most recent session
    themselves. ``session``/``llm`` are here for the minority of estimators that need an
    extra DB lookup (``format_effectiveness`` joins to ``Item``) or a model call.
    """

    session: AsyncSession
    learner_id: uuid.UUID
    events: Sequence[LearningEvent]
    messages: Sequence[Message]
    llm: LLMClient
    # When the refresh runs, and when the learner started each subject: evidence ages by
    # both (W4). ``None`` means now.
    now: datetime | None = None
    subject_starts: Sequence[datetime] = ()

    def weight(self, at: datetime | None) -> float:
        """How much evidence from ``at`` still counts; in full when its time is unknown."""
        if at is None:
            return 1.0
        now = _utc(self.now or datetime.now(UTC))
        return age_weight(_utc(at), now, [_utc(s) for s in self.subject_starts])


EstimatorFn = Callable[[EstimatorContext], Awaitable[tuple[DimensionEstimate | None, Usage]]]
"""Every estimator returns its ``Usage`` alongside the estimate (zero for non-LLM estimators)
so the orchestrator can log LLM cost uniformly — same shape as ``kc_tagging.tag_chunk`` etc."""

FingerprintFn = Callable[[EstimatorContext], Awaitable[str | None]]
"""What a model-backed estimator would send, reduced to a digest (S43). The same digest means
the same input and therefore the same answer, so the refresh keeps the stored value and makes
no call. ``None`` means "no fingerprint": always estimate."""


def _digest(parts: Iterable[str]) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class DimensionSpec:
    """One catalog entry: a dimension key, the estimator that computes it, and what it means.

    ``label`` and ``observation`` exist because these are **proxies, not measured traits**
    (S44). Every value here is derived from behaviour that has other explanations — an
    unfamiliar topic, a hard question set, a learner typing quickly on a phone. Naming a
    readability score of someone's chat messages "reading level" asserts a finding nothing
    here establishes, so the catalog carries the honest description alongside the key and the
    API hands both to whatever displays it. Neither is stored per row: this is catalog
    metadata, so correcting a description is a code change, never a migration.
    """

    key: str
    kind: Kind
    source: Source
    estimate: EstimatorFn
    # What a learner should see instead of a title-cased key.
    label: str
    # One sentence naming what was actually observed — and, where it is easy to over-read,
    # what it is not evidence of.
    observation: str
    # Only model-backed estimators set it (S43).
    fingerprint: FingerprintFn | None = None
    # Estimated from the text the learner typed, so it waits while memory is paused (O07).
    reads_messages: bool = False


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _cluster_sessions(
    events: Sequence[LearningEvent], *, gap_minutes: int = 30
) -> list[list[LearningEvent]]:
    """Split a chronological event stream into sessions wherever the gap exceeds ``gap_minutes``.

    A simple, well-established heuristic (no session concept exists in the schema); shared by
    every estimator that needs session-scoped or session-aggregated behavior.
    """
    ordered = sorted(events, key=lambda e: e.created_at)
    if not ordered:
        return []
    sessions: list[list[LearningEvent]] = [[ordered[0]]]
    for prev, curr in pairwise(ordered):
        gap = (curr.created_at - prev.created_at).total_seconds() / 60.0
        if gap > gap_minutes:
            sessions.append([])
        sessions[-1].append(curr)
    return sessions


def _observations(events: Sequence[LearningEvent]) -> list[LearningEvent]:
    """One row per graded *attempt*.

    Excludes ``placement_seed`` rows, which carry a different payload shape
    (ability/uncertainty, not score/difficulty/latency), and collapses the per-KC fan-out a
    multi-KC answer produces. Every payload field the estimators read — score, difficulty,
    latency_ms, hints_used, item_id — is item-level and identical across that fan-out (only
    ``weight`` differs, which no estimator uses), so leaving it expanded would weight one
    answer once per tagged KC. A row with no ``attempt_id`` (written before the column
    existed) stands as its own attempt.
    """
    seen: set[uuid.UUID] = set()
    attempts: list[LearningEvent] = []
    for event in events:
        if event.event_type != "observation":
            continue
        if event.attempt_id is None:  # unattributed row: it *is* its own attempt
            attempts.append(event)
            continue
        if event.attempt_id in seen:
            continue
        seen.add(event.attempt_id)
        attempts.append(event)
    return attempts


# --- Cognitive & pace -----------------------------------------------------

PACE_MIN_EVENTS = 3
OPTIMAL_CHALLENGE_MIN_EVENTS = 3
OPTIMAL_CHALLENGE_FALLBACK_WEIGHT = 0.5
DIFFICULTY_SCALE = 1.0
"""Item difficulty is a logit; a plausible spread of one."""
DRIFT_SCALE = 0.3
"""A session's change in score; a plausible spread of 0.3."""
COGNITIVE_LOAD_MIN_SESSION_EVENTS = 4
ERROR_TYPE_MIN_INCORRECT = 3
ERROR_TYPE_MAX_SAMPLE = 10

_ERROR_TYPES = ("conceptual", "procedural", "careless")

_ERROR_TYPE_SYSTEM_PROMPT = (
    "A learner answered several questions incorrectly. You are given a numbered list of "
    "attempts (the question, what they answered, and the correct answer or grading "
    'criteria). Classify each as the most likely cause: "conceptual" (misunderstood the '
    'underlying idea), "procedural" (understood the idea but made a process/method error), '
    'or "careless" (right idea and method, wrong execution — looks like a slip). Respond '
    'with ONLY a JSON object {"classifications": [{"item": <number>, "type": "conceptual"|'
    '"procedural"|"careless"}]} and nothing else.'
)


PACE_PRIOR_SECONDS = 30.0
PACE_LOG_SCALE = 1.0
"""Answer times are compared as logarithms: a plausible spread of about a factor of e."""


async def _estimate_pace(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    timed = [
        (e, e.payload["latency_ms"] / 1000.0)
        for e in _observations(ctx.events)
        if isinstance(e.payload.get("latency_ms"), int | float)
    ]
    if len(timed) < PACE_MIN_EVENTS:
        return None, Usage()
    mid = len(timed) // 2
    prior = NormalGamma.prior(math.log(PACE_PRIOR_SECONDS), PACE_LOG_SCALE)
    early, late = prior, prior
    for i, (e, seconds) in enumerate(timed):
        x, w = math.log(max(seconds, 0.1)), ctx.weight(e.created_at)
        if i < mid:
            early = early.observe(x, w)
        else:
            late = late.observe(x, w)
    value = {
        "median_seconds": round(statistics.median(s for _, s in timed), 1),
        "trend": pace_trend(early.mean, late.mean),
    }
    return _estimate(value, {"early": early, "late": late}), Usage()


async def _estimate_optimal_challenge(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    graded = _observations(ctx.events)
    if len(graded) < OPTIMAL_CHALLENGE_MIN_EVENTS:
        return None, Usage()
    band = [e for e in graded if 0.4 <= e.payload.get("score", 0.0) <= 0.8]
    # Too few in the band: every answer stands in, each counting for less, so the belief is
    # wider than one built from the band itself.
    used, discount = (
        (band, 1.0)
        if len(band) >= OPTIMAL_CHALLENGE_MIN_EVENTS
        else (graded, OPTIMAL_CHALLENGE_FALLBACK_WEIGHT)
    )
    belief = NormalGamma.prior(0.0, DIFFICULTY_SCALE)
    for e in used:
        belief = belief.observe(
            float(e.payload.get("difficulty", 0.0)), discount * ctx.weight(e.created_at)
        )
    value = round(statistics.mean(float(e.payload.get("difficulty", 0.0)) for e in used), 2)
    return _estimate(value, {"difficulty": belief}), Usage()


async def _estimate_within_session_accuracy_drift(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    sessions = _cluster_sessions(
        _observations(ctx.events), gap_minutes=get_settings().profile_session_gap_minutes
    )
    belief, deltas = NormalGamma.prior(0.0, DRIFT_SCALE), []
    for session_events in sessions:
        if len(session_events) < COGNITIVE_LOAD_MIN_SESSION_EVENTS:
            continue
        mid = len(session_events) // 2
        first_acc = statistics.mean(e.payload.get("score", 0.0) for e in session_events[:mid])
        second_acc = statistics.mean(e.payload.get("score", 0.0) for e in session_events[mid:])
        deltas.append(float(second_acc - first_acc))
        belief = belief.observe(deltas[-1], ctx.weight(session_events[-1].created_at))
    if not deltas:
        return None, Usage()
    return _estimate(round(statistics.mean(deltas), 3), {"drift": belief}), Usage()


def _describe_answer(item: Item, response: dict | None) -> str:
    response = response or {}
    item_type = ItemType(item.item_type)
    answer_key = item.answer_key or {}
    if item_type is ItemType.MCQ and answer_key:
        choices = answer_key.get("choices", [])
        correct_idx, chosen_idx = answer_key.get("correct"), response.get("choice")
        correct_text = (
            choices[correct_idx]
            if isinstance(correct_idx, int) and correct_idx < len(choices)
            else "?"
        )
        chosen_text = (
            choices[chosen_idx]
            if isinstance(chosen_idx, int) and 0 <= chosen_idx < len(choices)
            else "?"
        )
        return f"answered {chosen_text!r}, correct answer was {correct_text!r}"
    if item_type in (ItemType.CLOZE, ItemType.FILL_BLANK) and answer_key:
        return (
            f"answered {response.get('blanks')!r}, correct blanks were {answer_key.get('blanks')!r}"
        )
    if item.rubric is not None and item.rubric.criteria:
        return f"answered {response.get('text', '')!r}; graded against criteria {item.rubric.criteria!r}"
    return f"answered {response!r} (no fixed answer key)"


def _build_error_type_prompt(candidates: Sequence[tuple[LearningEvent, Item]]) -> str:
    numbered = "\n".join(
        f"{i}. Question: {item.stem}\n   {_describe_answer(item, e.payload.get('response'))}"
        for i, (e, item) in enumerate(candidates, start=1)
    )
    return f"Incorrect attempts:\n{numbered}"


def _parse_error_types(content: str, n_candidates: int) -> dict[int, str]:
    """``{item number: type}`` for each well-formed classification, first one per item."""
    labels: dict[int, str] = {}
    try:
        raw = json.loads(_extract_json(content))["classifications"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return labels
    if not isinstance(raw, list):
        return labels
    for entry in raw:
        try:
            index = int(entry["item"])
            label = str(entry["type"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 1 <= index <= n_candidates or label not in _ERROR_TYPES or index in labels:
            continue
        labels[index] = label
    return labels


def _extract_json(content: str) -> str:
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end < start:
        raise ValueError("no JSON object in reply")
    return content[start : end + 1]


def _incorrect(ctx: EstimatorContext) -> list[LearningEvent]:
    return [
        e
        for e in _observations(ctx.events)
        if e.payload.get("score", 1.0) < 0.5 and e.payload.get("item_id")
    ]


async def _fingerprint_error_type(ctx: EstimatorContext) -> str | None:
    return _digest(str(e.id) for e in _incorrect(ctx)[-ERROR_TYPE_MAX_SAMPLE:])


async def _estimate_error_type(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    incorrect = _incorrect(ctx)
    if len(incorrect) < ERROR_TYPE_MIN_INCORRECT:
        return None, Usage()
    sample = incorrect[-ERROR_TYPE_MAX_SAMPLE:]
    item_ids = {uuid.UUID(e.payload["item_id"]) for e in sample}
    items = {
        item.id: item
        for item in (
            await ctx.session.scalars(
                select(Item).where(Item.id.in_(item_ids)).options(selectinload(Item.rubric))
            )
        ).all()
    }
    candidates = [
        (e, items[uuid.UUID(e.payload["item_id"])])
        for e in sample
        if uuid.UUID(e.payload["item_id"]) in items
    ]
    if len(candidates) < ERROR_TYPE_MIN_INCORRECT:
        return None, Usage()
    completion = await ctx.llm.complete(
        PROFILE_LLM_ROLE,
        [ChatMessage(role=ChatRole.USER, content=_build_error_type_prompt(candidates))],
        system=_ERROR_TYPE_SYSTEM_PROMPT,
        max_tokens=512,
        json_output=True,
    )
    labels = _parse_error_types(completion.content, len(candidates))
    if not labels:
        return None, completion.usage
    belief = Dirichlet.prior(_ERROR_TYPES)
    for index, label in labels.items():
        belief = belief.observe(label, ctx.weight(candidates[index - 1][0].created_at))
    counts = Counter(labels.values())
    distribution = {k: round(counts[k] / len(labels), 2) for k in _ERROR_TYPES}
    return _estimate(distribution, {"error_type": belief}), completion.usage


# --- Metacognition & self-regulation ---------------------------------------

HELP_SEEKING_MIN_EVENTS = 3
PERSISTENCE_MIN_ITEMS = 2
HINTS_PRIOR, HINTS_SCALE = 1.0, 1.0
"""Hints per answer: centred on one, a plausible spread of one."""


def _flat() -> Beta:
    """A rate with no starting guess: every share equally plausible."""
    return Beta(1.0, 1.0)


async def _estimate_help_seeking(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    hinted = [e for e in _observations(ctx.events) if isinstance(e.payload.get("hints_used"), int)]
    if len(hinted) < HELP_SEEKING_MIN_EVENTS:
        return None, Usage()
    belief = NormalGamma.prior(HINTS_PRIOR, HINTS_SCALE)
    for e in hinted:
        belief = belief.observe(float(e.payload["hints_used"]), ctx.weight(e.created_at))
    value = round(statistics.mean(e.payload["hints_used"] for e in hinted), 2)
    return _estimate(value, {"hints": belief}), Usage()


async def _estimate_persistence(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    # _observations already collapses the per-KC fan-out; this groups an item's *retries*
    # over time, keyed by instant, so repeated tries at the same question can be compared.
    by_item: dict[str, dict[datetime, LearningEvent]] = {}
    for e in _observations(ctx.events):
        item_id = e.payload.get("item_id")
        if item_id:
            by_item.setdefault(item_id, {}).setdefault(e.created_at, e)
    qualifying = [
        attempts
        for by_time in by_item.values()
        for attempts in [list(by_time.values())]
        if len(attempts) >= 2 and attempts[0].payload.get("score", 1.0) < 0.5
    ]
    if len(qualifying) < PERSISTENCE_MIN_ITEMS:
        return None, Usage()
    belief, bounced = _flat(), 0
    for attempts in qualifying:
        came_back = any(a.payload.get("score", 0.0) >= 0.5 for a in attempts[1:])
        bounced += came_back
        belief = belief.observe(1.0 if came_back else 0.0, ctx.weight(attempts[-1].created_at))
    return _estimate(round(bounced / len(qualifying), 2), {"persistence": belief}), Usage()


# --- Motivation & affect ----------------------------------------------------

ENGAGEMENT_MIN_SESSION_EVENTS = 3
GOAL_ORIENTATIONS = ("mastery", "performance")

_GOAL_ORIENTATION_SYSTEM_PROMPT = (
    "A learner stated one or more goals for what they want to learn, given as a numbered "
    'list. Classify each goal\'s orientation: "mastery" (focused on understanding and skill '
    'for its own sake) or "performance" (focused on grades, scores, or proving ability to '
    'others). Respond with ONLY a JSON object {"goals": [{"goal": <number>, "orientation": '
    '"mastery"|"performance", "confidence": <0.0-1.0>}]} and nothing else.'
)


async def _estimate_engagement(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    sessions = _cluster_sessions(
        _observations(ctx.events), gap_minutes=get_settings().profile_session_gap_minutes
    )
    if not sessions:
        return None, Usage()
    latest = sessions[-1]
    if len(latest) < ENGAGEMENT_MIN_SESSION_EVENTS:
        return None, Usage()
    longest_streak = current = 0
    for e in latest:
        if e.payload.get("score", 1.0) < 0.5:
            current += 1
            longest_streak = max(longest_streak, current)
        else:
            current = 0
    value = round(1.0 - min(1.0, longest_streak / len(latest)), 2)
    # One session only, so no aging: each answer either sat in the longest wrong run or not.
    belief = Beta(1.0 + len(latest) - longest_streak, 1.0 + longest_streak)
    return _estimate(value, {"engagement": belief}), Usage()


def _parse_goal_orientation(content: str, n_goals: int) -> dict[int, float]:
    """``{goal number: how mastery-oriented, 0..1}``: the confidence, flipped for a
    performance goal. First answer per goal; anything malformed is skipped."""
    readings: dict[int, float] = {}
    try:
        raw = json.loads(_extract_json(content))["goals"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return readings
    if not isinstance(raw, list):
        return readings
    for entry in raw:
        try:
            index = int(entry["goal"])
            orientation = str(entry["orientation"])
            confidence = max(0.0, min(1.0, float(entry.get("confidence", 0.5))))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if not 1 <= index <= n_goals or orientation not in GOAL_ORIENTATIONS or index in readings:
            continue
        readings[index] = confidence if orientation == "mastery" else 1.0 - confidence
    return readings


async def _recent_goals(ctx: EstimatorContext) -> list[tuple[str, datetime]]:
    rows = await ctx.session.execute(
        select(Conversation.goal, Conversation.created_at)
        .where(Conversation.learner_id == ctx.learner_id, Conversation.goal.is_not(None))
        .order_by(Conversation.created_at.desc())
        .limit(5)
    )
    return [(goal, at) for goal, at in rows.all() if goal]


async def _fingerprint_goal_orientation(ctx: EstimatorContext) -> str | None:
    return _digest(goal for goal, _ in await _recent_goals(ctx))


async def _estimate_goal_orientation(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    goals = await _recent_goals(ctx)
    if not goals:
        return None, Usage()
    prompt = "Learner's stated goals:\n" + "\n".join(
        f"{i}. {goal}" for i, (goal, _) in enumerate(goals, start=1)
    )
    completion = await ctx.llm.complete(
        PROFILE_LLM_ROLE,
        [ChatMessage(role=ChatRole.USER, content=prompt)],
        system=_GOAL_ORIENTATION_SYSTEM_PROMPT,
        max_tokens=256,
        json_output=True,
    )
    readings = _parse_goal_orientation(completion.content, len(goals))
    if not readings:
        return None, completion.usage
    # Each goal is one outcome, read at the model's confidence: goals that agree settle it,
    # goals that pull both ways leave it wide.
    belief = _flat()
    for index, leaning in readings.items():
        belief = belief.observe(leaning, ctx.weight(goals[index - 1][1]))
    value = {
        "orientation": "mastery" if belief.mean >= 0.5 else "performance",
        "confidence": round(max(belief.mean, 1.0 - belief.mean), 2),
    }
    return _estimate(value, {"orientation": belief}), completion.usage


# --- Context & preferences --------------------------------------------------

INTERESTS_MAX_MESSAGES = 20
INTERESTS_MAX_CHARS_PER_MESSAGE = 500
INTERESTS_MAX_TAGS = 5
READING_LEVEL_MIN_WORDS = 30
WRITING_MIN_WORDS_PER_MESSAGE = 5
"""A shorter message has no sentence worth grading."""
WRITING_PRIOR_GRADE, WRITING_GRADE_SCALE = 8.0, 4.0
SESSION_PRIOR_MINUTES = 20.0
SESSION_LOG_SCALE = 1.0
SESSION_LOGISTICS_MIN_SESSIONS = 2
FORMAT_EFFECTIVENESS_MIN_TYPES = 2
FORMAT_EFFECTIVENESS_MIN_PER_TYPE = 3

_INTERESTS_SYSTEM_PROMPT = (
    "A learner's own chat messages are shown below as a numbered list. Extract up to 5 short "
    "topics or interests that could be used to pick relatable examples and analogies when "
    'teaching them (e.g. "basketball", "cooking", "video games"), each with the numbers of '
    "the messages that give evidence for it. Only include things the messages actually give "
    'evidence for — do not guess. Respond with ONLY a JSON object {"interests": [{"topic": '
    '"<topic>", "messages": [<number>, ...]}]} and nothing else. If nothing applies, return '
    "an empty list."
)


def _parse_interests(content: str, n_messages: int) -> dict[str, set[int]]:
    """``{topic: message numbers supporting it}``. A topic no message supports is dropped:
    the belief about it would rest on nothing the learner wrote."""
    try:
        raw = json.loads(_extract_json(content))["interests"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return {}
    if not isinstance(raw, list):
        return {}
    tags: dict[str, set[int]] = {}
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("messages"), list):
            continue
        topic = str(entry.get("topic", "")).strip()
        support = {
            int(n)
            for n in entry["messages"]
            if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= n_messages
        }
        if topic and support and topic not in tags:
            tags[topic] = support
        if len(tags) >= INTERESTS_MAX_TAGS:
            break
    return tags


def _interest_sample(ctx: EstimatorContext) -> list[Message]:
    return [m for m in ctx.messages if m.content.strip()][-INTERESTS_MAX_MESSAGES:]


async def _fingerprint_interests(ctx: EstimatorContext) -> str | None:
    return _digest(str(m.id) for m in _interest_sample(ctx))


async def _estimate_interests(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    sample = _interest_sample(ctx)
    if not sample:
        return None, Usage()
    text = "\n".join(
        f"{i}. {m.content[:INTERESTS_MAX_CHARS_PER_MESSAGE]}" for i, m in enumerate(sample, 1)
    )
    completion = await ctx.llm.complete(
        PROFILE_LLM_ROLE,
        [ChatMessage(role=ChatRole.USER, content=f"Learner's messages:\n{text}")],
        system=_INTERESTS_SYSTEM_PROMPT,
        max_tokens=256,
        json_output=True,
    )
    tags = _parse_interests(completion.content, len(sample))
    if not tags:
        return None, completion.usage
    # Per topic, the share of the sampled messages that bring it up.
    beliefs: dict[str, Beta] = {}
    for topic, support in tags.items():
        belief = _flat()
        for i, message in enumerate(sample, 1):
            belief = belief.observe(1.0 if i in support else 0.0, ctx.weight(message.created_at))
        beliefs[topic] = belief
    ranked = sorted(tags, key=lambda t: -beliefs[t].mean)
    return _estimate(ranked, beliefs), completion.usage


def _syllable_count(word: str) -> int:
    word = word.lower().strip(".,!?;:\"'()")
    if not word:
        return 0
    vowels = "aeiouy"
    count = 0
    prev_was_vowel = False
    for ch in word:
        is_vowel = ch in vowels
        if is_vowel and not prev_was_vowel:
            count += 1
        prev_was_vowel = is_vowel
    if word.endswith("e") and count > 1:
        count -= 1
    return max(count, 1)


async def _estimate_message_writing_complexity(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    graded = [m for m in ctx.messages if len(m.content.split()) >= WRITING_MIN_WORDS_PER_MESSAGE]
    if sum(len(m.content.split()) for m in graded) < READING_LEVEL_MIN_WORDS:
        return None, Usage()
    # One grade per message, so a learner who writes alike every time settles it quickly.
    belief = NormalGamma.prior(WRITING_PRIOR_GRADE, WRITING_GRADE_SCALE)
    for m in graded:
        belief = belief.observe(_grade(m.content), ctx.weight(m.created_at))
    text = " ".join(m.content for m in ctx.messages if m.content.strip())
    return _estimate(max(0.0, round(_grade(text), 1)), {"grade": belief}), Usage()


def _grade(text: str) -> float:
    """Flesch-Kincaid grade of one piece of text."""
    words = text.split()
    sentences = max(1, sum(text.count(c) for c in ".!?"))
    syllables = sum(_syllable_count(w) for w in words)
    return 0.39 * (len(words) / sentences) + 11.8 * (syllables / len(words)) - 15.59


async def _estimate_session_logistics(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    sessions = _cluster_sessions(
        _observations(ctx.events), gap_minutes=get_settings().profile_session_gap_minutes
    )
    if len(sessions) < SESSION_LOGISTICS_MIN_SESSIONS:
        return None, Usage()
    length = NormalGamma.prior(math.log(SESSION_PRIOR_MINUTES), SESSION_LOG_SCALE)
    hour = Dirichlet.prior(str(h) for h in range(24))
    durations, hours = [], []
    for session_events in sessions:
        start, end = session_events[0].created_at, session_events[-1].created_at
        durations.append(max(1.0, (end - start).total_seconds() / 60.0))
        hours.append(start.hour)
        w = ctx.weight(end)
        length = length.observe(math.log(durations[-1]), w)
        hour = hour.observe(str(start.hour), w)
    value = {
        "typical_session_minutes": round(statistics.median(durations), 1),
        "preferred_hour_utc": statistics.mode(hours),
    }
    return _estimate(value, {"minutes": length, "hour": hour}), Usage()


# --- Stated claims (W4) ---------------------------------------------------------


@dataclass(frozen=True)
class StatedClaim:
    mean: float
    at: datetime


async def _stated_claims(
    ctx: EstimatorContext, dimension: stated.ClaimDimension
) -> dict[str | None, StatedClaim]:
    """The learner's latest claim per target: saying it again replaces what they said."""
    rows = await ctx.session.execute(
        select(LearningEvent.payload, LearningEvent.created_at)
        .where(
            LearningEvent.learner_id == ctx.learner_id,
            LearningEvent.event_type == stated.STATED_CLAIM_EVENT,
            LearningEvent.payload["dimension"].astext == dimension,
        )
        .order_by(LearningEvent.created_at, LearningEvent.id)
    )
    latest: dict[str | None, StatedClaim] = {}
    for payload, at in rows.all():
        mean = payload.get("mean")
        if isinstance(mean, int | float):
            latest[payload.get("target")] = StatedClaim(float(mean), at)
    return latest


def _seeded(base: Beta, claim: StatedClaim | None, ctx: EstimatorContext) -> Beta:
    """``base`` moved by a stated claim at low weight, which ages like any evidence."""
    if claim is None:
        return base
    return base.observe(claim.mean, stated.STATED_PRIOR_STRENGTH * ctx.weight(claim.at))


# --- format_beliefs (W1) -------------------------------------------------------

FORMAT_EVIDENCE_KEEP = 0.97
"""How much of a format belief's evidence survives each new attempt, so older attempts fade
and the belief stays responsive. Uncalibrated."""


async def _item_types(session: AsyncSession, item_ids: Iterable[str]) -> dict[str, str]:
    """``{item_id: item_type}`` for the questions that still exist. A task to do (W8) is not a
    format to choose between: the component decides it."""
    ids = {uuid.UUID(i) for i in item_ids}
    if not ids:
        return {}
    rows = await session.execute(
        select(Item.id, Item.item_type).where(
            Item.id.in_(ids), Item.item_type != ItemType.PERFORMANCE
        )
    )
    return {str(item_id): item_type for item_id, item_type in rows.all()}


def _has_prediction(event: LearningEvent) -> bool:
    return bool(event.payload.get("item_id")) and isinstance(
        event.payload.get("predicted"), int | float
    )


FORMAT_RETENTION_LOOKBACK_DAYS = 90
"""How far back the retained belief reads. Its own query, not the refresh window: that window is
a count of rows, which a heavy learner can fill in under a week, and a delayed outcome needs
both ends of a gap of a week or more. Uncalibrated."""


async def _attempts_for_retention(session: AsyncSession, learner_id: uuid.UUID) -> list[Attempt]:
    """Every observation row in the lookback, one per component, with its item's format.

    Read raw rather than through ``_observations``, which collapses an answer's per-component
    rows: Part B pairs attempts per component, and needs the rows to count an answer once.
    """
    since = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=FORMAT_RETENTION_LOOKBACK_DAYS)
    rows = await session.execute(
        select(
            LearningEvent.kc_id,
            LearningEvent.attempt_id,
            LearningEvent.payload,
            LearningEvent.created_at,
            Item.item_type,
        )
        .join(Item, cast(Item.id, String) == LearningEvent.payload["item_id"].astext)
        .where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.event_type == "observation",
            LearningEvent.created_at >= since,
            Item.item_type != ItemType.PERFORMANCE,
        )
    )
    attempts = []
    for kc_id, attempt_id, payload, created_at, item_type in rows.all():
        observed = payload.get("observed_at")
        predicted = payload.get("predicted")
        attempts.append(
            Attempt(
                kc_id=kc_id,
                attempt_id=attempt_id,
                observed_at=_utc(datetime.fromisoformat(observed) if observed else created_at),
                item_type=item_type,
                score=float(payload.get("score") or 0.0),
                predicted=float(predicted) if isinstance(predicted, int | float) else None,
                hints_used=int(payload.get("hints_used") or 0),
                prior_attempts=int(payload.get("prior_attempts") or 0),
                taught_first=payload.get("taught_first") is True,
            )
        )
    return attempts


async def _estimate_format_beliefs(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    """A Beta belief per question format about how often the learner beats the tracer's
    expectation on it (Part A), and a ``retained`` belief judged by what they still did days
    later (Part B), which the planner draws from. Recomputed on every refresh, so replay-safe.
    Reads events only: it writes nothing to mastery state."""
    graded = [e for e in _observations(ctx.events) if _has_prediction(e)]
    if not graded:
        return None, Usage()
    types = await _item_types(ctx.session, (e.payload["item_id"] for e in graded))
    # A stated claim seeds that format's belief (W4), and old evidence fades back to it.
    claims = await _stated_claims(ctx, stated.FORMAT)
    priors = {t: _seeded(Beta.prior(), claims.get(t), ctx) for t in set(types.values())}
    beliefs: dict[str, Beta] = {}
    counts: Counter[str] = Counter()
    for e in graded:
        item_type = types.get(e.payload["item_id"])
        if item_type is None:
            continue
        outcome = format_outcome(
            float(e.payload.get("score") or 0.0), float(e.payload["predicted"])
        )
        weight = evidence.weigh(
            evidence.FORMAT_ANSWER,
            hints_used=e.payload.get("hints_used") or 0,
            prior_attempts=e.payload.get("prior_attempts") or 0,
        ).value
        prior = priors[item_type]
        beliefs[item_type] = (
            beliefs.get(item_type, prior)
            .forget(FORMAT_EVIDENCE_KEEP, prior)
            .observe(outcome, weight * ctx.weight(e.created_at))
        )
        counts[item_type] += 1
    qualifying = {t for t, n in counts.items() if n >= FORMAT_EFFECTIVENESS_MIN_PER_TYPE}
    if len(qualifying) < FORMAT_EFFECTIVENESS_MIN_TYPES:
        return None, Usage()
    settings = get_settings()
    updates = delayed_updates(
        await _attempts_for_retention(ctx.session, ctx.learner_id),
        min_days=settings.retention_min_days,
        probe_days=settings.retention_probe_days,
    )
    aged = [
        FormatUpdate(u.item_type, u.outcome, u.weight * ctx.weight(u.at), u.at) for u in updates
    ]
    retained = retained_beliefs(
        {t: beliefs[t] for t in qualifying}, aged, keep=FORMAT_EVIDENCE_KEEP
    )
    value = {
        t: {
            "alpha": beliefs[t].alpha,
            "beta": beliefs[t].beta,
            "n": counts[t],
            "retained": {
                "alpha": retained[t][0].alpha,
                "beta": retained[t][0].beta,
                "n": retained[t][1],
            },
        }
        | ({"stated": claims[t].mean} if t in claims else {})
        for t in qualifying
    }
    # The planner draws from the retained beliefs, so their spread is the dimension's.
    return _estimate(value, {t: retained[t][0] for t in qualifying}), Usage()


# --- Context & preferences: note format -------------------------------------

NOTE_FORMAT_MIN_CHOICES = 3
NOTE_FORMATS = tuple(o for o in CATALOG["note_format"].options if o != AUTO)


async def _estimate_note_format(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    """The learner's settled note format, read from real explicit ``Note.format`` choices.

    No behavioral signal for written-material preference exists before notes ship, so this
    dimension is *earned* from the format toggle itself (spec §6.3): >= 3 explicit choices
    with a strict majority - value = the majority format, uncertainty = 1 - its share.
    Anything less emits nothing and the notes format-cascade falls through to heuristics.
    """
    rows = (
        await ctx.session.execute(
            select(Note.format, Note.updated_at).where(
                Note.learner_id == ctx.learner_id, Note.format.is_not(None)
            )
        )
    ).all()
    if len(rows) < NOTE_FORMAT_MIN_CHOICES:
        return None, Usage()
    counts = Counter(fmt for fmt, _ in rows)
    fmt, top = counts.most_common(1)[0]
    if top * 2 <= len(rows):  # need a strict majority, not a plurality
        return None, Usage()
    # Over every format a note can take, so the ones never chosen still count against it.
    belief = Dirichlet.prior({*NOTE_FORMATS, *counts})
    for choice, at in rows:
        belief = belief.observe(choice, ctx.weight(at))
    return _estimate(fmt, {"note_format": belief}), Usage()


# --- Steering (W4) ---------------------------------------------------------------

STEERING_BY_GUIDANCE = {"guided": 0.8, "exploration": 0.2}
"""An explicit guidance setting, read as a weak claim about steering. It stays a setting."""


async def _steering_responses(ctx: EstimatorContext) -> list[tuple[float, datetime]]:
    """``(took Guru's lead: 1 or 0, when)`` for each offer the learner answered.

    A detour offered in exploration mode (S11) that was then taken counts 1, one declined 0;
    a probe offer accepted counts 1 and declined 0. A probe that ran by itself, because the
    learner switched that on, was not a choice and is not counted.
    """
    rows = (
        await ctx.session.execute(
            select(
                LearningEvent.event_type,
                LearningEvent.kc_id,
                LearningEvent.payload,
                LearningEvent.created_at,
            )
            .where(
                LearningEvent.learner_id == ctx.learner_id,
                LearningEvent.event_type.in_(
                    (
                        mastery.DETOUR_EVENT,
                        mastery.DETOUR_OUTCOME_EVENT,
                        mastery.PROBE_RESPONSE_EVENT,
                    )
                ),
            )
            .order_by(LearningEvent.created_at, LearningEvent.id)
        )
    ).all()
    responses: list[tuple[float, datetime]] = []
    offered: set[tuple[object, object]] = set()
    for event_type, kc_id, payload, at in rows:
        route = (kc_id, payload.get("prereq_kc_id"))
        if event_type == mastery.DETOUR_EVENT:
            if payload.get("proposed") is True:
                offered.add(route)
        elif event_type == mastery.DETOUR_OUTCOME_EVENT:
            if route in offered:
                offered.discard(route)
                responses.append((0.0 if payload.get("outcome") == "skipped" else 1.0, at))
        elif payload.get("decision") in ("accept", "decline"):
            responses.append((1.0 if payload["decision"] == "accept" else 0.0, at))
    return responses


async def _guidance_setting(ctx: EstimatorContext) -> StatedClaim | None:
    row = (
        await ctx.session.execute(
            select(LearnerPreference.value, LearnerPreference.updated_at)
            .where(
                LearnerPreference.learner_id == ctx.learner_id,
                LearnerPreference.key == "guidance",
            )
            .order_by(LearnerPreference.updated_at.desc())
            .limit(1)
        )
    ).first()
    if row is None or row.value not in STEERING_BY_GUIDANCE:
        return None
    return StatedClaim(STEERING_BY_GUIDANCE[row.value], row.updated_at)


async def _estimate_steering(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    """How much the learner wants Guru to take the initiative: seeded by what they said and by
    their guidance setting, moved by what they did with Guru's offers."""
    claim = (await _stated_claims(ctx, stated.STEERING)).get(None)
    setting = await _guidance_setting(ctx)
    responses = await _steering_responses(ctx)
    if claim is None and setting is None and not responses:
        return None, Usage()
    belief = _seeded(_seeded(Beta.prior(), setting, ctx), claim, ctx)
    for took, at in responses:
        belief = belief.observe(took, ctx.weight(at))
    return _estimate(round(belief.mean, 2), {"steering": belief}), Usage()


DIMENSION_SPECS: list[DimensionSpec] = [
    DimensionSpec(
        key="pace",
        kind="trait",
        source="behavioral",
        estimate=_estimate_pace,
        label="Answer speed",
        observation=(
            "Median seconds per graded answer, and whether the second half of your answers "
            "was faster or slower than the first."
        ),
    ),
    DimensionSpec(
        key="optimal_challenge",
        kind="trait",
        source="behavioral",
        estimate=_estimate_optimal_challenge,
        label="Difficulty where you score in the middle",
        observation=(
            "Average difficulty of the questions you scored between 0.4 and 0.8 on. Where "
            "too few such answers exist it averages every question instead."
        ),
    ),
    DimensionSpec(
        key="error_type",
        kind="trait",
        source="behavioral",
        estimate=_estimate_error_type,
        fingerprint=_fingerprint_error_type,
        label="How your wrong answers were classified",
        observation=(
            "A model's reading of up to ten incorrect answers as conceptual, procedural, or "
            "careless. A classification of the answers, not a diagnosis of you."
        ),
    ),
    DimensionSpec(
        key="within_session_accuracy_drift",
        kind="trait",
        source="behavioral",
        estimate=_estimate_within_session_accuracy_drift,
        label="Accuracy drift within a session",
        observation=(
            "Average change in score from the first half of a session to the second. "
            "Difficulty is not held constant across a session, so a drop is not evidence of "
            "a limit on how much you can hold at once."
        ),
    ),
    DimensionSpec(
        key="help_seeking",
        kind="trait",
        source="behavioral",
        estimate=_estimate_help_seeking,
        label="Hints used per question",
        observation="Average number of hints taken across your graded answers.",
    ),
    DimensionSpec(
        key="persistence",
        kind="trait",
        source="behavioral",
        estimate=_estimate_persistence,
        label="Retries after a wrong answer",
        observation=(
            "Share of questions you first scored below 0.5 on that you tried again rather "
            "than leaving."
        ),
    ),
    DimensionSpec(
        key="engagement",
        kind="state",
        source="behavioral",
        estimate=_estimate_engagement,
        label="Longest run of wrong answers, most recent session",
        observation=(
            "Inverted so a higher number is a shorter run. Reads one session only, so it "
            "describes that session rather than how engaged you are."
        ),
    ),
    DimensionSpec(
        key="goal_orientation",
        kind="trait",
        source="self_report",
        estimate=_estimate_goal_orientation,
        fingerprint=_fingerprint_goal_orientation,
        label="What your stated goals are aiming at",
        observation="A model's reading of the goals you wrote for your recent conversations.",
    ),
    DimensionSpec(
        key="interests",
        kind="trait",
        source="behavioral",
        estimate=_estimate_interests,
        fingerprint=_fingerprint_interests,
        label="Topics in your messages",
        observation="Subjects a model picked out of the messages you have typed.",
        reads_messages=True,
    ),
    DimensionSpec(
        key="message_writing_complexity",
        kind="trait",
        source="behavioral",
        estimate=_estimate_message_writing_complexity,
        label="Writing complexity of your messages",
        observation=(
            "Readability grade of the text you have typed to the tutor. It measures how you "
            "write here — short, casual questions score low — not how well you read."
        ),
        reads_messages=True,
    ),
    DimensionSpec(
        key="session_logistics",
        kind="trait",
        source="behavioral",
        estimate=_estimate_session_logistics,
        label="When and how long you practise",
        observation="Median session length and the hour (UTC) your sessions most often start.",
    ),
    DimensionSpec(
        key="format_beliefs",
        kind="trait",
        source="behavioral",
        estimate=_estimate_format_beliefs,
        label="Which question formats help you remember",
        observation=(
            "Per question format, how often you did better than expected on a component when "
            "you answered it unaided a day or more after practising it that way. Answers at "
            "the time only set the starting guess; this steers which format is offered and "
            "says nothing about what you have mastered."
        ),
    ),
    DimensionSpec(
        key="steering",
        kind="trait",
        source="behavioral",
        estimate=_estimate_steering,
        label="How much you like Guru to take the lead",
        observation=(
            "Starts from what you told Guru and your guidance setting, then moves with whether "
            "you took the detours and checks Guru offered. 1 means you take its lead."
        ),
    ),
    DimensionSpec(
        key="note_format",
        kind="trait",
        source="behavioral",
        estimate=_estimate_note_format,
        label="Note format you choose",
        observation="The format you picked for a clear majority of your notes.",
    ),
]
"""The dimension catalog. Populated incrementally (see the learner-profile plan's commit
sequence) — each family's estimators are added here as they're implemented."""


_SPECS_BY_KEY = {spec.key: spec for spec in DIMENSION_SPECS}


def describe(key: str) -> tuple[str, str]:
    """``(label, observation)`` for a dimension key, or a plain fallback for an unknown one.

    Rows outlive the catalog: a dimension dropped from ``DIMENSION_SPECS`` leaves its stored
    rows behind (no migration — see the module docstring), and those still have to render.
    """
    spec = _SPECS_BY_KEY.get(key)
    if spec is None:
        return key.replace("_", " ").capitalize(), "No description recorded for this dimension."
    return spec.label, spec.observation


def reads_messages(key: str) -> bool:
    """Whether ``key`` is estimated from what the learner typed (O07); False for an unknown key."""
    spec = _SPECS_BY_KEY.get(key)
    return spec is not None and spec.reads_messages
