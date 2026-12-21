"""Pure policy logic for the adaptive lesson plan (MASTERPLAN §4.6, TECHNICAL_DESIGN §7.7).

No DB access here — ``app/services/lesson_plan.py`` owns the I/O (candidate KCs, mastery,
profile, persistence) and converts ORM rows to the small decoupled types below (mirrors
``placement_inference.py``'s ``KCCandidate``). Keeping the graph algorithms and step-revision
policy pure makes them unit-testable in isolation from the database.
"""

import json
import math
import random
import uuid
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, NotRequired, TypedDict

from app.learning import prerequisites as prereq_index
from app.learning.placement_inference import KCCandidate
from app.learning.posterior import (
    Belief,
    Beta,
    NormalGamma,
    band,
    from_json,
    thompson_choice,
)
from app.llm import ChatMessage, ChatRole, LLMClient, ModelRole, Usage

OBJECTIVE_ROLE = ModelRole.FAST
"""Objective selection is a cheap classification task — same tier as placement inference."""

StepType = Literal["new", "review", "detour"]

DETOUR_ITEM_TYPE = "short"
"""What a detour step asks with, whatever the learner's format preference says (S11).

A detour is a hypothesis — "the reason you cannot do this is that you cannot do that yet" —
and ordinary practice on the prerequisite does not test it. An open question does: it produces
a failure kind and a per-component split on the *prerequisite*, so the answer says whether the
prerequisite is genuinely missing or whether the detour was a wrong turn. A format that cannot
say why an answer failed cannot test a claim about why an answer failed.

It deliberately overrides ``score_by_format``. That dimension is about which formats a learner
does well on, which is the wrong question to ask of a step whose purpose is to find something
out."""
StepStatus = Literal["pending", "active", "done", "proposed", "skipped"]
Guidance = Literal["guided", "exploration"]
DetourOutcome = Literal["mastered", "disproved", "skipped"]
PassedOver = Literal["placed", "easy", "reported"]
"""Why a new step was skipped without being mastered (W7): the starting probe suggested it is
known, or a run of unaided passes showed it is easy."""

_CLOSED = ("done", "skipped")

OPEN_DETOUR_STATUSES: frozenset[str] = frozenset({"pending", "active", "proposed"})
"""A detour step still in play. `proposed` counts: offering the same prerequisite twice while
the learner is still deciding on the first offer would be the planner not listening."""


class DetourNotOpen(Exception):
    """A decision named a detour that is not open, or accepted one that was never offered."""


DETOUR_DIAGNOSED = "diagnosed"
DETOUR_REPEATED_FAILURE = "repeated_failure"
"""Why a detour was taken. The first is the grader saying so outright (S09); the second is the
learner failing the same component repeatedly with a prerequisite still unmastered — no
diagnosis needed, which is what keeps detours reachable from objective items."""

DETOUR_EXTERNAL = "external"
"""A prerequisite written into the graph that lives in another subject (S24). Planned as a
detour so it shares the detour lifecycle — offered or taken per guidance, skippable, closed
with an outcome — but it is not a hypothesis about a struggle, so it is never disproved, sorts
just before the step that needs it rather than ahead of everything, and is practised in the
learner's preferred format rather than the diagnostic one."""


class StepDict(TypedDict):
    """One plan step, JSON-serializable (``kc_id`` is a ``str``, not a ``uuid.UUID``)."""

    kc_id: str
    order: int
    step_type: StepType
    status: StepStatus
    target_difficulty: float | None
    hint_density: str | None
    preferred_item_type: str | None
    # Set only on a "detour" step: the component the learner was actually trying to reach.
    # NotRequired because every plan written before detours existed has no such key, and a
    # revision must not have to migrate a plan to read it.
    detour_for: NotRequired[str | None]
    detour_reason: NotRequired[str | None]
    # When the learner actually started the detour (guided: on insertion; exploration: on
    # acceptance). Disproval only counts evidence from after it, so an old pass cannot close
    # a new detour. Absent on detours written before this existed — those are never disproved.
    opened_at: NotRequired[str | None]
    # When this detour step first entered the plan — stamped on insertion, in *both* guidance
    # modes, unlike `opened_at` (S11 fix round 2). This is what tells two steps on the same
    # route apart once a route has legitimately reopened: the route alone cannot, since a
    # route closed `"mastered"` is never barred from a later detour. Absent on detours written
    # before this existed.
    offered_at: NotRequired[str | None]
    detour_outcome: NotRequired[DetourOutcome | None]
    # Set only on an external detour (S24): the subject the prerequisite lives in, so the
    # step can say where it is from. Absent everywhere else.
    source_subject_id: NotRequired[str | None]
    # One line for the learner when the format chosen goes against what they said helps them
    # (W4). Absent on steps written before it existed.
    approach_note: NotRequired[str | None]
    source_subject_name: NotRequired[str | None]
    # A provisional component (S24) — a head start carried over a concept link, unconfirmed
    # here. Practice asks before it explains. Recomputed on every revision.
    check_first: NotRequired[bool]
    # A review that is also a delayed, independent retention check (S14): posed cold, with an
    # unseen written question. Recomputed on every revision.
    retention_check: NotRequired[bool]
    # A review that is a transfer check (S14): posed cold, with a question set in a setting the
    # component was never practised in. Recomputed on every revision.
    transfer_check: NotRequired[bool]
    # Set only on a "new" step skipped as probably known (W7). Never a claim of mastery.
    passed_over: NotRequired[PassedOver | None]
    # The learner is offered a test-out here (W5, W7). Recomputed on every revision.
    offer_test_out: NotRequired[bool]


