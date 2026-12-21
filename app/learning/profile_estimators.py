"""The learner-profile dimension catalog: pure/LLM estimators over a learner's history.

Same shape as ``kc_tagging.py``/``placement_inference.py``: numbered-list prompts for the
LLM-backed estimators, tolerant parsing, best-effort (an estimator that can't produce a
confident value returns ``None`` rather than fabricating one). ``DIMENSION_SPECS`` is the
single source of truth for the dimension catalog — adding or dropping a dimension is a change
to this list only, never a migration (see ``app/models/profile.py``).
"""

import hashlib
import json
import statistics
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any, Literal

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.learning import evidence
from app.learning.format_retention import (
    Attempt,
    delayed_updates,
    format_outcome,
    retained_beliefs,
)
from app.learning.posterior import Beta
from app.llm import ChatMessage, ChatRole, LLMClient, ModelRole, Usage
from app.models.assessment import Item, ItemType
from app.models.chat import Conversation, Message
from app.models.learning import LearningEvent
from app.models.note import Note

PROFILE_LLM_ROLE = ModelRole.FAST
"""Every LLM-backed profile estimator is a cheap classification task — the FAST tier."""

Kind = Literal["trait", "state"]
Source = Literal["behavioral", "self_report"]


@dataclass(frozen=True)
class DimensionEstimate:
    """One estimator's output: a JSON-serializable value plus its uncertainty."""

    value: Any
    uncertainty: float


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


def _uncertainty(n: int, *, floor: float = 0.15) -> float:
    """Shrink uncertainty as evidence accumulates. Same v1-heuristic spirit as placement's
    ability/uncertainty mapping — not calibrated, revisit once real data exists."""
    return max(floor, 1.0 / (1.0 + 0.3 * n))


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