@dataclass(frozen=True)
class Detour:
    """A prerequisite to send the learner to before the component they are stuck on (S11)."""

    prereq_kc_id: uuid.UUID
    blocked_kc_id: uuid.UUID
    reason: str
    # How long the run of failures was when this was decided. Carried so the event log can
    # record how stuck the learner actually was, rather than only that a detour happened —
    # "detoured after two misses" and "detoured after six" are different situations and a
    # later look at whether detours help needs to be able to tell them apart.
    consecutive_failures: int = 0
    # Set only when `reason` is `DETOUR_EXTERNAL` (S24): which subject the prerequisite lives
    # in, so the inserted step can say where it is from.
    source_subject_id: uuid.UUID | None = None
    source_subject_name: str | None = None


def prerequisite_detour(
    *,
    blocked_kc_id: uuid.UUID,
    prerequisites: Sequence[uuid.UUID],
    prerequisite_names: Mapping[uuid.UUID, str],
    mastered: Iterable[uuid.UUID],
    diagnosed_name: str = "",
    consecutive_failures: int = 0,
    min_failures: int = 2,
) -> Detour | None:
    """Which prerequisite, if any, is worth investigating before the blocked component.

    Two independent triggers, deliberately. The grader naming a prerequisite (S09) is direct
    evidence and acts on a single answer — being told the failure is upstream is the whole
    point of asking. Repeated failure with an unmastered prerequisite is the behavioural
    fallback, and it exists because most generated items are MCQs, which produce no diagnosis
    at all; without it detours would only ever fire on open questions.

    Only *direct* prerequisites are considered. Jumping three levels back on one bad answer
    is not a teaching decision anyone would defend, and it is not needed: if the prerequisite
    the learner detours to is itself blocked, the next failure detours again, one level at a
    time.

    A diagnosed name that matches nothing here is dropped. The grader sees the question, not
    the graph, so it can name something true and irrelevant — or something that is not a
    component at all.
    """
    done = set(mastered)
    candidates = [kc_id for kc_id in prerequisites if kc_id not in done]
    if not candidates:
        return None  # nothing upstream is outstanding, so the difficulty is here
    if diagnosed_name:
        index, _ = prereq_index.index_by_name(
            [(str(kc_id), prerequisite_names.get(kc_id, "")) for kc_id in candidates]
        )
        target = index.get(prereq_index.normalise(diagnosed_name))
        if target is not None:
            return Detour(
                prereq_kc_id=uuid.UUID(target),
                blocked_kc_id=blocked_kc_id,
                reason=DETOUR_DIAGNOSED,
                consecutive_failures=consecutive_failures,
            )
    if consecutive_failures >= min_failures:
        # The first in the order given: the caller ranks the likeliest culprit first (W3).
        return Detour(
            prereq_kc_id=candidates[0],
            blocked_kc_id=blocked_kc_id,
            reason=DETOUR_REPEATED_FAILURE,
            consecutive_failures=consecutive_failures,
        )
    return None


@dataclass(frozen=True)
class Edge:
    """A prerequisite edge, decoupled from the ORM ``KCEdge``: mastering ``prereq_kc_id``
    should precede ``kc_id``."""

    prereq_kc_id: uuid.UUID
    kc_id: uuid.UUID


def prerequisite_closure(target_ids: Iterable[uuid.UUID], edges: Sequence[Edge]) -> set[uuid.UUID]:
    """Every target KC plus all of its transitive prerequisites (BFS backward over ``edges``)."""
    prereqs_of: dict[uuid.UUID, list[uuid.UUID]] = {}
    for edge in edges:
        prereqs_of.setdefault(edge.kc_id, []).append(edge.prereq_kc_id)

    closure: set[uuid.UUID] = set()
    queue: deque[uuid.UUID] = deque(target_ids)
    while queue:
        kc_id = queue.popleft()
        if kc_id in closure:
            continue
        closure.add(kc_id)
        queue.extend(prereqs_of.get(kc_id, []))
    return closure


class CyclicPrerequisites(Exception):
    """A prerequisite graph containing a cycle was handed to :func:`topo_sort` (S23).

    Raised rather than worked around. The leftovers used to be appended in tiebreak order,
    which does not fail — it produces *an order*, and the learner is then taught in it. A
    prerequisite cycle means at least one component is scheduled before something it was
    declared to depend on, and nothing downstream can tell that apart from a real ordering.

    Callers decide what to do about a cycle *before* asking for an order:
    ``prerequisites.acyclic`` drops the closing edges and reports them, which leaves the
    remaining order genuinely justified by the remaining edges. That is the difference between
    "we could not honour this constraint" and silently pretending there was none.
    """

    def __init__(self, unordered: Sequence[uuid.UUID]) -> None:
        self.unordered = list(unordered)
        super().__init__(
            f"{len(self.unordered)} knowledge components are in a prerequisite cycle: "
            + ", ".join(str(kc_id) for kc_id in self.unordered)
        )


def topo_sort(
    kc_ids: Iterable[uuid.UUID],
    edges: Sequence[Edge],
    tiebreak: Mapping[uuid.UUID, Any],
) -> list[uuid.UUID]:
    """Kahn's algorithm over ``kc_ids``, ties broken by ``tiebreak`` (e.g. ``(topic.slug,
    kc.slug)``). Edges touching a KC outside ``kc_ids`` are ignored — the caller is expected
    to pass a closed set (see :func:`prerequisite_closure`).

    Raises :class:`CyclicPrerequisites` if the edges do not admit an order. Run the graph
    through ``prerequisites.acyclic`` first if it might not.
    """
    nodes = set(kc_ids)
    indegree: dict[uuid.UUID, int] = dict.fromkeys(nodes, 0)
    successors: dict[uuid.UUID, list[uuid.UUID]] = {n: [] for n in nodes}
    for edge in edges:
        if edge.kc_id not in nodes or edge.prereq_kc_id not in nodes:
            continue
        successors[edge.prereq_kc_id].append(edge.kc_id)
        indegree[edge.kc_id] += 1

    def _key(n: uuid.UUID) -> Any:
        """Total, and the same shape for every node — which the fallback used not to be.

        ``tiebreak`` maps this subject's KCs to integers, so returning the bare UUID for a KC
        it does not cover produced a list mixing ints and UUIDs, and sorting that raises
        ``TypeError``. The docstring above promises these are tolerated, so a cross-subject
        prerequisite reaching here did not order the plan badly — it stopped the plan existing
        (S24). Unknown nodes now sort after known ones, deterministically by id.
        """
        known = tiebreak.get(n)
        return (0, known, "") if known is not None else (1, 0, str(n))

    ready = sorted((n for n in nodes if indegree[n] == 0), key=_key)
    ordered: list[uuid.UUID] = []
    while ready:
        node = ready.pop(0)
        ordered.append(node)
        newly_ready = []
        for succ in successors[node]:
            indegree[succ] -= 1
            if indegree[succ] == 0:
                newly_ready.append(succ)
        ready.extend(newly_ready)
        ready.sort(key=_key)

    if len(ordered) < len(nodes):
        raise CyclicPrerequisites(sorted(nodes.difference(ordered), key=_key))
    return ordered


def next_component(
    order: Sequence[uuid.UUID],
    edges: Sequence[Edge],
    *,
    known: Iterable[uuid.UUID],
    likely: Iterable[uuid.UUID] = (),
) -> uuid.UUID | None:
    """The component to teach next (W7): one the learner is ready for and does not have yet.

    ``known`` is ready or passed over: a conservative estimate alone would refuse everything
    after a probe, since a handful of answers cannot carry one. A component is ready once every
    prerequisite in ``order`` is known. Among those, one that is not ``likely`` known already
    comes first, then one that has prerequisites, so dependent knowledge gets tested, then
    ``order``.
    """
    have, probably = set(known), set(likely)
    planned = set(order)
    prereqs: dict[uuid.UUID, set[uuid.UUID]] = {}
    for edge in edges:
        if edge.prereq_kc_id in planned:
            prereqs.setdefault(edge.kc_id, set()).add(edge.prereq_kc_id)
    ready = [k for k in order if k not in have and prereqs.get(k, set()) <= have]
    return min(ready, key=lambda k: (k in probably, k not in prereqs), default=None)


def build_initial_steps(kc_order: Sequence[uuid.UUID], *, first: int = 0) -> list[StepDict]:
    """Bare step skeleton in topo order — no mastery/review/scaffolding awareness yet.

    Callers immediately run this through ``revise_steps`` to fill in status/hints; kept as a
    separate step so generation and every later revision share exactly the same status/order
    logic rather than duplicating it.
    """
    return [
        StepDict(
            kc_id=str(kc_id),
            order=i,
            step_type="new",
            status="pending",
            target_difficulty=None,
            hint_density=None,
            preferred_item_type=None,
        )
        for i, kc_id in enumerate(kc_order, start=first)
    ]


_OBJECTIVE_SYSTEM_PROMPT = (
    "A learner stated a goal for a subject. You are given a numbered list of candidate "
    "knowledge components in that subject. Select only the KCs that are the direct target of "
    "the learner's goal — not their prerequisites, which are handled separately. Respond with "
    'ONLY a JSON object {"kcs": [<candidate number>, ...]} and nothing else. If the goal '
    "doesn't clearly point at specific KCs, return an empty list."
)


async def select_objectives(
    client: LLMClient,
    goal: str,
    candidates: Sequence[KCCandidate],
    *,
    max_tokens: int = 512,
) -> tuple[list[uuid.UUID], Usage]:
    """Pick the KC(s) a learner's goal is actually about, from a numbered candidate list.

    No candidates, or a malformed/empty reply, ⇒ no objectives — best-effort; the caller
    falls back to targeting every KC in the subject rather than failing plan generation.
    """
    if not candidates:
        return [], Usage()
    completion = await client.complete(
        OBJECTIVE_ROLE,
        [ChatMessage(role=ChatRole.USER, content=_build_objective_prompt(goal, candidates))],
        system=_OBJECTIVE_SYSTEM_PROMPT,
        max_tokens=max_tokens,
        json_output=True,
    )
    return _parse_objectives(completion.content, candidates), completion.usage


def _build_objective_prompt(goal: str, candidates: Sequence[KCCandidate]) -> str:
    catalog = "\n".join(
        f"{i}. {kc.name}{f' — {kc.description}' if kc.description else ''}"
        for i, kc in enumerate(candidates, start=1)
    )
    return f"Candidate KCs:\n{catalog}\n\nLearner's goal:\n{goal}"