async def _estimate_pace(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    seconds = [
        e.payload["latency_ms"] / 1000.0
        for e in _observations(ctx.events)
        if isinstance(e.payload.get("latency_ms"), int | float)
    ]
    if len(seconds) < PACE_MIN_EVENTS:
        return None, Usage()
    mid = len(seconds) // 2
    first_med = statistics.median(seconds[:mid])
    second_med = statistics.median(seconds[mid:])
    if second_med < first_med * 0.9:
        trend = "speeding_up"
    elif second_med > first_med * 1.1:
        trend = "slowing_down"
    else:
        trend = "stable"
    value = {"median_seconds": round(statistics.median(seconds), 1), "trend": trend}
    return DimensionEstimate(value=value, uncertainty=_uncertainty(len(seconds))), Usage()


async def _estimate_optimal_challenge(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    graded = _observations(ctx.events)
    if len(graded) < OPTIMAL_CHALLENGE_MIN_EVENTS:
        return None, Usage()
    band = [e for e in graded if 0.4 <= e.payload.get("score", 0.0) <= 0.8]
    if len(band) >= OPTIMAL_CHALLENGE_MIN_EVENTS:
        difficulty = statistics.mean(e.payload.get("difficulty", 0.0) for e in band)
        uncertainty = _uncertainty(len(band))
    else:
        difficulty = statistics.mean(e.payload.get("difficulty", 0.0) for e in graded)
        uncertainty = min(1.0, _uncertainty(len(graded)) + 0.2)  # fallback: wider uncertainty
    return DimensionEstimate(value=round(difficulty, 2), uncertainty=uncertainty), Usage()


async def _estimate_within_session_accuracy_drift(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    sessions = _cluster_sessions(
        _observations(ctx.events), gap_minutes=get_settings().profile_session_gap_minutes
    )
    deltas = []
    for session_events in sessions:
        if len(session_events) < COGNITIVE_LOAD_MIN_SESSION_EVENTS:
            continue
        mid = len(session_events) // 2
        first_acc = statistics.mean(e.payload.get("score", 0.0) for e in session_events[:mid])
        second_acc = statistics.mean(e.payload.get("score", 0.0) for e in session_events[mid:])
        deltas.append(second_acc - first_acc)
    if not deltas:
        return None, Usage()
    value = round(statistics.mean(deltas), 3)
    return DimensionEstimate(value=value, uncertainty=_uncertainty(len(deltas))), Usage()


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


def _parse_error_types(content: str, n_candidates: int) -> dict[str, int]:
    counts = dict.fromkeys(_ERROR_TYPES, 0)
    try:
        raw = json.loads(_extract_json(content))["classifications"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return counts
    if not isinstance(raw, list):
        return counts
    seen: set[int] = set()
    for entry in raw:
        try:
            index = int(entry["item"])
            label = str(entry["type"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 1 <= index <= n_candidates or label not in _ERROR_TYPES or index in seen:
            continue
        seen.add(index)
        counts[label] += 1
    return counts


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
    counts = _parse_error_types(completion.content, len(candidates))
    total = sum(counts.values())
    if total == 0:
        return None, completion.usage
    distribution = {k: round(v / total, 2) for k, v in counts.items()}
    return DimensionEstimate(value=distribution, uncertainty=_uncertainty(total)), completion.usage


# --- Metacognition & self-regulation ---------------------------------------

HELP_SEEKING_MIN_EVENTS = 3
PERSISTENCE_MIN_ITEMS = 2


async def _estimate_help_seeking(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    hints = [
        e.payload["hints_used"]
        for e in _observations(ctx.events)
        if isinstance(e.payload.get("hints_used"), int)
    ]
    if len(hints) < HELP_SEEKING_MIN_EVENTS:
        return None, Usage()
    value = round(statistics.mean(hints), 2)
    return DimensionEstimate(value=value, uncertainty=_uncertainty(len(hints))), Usage()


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
    bounced = sum(
        1
        for attempts in qualifying
        if any(a.payload.get("score", 0.0) >= 0.5 for a in attempts[1:])
    )
    value = round(bounced / len(qualifying), 2)
    return DimensionEstimate(value=value, uncertainty=_uncertainty(len(qualifying))), Usage()


# --- Motivation & affect ----------------------------------------------------

ENGAGEMENT_MIN_SESSION_EVENTS = 3
GOAL_ORIENTATIONS = ("mastery", "performance")

_GOAL_ORIENTATION_SYSTEM_PROMPT = (
    "A learner stated one or more goals for what they want to learn. Classify their "
    'predominant orientation: "mastery" (focused on understanding and skill for its own '
    'sake) or "performance" (focused on grades, scores, or proving ability to others). '
    'Respond with ONLY a JSON object {"orientation": "mastery"|"performance", "confidence": '
    "<0.0-1.0>} and nothing else."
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
    return DimensionEstimate(value=value, uncertainty=_uncertainty(len(latest))), Usage()


def _parse_goal_orientation(content: str) -> dict[str, Any] | None:
    try:
        data = json.loads(_extract_json(content))
        orientation = str(data["orientation"])
        confidence = float(data.get("confidence", 0.5))
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None
    if orientation not in GOAL_ORIENTATIONS:
        return None
    return {"orientation": orientation, "confidence": max(0.0, min(1.0, confidence))}


async def _recent_goals(ctx: EstimatorContext) -> list[str]:
    return [
        g
        for g in (
            await ctx.session.scalars(
                select(Conversation.goal)
                .where(Conversation.learner_id == ctx.learner_id, Conversation.goal.is_not(None))
                .order_by(Conversation.created_at.desc())
                .limit(5)
            )
        ).all()
        if g
    ]


async def _fingerprint_goal_orientation(ctx: EstimatorContext) -> str | None:
    return _digest(await _recent_goals(ctx))


async def _estimate_goal_orientation(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    goals = await _recent_goals(ctx)
    if not goals:
        return None, Usage()
    prompt = "Learner's stated goals:\n" + "\n".join(f"- {g}" for g in goals)
    completion = await ctx.llm.complete(
        PROFILE_LLM_ROLE,
        [ChatMessage(role=ChatRole.USER, content=prompt)],
        system=_GOAL_ORIENTATION_SYSTEM_PROMPT,
        max_tokens=128,
        json_output=True,
    )
    parsed = _parse_goal_orientation(completion.content)
    if parsed is None:
        return None, completion.usage
    uncertainty = max(0.15, 1.0 - parsed["confidence"])
    return DimensionEstimate(value=parsed, uncertainty=uncertainty), completion.usage


# --- Context & preferences --------------------------------------------------

INTERESTS_MAX_MESSAGES = 20
INTERESTS_MAX_CHARS_PER_MESSAGE = 500
INTERESTS_MAX_TAGS = 5
READING_LEVEL_MIN_WORDS = 30
SESSION_LOGISTICS_MIN_SESSIONS = 2
FORMAT_EFFECTIVENESS_MIN_TYPES = 2
FORMAT_EFFECTIVENESS_MIN_PER_TYPE = 3

_INTERESTS_SYSTEM_PROMPT = (
    "A learner's own chat messages are shown below. Extract up to 5 short topics or "
    "interests that could be used to pick relatable examples and analogies when teaching "
    'them (e.g. "basketball", "cooking", "video games"). Only include things the messages '
    "actually give evidence for — do not guess. Respond with ONLY a JSON object "
    '{"interests": ["<topic>", ...]} and nothing else. If nothing applies, return an empty list.'
)


def _parse_interests(content: str) -> list[str]:
    try:
        raw = json.loads(_extract_json(content))["interests"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    tags: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in tags:
            tags.append(text)
        if len(tags) >= INTERESTS_MAX_TAGS:
            break
    return tags


def _interest_sample(ctx: EstimatorContext) -> list[Message]:
    return [m for m in ctx.messages if m.content.strip()][-INTERESTS_MAX_MESSAGES:]


async def _fingerprint_interests(ctx: EstimatorContext) -> str | None:
    return _digest(str(m.id) for m in _interest_sample(ctx))


async def _estimate_interests(ctx: EstimatorContext) -> tuple[DimensionEstimate | None, Usage]:
    sample = [m.content for m in _interest_sample(ctx)]
    if not sample:
        return None, Usage()
    text = "\n".join(m[:INTERESTS_MAX_CHARS_PER_MESSAGE] for m in sample)
    completion = await ctx.llm.complete(
        PROFILE_LLM_ROLE,
        [ChatMessage(role=ChatRole.USER, content=f"Learner's messages:\n{text}")],
        system=_INTERESTS_SYSTEM_PROMPT,
        max_tokens=128,
        json_output=True,
    )
    interests = _parse_interests(completion.content)
    if not interests:
        return None, completion.usage
    return (
        DimensionEstimate(value=interests, uncertainty=_uncertainty(len(sample))),
        completion.usage,
    )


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
    text = " ".join(m.content for m in ctx.messages if m.content.strip())
    words = text.split()
    if len(words) < READING_LEVEL_MIN_WORDS:
        return None, Usage()
    sentences = max(1, sum(text.count(c) for c in ".!?"))
    syllables = sum(_syllable_count(w) for w in words)
    grade = 0.39 * (len(words) / sentences) + 11.8 * (syllables / len(words)) - 15.59
    value = max(0.0, round(grade, 1))
    return DimensionEstimate(value=value, uncertainty=_uncertainty(len(words) // 10)), Usage()


async def _estimate_session_logistics(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    sessions = _cluster_sessions(
        _observations(ctx.events), gap_minutes=get_settings().profile_session_gap_minutes
    )
    if len(sessions) < SESSION_LOGISTICS_MIN_SESSIONS:
        return None, Usage()
    durations, hours = [], []
    for session_events in sessions:
        start, end = session_events[0].created_at, session_events[-1].created_at
        durations.append(max(1.0, (end - start).total_seconds() / 60.0))
        hours.append(start.hour)
    value = {
        "typical_session_minutes": round(statistics.median(durations), 1),
        "preferred_hour_utc": statistics.mode(hours),
    }
    return DimensionEstimate(value=value, uncertainty=_uncertainty(len(sessions))), Usage()


async def _estimate_score_by_format(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    graded = [e for e in _observations(ctx.events) if e.payload.get("item_id")]
    if not graded:
        return None, Usage()
    item_ids = {uuid.UUID(e.payload["item_id"]) for e in graded}
    items = {
        item.id: item
        for item in (await ctx.session.scalars(select(Item).where(Item.id.in_(item_ids)))).all()
    }
    by_type: dict[str, list[LearningEvent]] = {}
    for e in graded:
        item = items.get(uuid.UUID(e.payload["item_id"]))
        if item is not None:
            by_type.setdefault(item.item_type, []).append(e)
    qualifying = {
        t: evs for t, evs in by_type.items() if len(evs) >= FORMAT_EFFECTIVENESS_MIN_PER_TYPE
    }
    if len(qualifying) < FORMAT_EFFECTIVENESS_MIN_TYPES:
        return None, Usage()
    value = {
        t: {
            "mean_score": round(statistics.mean(e.payload.get("score", 0.0) for e in evs), 2),
            "mean_difficulty": round(
                statistics.mean(e.payload.get("difficulty", 0.0) for e in evs), 2
            ),
            "n": len(evs),
        }
        for t, evs in qualifying.items()
    }
    total = sum(len(evs) for evs in qualifying.values())
    return DimensionEstimate(value=value, uncertainty=_uncertainty(total)), Usage()


# --- format_beliefs (W1) -------------------------------------------------------

FORMAT_EVIDENCE_KEEP = 0.97
"""How much of a format belief's evidence survives each new attempt, so older attempts fade
and the belief stays responsive. Uncalibrated."""


async def _item_types(session: AsyncSession, item_ids: Iterable[str]) -> dict[str, str]:
    """``{item_id: item_type}`` for the items that still exist."""
    ids = {uuid.UUID(i) for i in item_ids}
    if not ids:
        return {}
    rows = await session.execute(select(Item.id, Item.item_type).where(Item.id.in_(ids)))
    return {str(item_id): item_type for item_id, item_type in rows.all()}


def _has_prediction(event: LearningEvent) -> bool:
    return bool(event.payload.get("item_id")) and isinstance(
        event.payload.get("predicted"), int | float
    )


FORMAT_RETENTION_LOOKBACK_DAYS = 90
"""How far back the retained belief reads. Its own query, not the refresh window: that window is
a count of rows, which a heavy learner can fill in under a week, and a delayed outcome needs
both ends of a gap of a week or more. Uncalibrated."""


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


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
    prior = Beta.prior()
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
        beliefs[item_type] = (
            beliefs.get(item_type, prior)
            .forget(FORMAT_EVIDENCE_KEEP, prior)
            .observe(outcome, weight)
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
    retained = retained_beliefs(
        {t: beliefs[t] for t in qualifying}, updates, keep=FORMAT_EVIDENCE_KEEP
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
        for t in qualifying
    }
    # The planner draws from the retained beliefs, so their spread is the dimension's.
    uncertainty = statistics.mean(retained[t][0].uncertainty for t in qualifying)
    return DimensionEstimate(value=value, uncertainty=uncertainty), Usage()


# --- Context & preferences: note format -------------------------------------

NOTE_FORMAT_MIN_CHOICES = 3


async def _estimate_note_format(
    ctx: EstimatorContext,
) -> tuple[DimensionEstimate | None, Usage]:
    """The learner's settled note format, read from real explicit ``Note.format`` choices.

    No behavioral signal for written-material preference exists before notes ship, so this
    dimension is *earned* from the format toggle itself (spec §6.3): >= 3 explicit choices
    with a strict majority - value = the majority format, uncertainty = 1 - its share.
    Anything less emits nothing and the notes format-cascade falls through to heuristics.
    """
    rows = await ctx.session.scalars(
        select(Note.format).where(Note.learner_id == ctx.learner_id, Note.format.is_not(None))
    )
    choices = list(rows.all())
    if len(choices) < NOTE_FORMAT_MIN_CHOICES:
        return None, Usage()
    counts = Counter(choices)
    fmt, top = counts.most_common(1)[0]
    if top * 2 <= len(choices):  # need a strict majority, not a plurality
        return None, Usage()
    share = top / len(choices)
    return DimensionEstimate(value=fmt, uncertainty=round(1.0 - share, 2)), Usage()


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
        key="score_by_format",
        kind="trait",
        source="behavioral",
        estimate=_estimate_score_by_format,
        label="Scores by question format",
        observation=(
            "Mean score and mean difficulty per question format. Formats are not matched on "
            "difficulty or topic, so a higher score is not evidence a format teaches better."
        ),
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