def _parse_objectives(content: str, candidates: Sequence[KCCandidate]) -> list[uuid.UUID]:
    try:
        raw = json.loads(_extract_json(content))["kcs"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    selected: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for entry in raw:
        try:
            index = int(entry)
        except (TypeError, ValueError):
            continue
        if not 1 <= index <= len(candidates):
            continue
        kc_id = candidates[index - 1].id
        if kc_id not in seen:
            seen.add(kc_id)
            selected.append(kc_id)
    return selected


def _extract_json(content: str) -> str:
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end < start:
        raise ValueError("no JSON object in reply")
    return content[start : end + 1]


# --- Profile-driven scaffolding ----------------------------------------------

HELP_SEEKING_LOW = 0.5
HELP_SEEKING_HIGH = 1.5
PERSISTENCE_HIGH = 0.6
"""v1-arbitrary thresholds on the profile_estimators value scales, same spirit as placement's
level->estimate mapping — not calibrated, revisit once real data exists."""


@dataclass(frozen=True)
class ScaffoldingHints:
    """Profile-driven teaching parameters. Every field defaults to a neutral value — a
    dimension that hasn't been computed yet never blocks plan generation."""

    target_difficulty: float | None = None
    hint_density: str | None = None  # "low" | "medium" | "high"
    preferred_item_type: str | None = None
    pacing: str = "standard"  # "brisk" | "standard" | "unhurried"
    example_tags: list[str] = field(default_factory=list)
    # Set when the format chosen is not the one the learner said helps, because the evidence
    # favours it (W4).
    approach_note: str | None = None


APPROACH_NOTE = "Trying a different approach because it is working better for you."

PACE_CHANGE = 0.1
"""How much faster or slower the later answers must be for pace to count as changing."""


def pace_trend(early_log_seconds: float, late_log_seconds: float) -> str:
    """``speeding_up``, ``slowing_down`` or ``stable``, from typical answer times (as logs)."""
    if late_log_seconds < early_log_seconds + math.log(1.0 - PACE_CHANGE):
        return "speeding_up"
    if late_log_seconds > early_log_seconds + math.log(1.0 + PACE_CHANGE):
        return "slowing_down"
    return "stable"


def _belief(raw: Any) -> Beta | None:
    """A stored ``{"alpha", "beta"}`` as a ``Beta``, or ``None`` if it is not a valid one."""
    if not isinstance(raw, dict):
        return None
    alpha, beta = raw.get("alpha"), raw.get("beta")
    if not (isinstance(alpha, int | float) and isinstance(beta, int | float)):
        return None
    try:
        return Beta(float(alpha), float(beta))
    except ValueError:
        return None


def _sampled_item_type(format_beliefs: Any, rng: random.Random) -> str | None:
    """A format drawn from the learner's format beliefs (W1), or ``None`` with fewer than two.

    Each format's ``retained`` belief (from delayed, unaided outcomes) is drawn from where it
    exists, its immediate belief otherwise. A Thompson draw keeps trying formats with thin
    evidence and settles on one the evidence favours, so no separate exploration rule is needed.
    """
    if not isinstance(format_beliefs, dict):
        return None
    beliefs: dict[str, Beta] = {}
    for item_type in format_beliefs:
        belief = _format_belief(format_beliefs, item_type)
        if belief is not None:
            beliefs[str(item_type)] = belief
    if len(beliefs) < 2:
        return None
    return thompson_choice(beliefs, rng)


def _hint_density(help_seeking: Any, persistence: Any) -> str | None:
    if not isinstance(help_seeking, int | float):
        return None
    persistent = isinstance(persistence, int | float) and persistence >= PERSISTENCE_HIGH
    if help_seeking <= HELP_SEEKING_LOW and persistent:
        return "low"
    if help_seeking >= HELP_SEEKING_HIGH and not persistent:
        return "high"
    return "medium"


_PACING = {"speeding_up": "brisk", "slowing_down": "unhurried"}


class _Draws:
    """What the planner acts on per dimension (W4): a draw from a settled belief, or ``None``
    — the plain default — while a belief is still being worked out, so a thin belief never
    steers. Without an ``rng``, or for a dimension stored before beliefs were (no belief yet,
    until its next refresh), it reads the point value as before."""

    def __init__(
        self,
        values: Mapping[str, Any],
        beliefs: Mapping[str, Any] | None,
        rng: random.Random | None,
    ) -> None:
        self.values, self.beliefs, self.rng = values, beliefs, rng

    def settled(self, key: str) -> dict[str, Belief] | None:
        """The dimension's beliefs if they are fairly sure, else ``None``."""
        raw = self.beliefs.get(key) if self.beliefs is not None else None
        if not isinstance(raw, Mapping):
            return None
        parsed = {str(name): from_json(b) for name, b in raw.items()}
        beliefs = {name: b for name, b in parsed.items() if b is not None}
        if not beliefs or len(beliefs) != len(parsed):
            return None
        mean = sum(b.uncertainty for b in beliefs.values()) / len(beliefs)
        return beliefs if band(mean) == "fairly sure" else None

    def drawing(self, key: str) -> bool:
        return self.rng is not None and self.beliefs is not None and key in self.beliefs

    def number(self, key: str, name: str) -> float | None:
        if not self.drawing(key):
            raw = self.values.get(key)
            return float(raw) if isinstance(raw, int | float) else None
        belief = (self.settled(key) or {}).get(name)
        if isinstance(belief, NormalGamma | Beta):
            assert self.rng is not None
            return belief.draw(self.rng)
        return None

    def pacing(self) -> str:
        if not self.drawing("pace"):
            pace = self.values.get("pace")
            trend = pace.get("trend") if isinstance(pace, dict) else None
            return _PACING.get(str(trend), "standard")
        beliefs = self.settled("pace") or {}
        early, late = beliefs.get("early"), beliefs.get("late")
        if not (isinstance(early, NormalGamma) and isinstance(late, NormalGamma)):
            return "standard"
        assert self.rng is not None
        return _PACING.get(pace_trend(early.draw(self.rng), late.draw(self.rng)), "standard")

    def tags(self) -> list[str]:
        interests = self.values.get("interests")
        listed = [str(t) for t in interests] if isinstance(interests, list) else []
        if not self.drawing("interests"):
            return listed
        beliefs = self.settled("interests")
        if beliefs is None:
            return []
        assert self.rng is not None
        rng = self.rng
        draws = {t: b.draw(rng) for t, b in sorted(beliefs.items()) if isinstance(b, Beta)}
        return sorted(draws, key=lambda t: -draws[t])


def _approach_note(format_beliefs: Any, chosen: str | None) -> str | None:
    """The override line, when the format chosen is not the one the learner said helps most
    and their own evidence favours the one chosen."""
    if chosen is None or not isinstance(format_beliefs, dict):
        return None
    said = {
        str(t): float(e["stated"])
        for t, e in format_beliefs.items()
        if isinstance(e, dict) and isinstance(e.get("stated"), int | float)
    }
    favourite = max(sorted(said), key=lambda t: said[t], default=None)
    if favourite is None or favourite == chosen or said[favourite] < 0.5:
        return None
    theirs, ours = _format_belief(format_beliefs, favourite), _format_belief(format_beliefs, chosen)
    if theirs is None or ours is None or ours.mean <= theirs.mean:
        return None
    return APPROACH_NOTE


def _format_belief(format_beliefs: Mapping[str, Any], item_type: str) -> Beta | None:
    """A format's retained belief where it has one, its immediate belief otherwise."""
    entry = format_beliefs.get(item_type)
    if not isinstance(entry, dict):
        return None
    return _belief(entry.get("retained")) or _belief(entry)


def scaffolding_from_profile(
    values: Mapping[str, Any],
    *,
    beliefs: Mapping[str, Any] | None = None,
    rng: random.Random | None = None,
) -> ScaffoldingHints:
    """Map a learner's profile to teaching parameters.

    ``values`` is ``{dimension_key: value}`` and ``beliefs`` ``{dimension_key: belief}``, both
    from ``profile.get_snapshot``. With both ``beliefs`` and an ``rng`` (W4), each parameter is
    drawn from its dimension's belief once that belief is fairly sure, so exploration fades as
    confidence rises, and stays at its plain default while the belief is still being worked
    out. Without them the point values decide, as before. A dimension not present, or shaped
    unexpectedly, leaves its parameter at the default.

    The format is a Thompson draw over ``format_beliefs`` (W1) whenever there is an ``rng``:
    a format with thin evidence is exactly the one worth trying.
    """
    draws = _Draws(values, beliefs, rng)
    target_difficulty = draws.number("optimal_challenge", "difficulty")
    help_seeking = draws.number("help_seeking", "hints")
    hint_density = _hint_density(
        None if help_seeking is None else max(0.0, help_seeking),
        draws.number("persistence", "persistence"),
    )
    preferred_item_type = (
        _sampled_item_type(values.get("format_beliefs"), rng) if rng is not None else None
    )
    pacing = draws.pacing()
    example_tags = draws.tags()

    # No reading-level hint. It was a readability score of the learner's own chat messages,
    # used to instruct generation to write at that level — so short, casual questions asked a
    # tutor to simplify its explanations (S44). Presentation level is the learner's explicit
    # ``explanation_level`` setting instead (S02); an unjustified inference is worse than none.
    return ScaffoldingHints(
        target_difficulty=None if target_difficulty is None else round(target_difficulty, 2),
        hint_density=hint_density,
        preferred_item_type=preferred_item_type,
        pacing=pacing,
        example_tags=example_tags,
        approach_note=_approach_note(values.get("format_beliefs"), preferred_item_type),
    )


# --- Step revision -------------------------------------------------------------


def horizon_extension(
    objective_kc_ids: Sequence[str],
    steps: Sequence[StepDict],
    *,
    max_open_steps: int,
) -> list[str]:
    """The next objective KCs to pull into the plan, in objective order.

    The step cap bounds how much work is *in front of* the learner at once, not how much of
    their goal they are allowed to reach. As steps finish, room opens and the next components
    of the objective move in — so a goal larger than the cap continues through to its actual
    target instead of ending at the twentieth prerequisite.

    Returns ``[]`` for a plan with no recorded objective (generated before objectives were
    stored), which leaves its behaviour exactly as it was.
    """
    planned = {step["kc_id"] for step in steps if step["step_type"] == "new"}
    open_steps = sum(
        1 for step in steps if step["step_type"] == "new" and step["status"] not in _CLOSED
    )
    room = max_open_steps - open_steps
    if room <= 0:
        return []
    return [kc_id for kc_id in objective_kc_ids if kc_id not in planned][:room]


def _is_external(step: StepDict) -> bool:
    return step["step_type"] == "detour" and step.get("detour_reason") == DETOUR_EXTERNAL


def _close_finished(result: list[StepDict], mastered: set[str], disproved: set[str]) -> None:
    """Steps 1 and 2. A ``"new"`` step whose KC is now mastered flips to ``"done"``. A
    ``"detour"`` step whose KC is now mastered flips to ``"done"`` with
    ``detour_outcome="mastered"`` — a proposal included, since a proposal is dropped once there is
    nothing left for it to test, and a proposal is never activated by mastery either (one-way
    ratchet — a KC that later needs review again gets a fresh review step, not an un-done "new"
    step).

    A taken (non-proposed) detour whose KC is in ``disproved`` *and* has a truthy ``opened_at``
    flips to ``"done"`` with ``detour_outcome="disproved"`` — the grader's hypothesis looks wrong,
    and the learner goes back to the step it was blocking. A detour with no ``opened_at`` (written
    before this existed) is never disproved, since there is no trustworthy start for "after" to
    mean anything, and a proposal is never disproved at all — it was never acted on, so there is
    nothing to disprove. An external detour (S24) is never disproved either, whatever
    ``opened_at`` says: it is not a hypothesis about a struggle, so there is nothing for a passing
    answer to disprove.
    """
    for step in result:
        if step["status"] in _CLOSED:
            continue
        if step["step_type"] == "new":
            if step["kc_id"] in mastered:
                step["status"] = "done"
        elif step["step_type"] == "detour":
            if step["kc_id"] in mastered:
                step["status"], step["detour_outcome"] = "done", "mastered"
            elif (
                step["status"] != "proposed"
                and step["kc_id"] in disproved
                and step.get("opened_at")
                and not _is_external(step)
            ):
                step["status"], step["detour_outcome"] = "done", "disproved"


def _open_new(steps: Sequence[StepDict]) -> list[StepDict]:
    return [s for s in steps if s["step_type"] == "new" and s["status"] not in _CLOSED]


def _pass_over(
    result: list[StepDict], mastered: set[str], passed_over: Mapping[str, PassedOver]
) -> None:
    """Step 2b (W7). A new step whose component is probably known is skipped, and says why. One
    that is mastered since is done; one no longer passed over (the learner chose to start from
    the beginning, or a later miss broke the run) reopens. The last open step is never skipped
    for being easy: there is nowhere to jump to, so it stays, with its test-out offer. A skill
    Guru cannot check has no test-out, so it is skipped even then (W8)."""
    for step in result:
        if step["step_type"] != "new" or step["status"] == "done":
            continue
        why = passed_over.get(step["kc_id"])
        if step["kc_id"] in mastered:
            step["status"], step["passed_over"] = "done", None
        elif why is None:
            if step.get("passed_over"):
                step["status"], step["passed_over"] = "pending", None
        elif step["status"] == "skipped" or why != "easy" or len(_open_new(result)) > 1:
            step["status"], step["passed_over"] = "skipped", why


def _put_next(result: list[StepDict], edges: Sequence[Edge], likely: set[str]) -> None:
    """Step 4b (W7). The component :func:`next_component` picks goes to the front of the new
    steps; the rest keep their order."""
    new = sorted((s for s in result if s["step_type"] == "new"), key=lambda s: s["order"])
    chosen = next_component(
        [uuid.UUID(s["kc_id"]) for s in new],
        edges,
        known=[uuid.UUID(s["kc_id"]) for s in new if s["status"] in _CLOSED],
        likely=[uuid.UUID(k) for k in likely],
    )
    for step in new:
        if step["kc_id"] == str(chosen):
            step["order"] = min(s["order"] for s in result) - 1


def _drop_orphaned_offers(
    result: list[StepDict], blocked_status: Mapping[str, str]
) -> list[StepDict]:
    """Step 3. A ``"proposed"`` detour whose blocked step (``detour_for``) is now ``"done"``, or
    is no longer in the plan at all, is dropped outright — no ``detour_outcome``, since an offer
    nobody answered is not a decision. A ``pending``/``active`` (guided) detour is untouched by
    this: it was already taken, not merely offered, so it runs its own course. An external detour
    (S24) of *any* open status (``pending``/``active``/``proposed``) is dropped the same way once
    its blocked step is done or gone — unlike an ordinary detour, accepting an external one is not
    itself evidence the prerequisite was needed, so there is no course of its own for it to run
    once the step it was for no longer needs it.
    """
    return [
        step
        for step in result
        if not (
            step["step_type"] == "detour"
            and (
                step["status"] == "proposed"
                or (_is_external(step) and step["status"] not in _CLOSED)
            )
            and blocked_status.get(step.get("detour_for") or "", "done") in _CLOSED
        )
    ]


def _insert_detour(
    result: list[StepDict],
    trigger: Detour,
    *,
    blocked_status: Mapping[str, str],
    mastered: set[str],
    guidance: Guidance,
    now: datetime | None,
) -> None:
    """Step 0. A detour (S11) is inserted as its own step, unless one for that prerequisite is
    already open (``OPEN_DETOUR_STATUSES``). Every insertion stamps ``offered_at`` now, in
    *either* mode — the moment this step, as opposed to some earlier one on the same route,
    entered the plan (S11 fix round 2: a route can legitimately reopen after closing
    ``"mastered"``, and ``offered_at`` is what a caller keys a per-step outcome record on instead
    of the route alone). Under guided guidance it is also inserted taken — ``status="pending"``,
    ``opened_at`` stamped the same moment. Under exploration guidance it is only *proposed* (V07):
    ``status="proposed"``, no ``opened_at`` yet — the learner has not agreed to go yet. Where each
    sorts is ``_reorder``'s business.

    An external detour (S24) goes through the same guidance/already-open/already-mastered rules —
    a cross-subject prerequisite has no other lifecycle to reuse — plus one rule of its own
    (review fix round 1): it is refused outright if its blocked step is already ``"done"`` or
    ``"skipped"`` *in this revision*. The caller computes its candidates from the plan as it
    stood *before* this revision, which cannot see a blocked step this revision's own mastery
    flip just finished; refusing it here, against ``blocked_status`` as revised, stops a step
    already done from getting a needless external step inserted ahead of it — and, worse, that
    step becoming active instead of the one actually next. An ordinary detour never needs this:
    its blocked step is the caller's own active step, which mastery flipping it to done would
    make ineligible to be a *trigger* in the first place.
    """
    prereq_id = str(trigger.prereq_kc_id)
    if (
        trigger.reason == DETOUR_EXTERNAL
        and blocked_status.get(str(trigger.blocked_kc_id), "done") in _CLOSED
    ):
        return
    already_open = any(
        step["step_type"] == "detour"
        and step["status"] in OPEN_DETOUR_STATUSES
        and step["kc_id"] == prereq_id
        for step in result
    )
    # A detour to a component the learner has already mastered would send them to work they
    # have demonstrated; the decision is made against mastery, but the plan may have moved on
    # since.
    if already_open or prereq_id in mastered:
        return
    offered_at = (now or datetime.now(UTC)).isoformat()
    step = StepDict(
        kc_id=prereq_id,
        order=0,
        step_type="detour",
        status="proposed" if guidance == "exploration" else "pending",
        target_difficulty=None,
        hint_density=None,
        preferred_item_type=None,
        detour_for=str(trigger.blocked_kc_id),
        detour_reason=trigger.reason,
        offered_at=offered_at,
        opened_at=None if guidance == "exploration" else offered_at,
    )
    if trigger.source_subject_id is not None:
        step["source_subject_id"] = str(trigger.source_subject_id)
        step["source_subject_name"] = trigger.source_subject_name
    result.append(step)


def _sync_reviews(result: list[StepDict], due_order: list[str]) -> None:
    """Step 4. An existing non-closed ``"review"`` step whose KC is no longer due flips to
    ``"done"`` (it was reviewed, or the retention window passed). A due KC with no existing
    non-closed review step gets a new ``"pending"`` one."""
    due_set = set(due_order)
    covered: set[str] = set()
    for step in result:
        if step["step_type"] != "review" or step["status"] in _CLOSED:
            continue
        if step["kc_id"] not in due_set:
            step["status"] = "done"
        else:
            covered.add(step["kc_id"])
    for kc_id in due_order:
        if kc_id in covered:
            continue
        result.append(
            StepDict(
                kc_id=kc_id,
                order=0,
                step_type="review",
                status="pending",
                target_difficulty=None,
                hint_density=None,
                preferred_item_type=None,
            )
        )
        covered.add(kc_id)


def _reorder(result: list[StepDict], due_order: list[str]) -> None:
    """Step 5. ``order`` is recomputed in four buckets: an accepted (non-proposed, non-external)
    open detour first — it is the direct response to the failure that just happened, and
    putting a queue of flashcards between the two breaks that connection, while FSRS intervals
    are measured in days and tolerate a few minutes — then reviews (soonest-due first), then new
    steps, proposals and external detours (a proposal or an external immediately before the step
    it targets, since nothing else in the plan moves for an offer not yet accepted), then closed
    steps last."""
    review_rank = {kc_id: i for i, kc_id in enumerate(due_order)}
    blocked_order = {step["kc_id"]: step["order"] for step in result if step["step_type"] == "new"}

    def bucket(step: StepDict) -> int:
        if step["status"] in _CLOSED:
            return 3
        if (
            step["step_type"] == "detour"
            and step["status"] != "proposed"
            and not _is_external(step)
        ):
            return 0
        return 1 if step["step_type"] == "review" else 2

    def within_bucket(step: StepDict) -> Any:
        if step["status"] not in _CLOSED and step["step_type"] == "review":
            return review_rank.get(step["kc_id"], len(due_order))
        if step["status"] == "proposed" or (_is_external(step) and step["status"] not in _CLOSED):
            return (blocked_order.get(step.get("detour_for") or "", step["order"]), 0)
        if bucket(step) == 2:
            return (step["order"], 1)
        return step["order"]

    result.sort(key=lambda s: (bucket(s), within_bucket(s)))
    for i, step in enumerate(result):
        step["order"] = i


def _activate_first(result: list[StepDict]) -> None:
    """Step 6. ``active`` is the first step whose status is not ``"done"``, ``"skipped"`` or
    ``"proposed"`` — a proposal is never made active by revision; it only becomes active once
    the learner accepts it via ``decide_detour``."""
    for step in result:
        if step["status"] == "active":
            step["status"] = "pending"
    for step in result:
        if step["status"] not in ("done", "skipped", "proposed"):
            step["status"] = "active"
            break


def _refresh_hints(
    result: list[StepDict],
    scaffolding: ScaffoldingHints,
    *,
    provisional: set[str],
    retention_checks: set[str],
    transfer_checks: set[str],
) -> None:
    """Step 7. Scaffolding hints refresh on every open step, and so does ``check_first`` —
    whether the step's KC is provisional, a head start carried over a concept link that practice
    has not yet confirmed (S24) — and ``retention_check``, whether a review step's KC is due a
    retention check, and ``transfer_check`` likewise (S14; a retention check wins). Closed steps
    keep the hints they were actually taught under. An external detour (S24) is practised in the
    learner's preferred format rather than ``DETOUR_ITEM_TYPE``: it is not a diagnostic question
    about a hypothesis, it is the prerequisite itself."""
    for step in result:
        if step["status"] in _CLOSED:
            continue
        step["target_difficulty"] = scaffolding.target_difficulty
        step["hint_density"] = scaffolding.hint_density
        diagnostic = step["step_type"] == "detour" and not _is_external(step)
        step["preferred_item_type"] = (
            DETOUR_ITEM_TYPE if diagnostic else scaffolding.preferred_item_type
        )
        step["approach_note"] = None if diagnostic else scaffolding.approach_note
        step["check_first"] = step["kc_id"] in provisional
        step["retention_check"] = (
            step["step_type"] == "review" and step["kc_id"] in retention_checks
        )
        step["transfer_check"] = (
            step["step_type"] == "review"
            and step["kc_id"] in transfer_checks
            and not step["retention_check"]
        )


def revise_steps(
    steps: Sequence[StepDict],
    *,
    mastered_kc_ids: Iterable[uuid.UUID],
    due_review_kc_ids: Sequence[uuid.UUID],
    scaffolding: ScaffoldingHints,
    detour: Detour | None = None,
    external_detours: Sequence[Detour] = (),
    guidance: Guidance = "guided",
    disproved_kc_ids: Iterable[uuid.UUID] = (),
    provisional_kc_ids: Iterable[uuid.UUID] = (),
    retention_check_kc_ids: Iterable[uuid.UUID] = (),
    transfer_check_kc_ids: Iterable[uuid.UUID] = (),
    now: datetime | None = None,
    passed_over: Mapping[uuid.UUID, PassedOver] | None = None,
    test_out_kc_ids: Iterable[uuid.UUID] = (),
    edges: Sequence[Edge] | None = None,
    likely_kc_ids: Iterable[uuid.UUID] = (),
    choose_next: bool = False,
) -> list[StepDict]:
    """Re-derive status/order/hints over an existing step list. Pure, no DB, no LLM — this is
    what makes revision cheap enough to run on every graded answer and profile refresh.

    ``due_review_kc_ids`` must already be ordered soonest-due first (as
    ``mastery.due_reviews`` returns them) — that order becomes the review-step ordering.

    The steps, in the order they run (each helper documents its own rules):

    1-2. ``_close_finished``: mastered steps close; a disproved detour closes.
    2b. ``_pass_over``: probably-known steps are skipped, or reopened (W7).
    3. ``_drop_orphaned_offers``: an offer whose blocked step is done or gone is dropped.
    0. ``_insert_detour``: ``detour``, then each of ``external_detours``, enters the plan.
    4. ``_sync_reviews``: reviews no longer due close; newly due ones are added.
    4b. ``_put_next``: when the step being worked on has closed (or ``choose_next``), the
        next component goes first. Otherwise it is left alone, so the plan does not switch
        components midway. Needs ``edges``.
    5. ``_reorder``: detour, reviews, new steps, closed steps.
    6. ``_activate_first``: the first open, accepted step becomes active.
    7. ``_refresh_hints``: open steps take the current scaffolding and check flags.
    """
    result: list[StepDict] = [StepDict(**step) for step in steps]  # shallow per-step copy
    mastered = {str(kc_id) for kc_id in mastered_kc_ids}
    due_order = [str(kc_id) for kc_id in due_review_kc_ids]

    working_on = min(_open_new(result), key=lambda s: s["order"], default=None)
    _close_finished(result, mastered, {str(kc_id) for kc_id in disproved_kc_ids})
    skipping = {str(kc_id): why for kc_id, why in (passed_over or {}).items()}
    _pass_over(result, mastered, skipping)
    blocked_status = {
        step["kc_id"]: step["status"] for step in result if step["step_type"] == "new"
    }
    result = _drop_orphaned_offers(result, blocked_status)
    for trigger in (*([detour] if detour is not None else []), *external_detours):
        _insert_detour(
            result,
            trigger,
            blocked_status=blocked_status,
            mastered=mastered,
            guidance=guidance,
            now=now,
        )
    _sync_reviews(result, due_order)
    # `working_on` is the same dict the passes above changed, so its status is the current one.
    if edges is not None and (choose_next or working_on is None or working_on["status"] in _CLOSED):
        _put_next(result, edges, {str(kc_id) for kc_id in likely_kc_ids})
    _reorder(result, due_order)
    _activate_first(result)
    _refresh_hints(
        result,
        scaffolding,
        provisional={str(kc_id) for kc_id in provisional_kc_ids},
        retention_checks={str(kc_id) for kc_id in retention_check_kc_ids},
        transfer_checks={str(kc_id) for kc_id in transfer_check_kc_ids},
    )
    offered = {str(kc_id) for kc_id in test_out_kc_ids}
    for step in result:
        if step["step_type"] == "new":
            step["offer_test_out"] = step["status"] != "done" and step["kc_id"] in offered
    return result


def decide_detour(
    steps: Sequence[StepDict],
    *,
    prereq_kc_id: uuid.UUID,
    decision: Literal["accept", "skip"],
    now: datetime,
) -> list[StepDict]:
    """Apply the learner's answer to a detour (S11). Pure; the caller re-runs ``revise_steps``.

    Accept is only for an offer; skip works on an offer or on a detour already under way, in
    either guidance mode (V07: both allow skipping).
    """
    result: list[StepDict] = [StepDict(**step) for step in steps]
    target = next(
        (
            step
            for step in result
            if step["step_type"] == "detour"
            and step["status"] in OPEN_DETOUR_STATUSES
            and step["kc_id"] == str(prereq_kc_id)
        ),
        None,
    )
    if target is None or (decision == "accept" and target["status"] != "proposed"):
        raise DetourNotOpen(str(prereq_kc_id))
    if decision == "accept":
        target["status"], target["opened_at"] = "pending", now.isoformat()
    else:
        target["status"], target["detour_outcome"] = "skipped", "skipped"
    return result
