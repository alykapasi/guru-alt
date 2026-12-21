"""DB-backed knowledge tracer: persist per-KC mastery and roll it up the graph.

This wraps the pure ``GlickoEstimator`` (see :mod:`app.learning.tracer`) with the I/O the
estimator deliberately avoids: loading/saving ``LearnerKCState``, applying time-decay
against a real clock, apportioning a multi-KC item's credit across its KCs, appending the
KC-tagged ``learning_events`` log, and rolling estimates up KC → Topic → Subject
(TECHNICAL_DESIGN §7.2-7.5).

Mutators ``flush`` so assigned ids and updated state are visible within the transaction,
but leave ``commit`` to the caller — the answer-an-item endpoint (slice 3) commits grade +
tracer update + event together so an interaction is recorded atomically.
"""

import asyncio
import sys
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal, NamedTuple, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Float,
    Integer,
    String,
    and_,
    case,
    cast,
    distinct,
    func,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.learning import evidence, propagation, scheduler, transfer, understanding
from app.learning import prerequisites as prereq_index
from app.learning import rollup as rollups
from app.learning.diagnosis import ACTIONABLE, FailureKind
from app.learning.mastery_policy import (
    DEFAULT_STAKES,
    UNSOURCED_REASON,
    MasteryPolicy,
    Stakes,
    certifiable,
    effective_stakes,
    mastery_policy,
    parse_stakes,
    status_reason,
    uncertifiable_reason,
)
from app.learning.modality import Modality, parse_modality
from app.learning.rubric_grading import PASS_THRESHOLD
from app.learning.tracer import (
    Estimate,
    GlickoEstimator,
    MasteryEstimator,
    aggregate,
)
from app.models.assessment import EvidenceKind, Item
from app.models.knowledge import KC, KCEdge, KCSource, Subject, Topic
from app.models.learning import LearnerKCState, LearningEvent
from app.models.preference import LearnerPreference
from app.models.source import Chunk, ChunkKC, Source

_SECONDS_PER_DAY = 86_400.0

EVENT_SCHEMA_VERSION = 8
"""Payload shape of an ``observation`` or ``self_report`` event.

1 — score/difficulty/weight/credit and the grader's verdict.
2 — adds what an exact replay needs: the estimator's configuration, the timestamp the update
    actually used, the decay gap applied, the prediction made before the answer was seen, and
    the prior and posterior either side of the update. A version-1 row can still be scored, but
    it cannot be replayed exactly — it does not say what it was computed from.
3 — adds the per-component score and the ``component_scored`` flag that says whether the
    grader distinguished the components or the item's aggregate simply landed on each (S10).
4 — splits self-rated evidence out under its own ``event_type`` (S56). A ``self_report`` row
    carries the rating and its FSRS outcome but no prior/posterior pair, because nothing about
    the ability estimate moved. Rows at versions 1-3 are all ``observation`` and are read as
    demonstrated, which is what they were recorded as.
5 — adds ``grading``: which grader, and hashes of the item, rubric and prompt snapshots it used
    (S56, ``grading_snapshots``). Absent on earlier rows, which cannot be re-graded.
6 — adds ``evidence`` (W2): the evidence tier on every evidence event, and on an observation
    the factors its ``credit`` is the product of and the ``outcome`` the update used. Earlier
    rows have no tier of their own; ``evidence.tier_of`` reads one from the event type.
7 — a ``placement_seed`` or ``transfer_seed`` moves the combined estimate only (W5). Before, it
    was the measured estimate's starting point, so a replay starts an earlier sequence from its
    seed and a later one from the population prior.
8 — ``evidence`` says what the answer was judged from (``modality``, W8). Earlier rows were all
    written answers.
"""

SELF_REPORT_EVENT = "self_report"
"""``LearningEvent.event_type`` for a self-rated attempt (S56).

Its own type rather than a payload flag, because every reader of this log already filters
``event_type == "observation"`` by name. That makes exclusion what a site inherits when nobody
remembers to revisit it — so forgetting one under-counts activity instead of feeding
self-report into a measurement. The sites that should keep seeing these name this constant.
"""

ATTEMPT_EVENTS: tuple[str, str] = ("observation", SELF_REPORT_EVENT)
"""Both kinds of learner attempt, for the sites that ask a question both answer.

Used where the question is about the learner's *action* — did they just see this item, are
they stuck, did they show up — rather than about what their ability estimate rests on. The
sites that do ask the latter filter on ``"observation"`` alone, deliberately.
"""

REPORTED_WELL = 0.75
"""The self-rating that means it went well: "Good" or better, as a flashcard counts it."""

TRANSFER_SEED_EVENT = "transfer_seed"
"""A head start carried over an accepted concept link (S24). A seed, like ``placement_seed``:
outside ``ATTEMPT_EVENTS`` and never ``"observation"``, so no evidence reader counts it."""

TRANSFER_REVOKED_EVENT = "transfer_revoked"
"""A head start withdrawn because its link was revoked before any answer here (S24)."""

INFERENCE_EVENT = "prerequisite_inference"
"""Evidence one answer passed to a prerequisite of the component it measured (W3). Tier
``inferred``: it moves the prerequisite's combined estimate only, and carries the share, the
weight before and after the cap, and the prior and posterior, so the interface can say why.
Outside ``ATTEMPT_EVENTS`` and never ``"observation"``, so no evidence reader counts it."""

DEFAULT_ESTIMATOR: MasteryEstimator = GlickoEstimator()
"""The estimator the engine runs today. Swapping it (→ DKT) touches only this binding."""


class Observation(BaseModel):
    """One graded interaction, ready to fold into the tracer (§7.2).

    ``kc_weights`` maps each tagged KC to its relative credit; a single-KC item is just one
    entry. The item is treated as one unit of evidence split across the KCs by weight.

    ``attempt_id``, when the caller supplies one, is an idempotency key: the same id
    submitted twice records the interaction once (see ``services.assessment.answer_item``).
    Left unset, one is generated per observation. ``correct``/``detail`` carry the grader's
    verdict into the log so a recorded attempt can be replayed without re-grading it.

    ``hints_used`` and ``prior_attempts`` say how *assisted* the attempt was; together they
    scale the evidence down (see :mod:`app.learning.evidence`). ``prior_attempts`` counts
    earlier looks at this same question in this sitting, not lifetime practice — a review
    weeks later is an independent demonstration and counts fully.

    ``kc_scores`` is how a grader says the components did *differently* (S10). Without it the
    one ``score`` lands on every tagged KC, so a learner who set a least-squares problem up
    correctly and then botched the projection has the projection failure counted as evidence
    against every skill the question touched — including the ones they demonstrated. Only
    graders that can actually tell the components apart supply it; an MCQ has one outcome and
    cannot, so it stays ``None`` there and the aggregate applies, exactly as before.
    """

    learner_id: uuid.UUID
    kc_weights: dict[uuid.UUID, float]
    score: float = Field(ge=0.0, le=1.0)
    kc_scores: dict[uuid.UUID, float] | None = None
    difficulty: float = 0.0
    item_id: uuid.UUID | None = None
    response: dict | None = None
    latency_ms: int | None = None
    hints_used: int | None = None
    prior_attempts: int = Field(default=0, ge=0)
    attempt_id: uuid.UUID | None = None
    correct: bool | None = None
    detail: dict | None = None
    kc_diagnoses: dict[uuid.UUID, dict] | None = None
    """Per-KC structured diagnosis, already serialised (S09). Stored on the event so the
    reason an answer failed survives alongside the number, where the planner and any later
    analysis can reach it — a rationale that only ever reached the response body is a
    sentence nobody can query."""

    evidence_kind: EvidenceKind = EvidenceKind.DEMONSTRATED
    """Whether this attempt was judged or self-reported (S56). Set from the grader's own
    ``GradeResult``, which is the only thing that knows. Self-reported evidence advances the
    review schedule and nothing else — see ``record_observation``."""

    taught_first: bool = False
    """Whether the learner was walked through a worked example of this problem just before
    answering it (S11). Guided practice always teaches before it asks, so its answers still
    count as evidence exactly as before — but an answer given straight after being shown how
    is not the unaided demonstration that proves a prerequisite was never the gap. Only
    ``passed_since`` reads it; it is recorded in the payload only when true."""

    modality: Modality = Modality.WRITTEN
    """What the answer was judged from (W8). For a component shown some other way it is the
    learner's own account, whatever graded it — see ``record_observation``."""

    test_out: bool = False
    """Whether the question was part of a test-out (W5) or the starting probe (W7). Measured evidence like any other; the
    flag only keeps a miss from counting toward a detour (``recent_struggle``)."""

    item_type: str | None = None
    """The item's ``item_type``, for the factors that depend on the format (W2)."""

    setting: str | None = None
    """The item's named setting (S14), for the transfer factor. None is abstract."""

    grading: dict | None = None
    """What graded this attempt (S56): grader, model, and hashes of the frozen item, rubric and
    prompt in ``grading_snapshots``. Set by ``answer_item``; None for evidence it did not grade."""

    @field_validator("kc_weights")
    @classmethod
    def _weights_positive(cls, v: dict[uuid.UUID, float]) -> dict[uuid.UUID, float]:
        if not v:
            raise ValueError("an observation must tag at least one KC")
        if any(w <= 0.0 for w in v.values()):
            raise ValueError("KC weights must be positive")
        return v

    @model_validator(mode="after")
    def _component_scores_belong_to_this_item(self) -> "Observation":
        """A per-KC score for a KC the item is not tagged to is silently ignored downstream,
        which is the quiet kind of wrong — the grader believed it was marking something this
        answer covered. Rejected here instead."""
        if self.kc_scores is None:
            return self
        stray = set(self.kc_scores) - set(self.kc_weights)
        if stray:
            raise ValueError(
                f"kc_scores names KCs the item does not assess: {sorted(map(str, stray))}"
            )
        if any(not 0.0 <= v <= 1.0 for v in self.kc_scores.values()):
            raise ValueError("component scores must be within [0, 1]")
        return self


class ReviewItem(BaseModel):
    """A KC whose FSRS-scheduled review has come due (the tracer's ``due_reviews`` output)."""

    model_config = ConfigDict(from_attributes=True)

    kc_id: uuid.UUID
    due_at: datetime
    ability: float
    uncertainty: float
    kind: Literal["review", "retention_check", "transfer_check"] = "review"
    """``retention_check`` — a delayed independent check of retention (S14), merged into the
    queue by ``session_runner.due_review_items``; the tracer itself only reports FSRS reviews."""


def _estimate_of(state: LearnerKCState) -> Estimate:
    return Estimate(ability=state.ability, uncertainty=state.uncertainty)


def _elapsed_days(last_seen: datetime | None, now: datetime) -> float:
    if last_seen is None:
        return 0.0
    return max((now - last_seen).total_seconds() / _SECONDS_PER_DAY, 0.0)


def _combined_of(state: LearnerKCState, now: datetime, estimator: MasteryEstimator) -> Estimate:
    """The component's combined estimate (W3), measured and inferred evidence together,
    decayed from whichever came last. The measured estimate while nothing has been inferred."""
    if state.combined_ability is None or state.combined_uncertainty is None:
        return estimator.decay(
            _estimate_of(state), elapsed_days=_elapsed_days(state.last_seen_at, now)
        )
    seen = [at for at in (state.last_seen_at, state.inferred_at) if at is not None]
    return estimator.decay(
        Estimate(ability=state.combined_ability, uncertainty=state.combined_uncertainty),
        elapsed_days=_elapsed_days(max(seen) if seen else None, now),
    )


async def _get_or_create_state(
    session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID
) -> LearnerKCState:
    """The learner's state row for this KC, locked for this transaction, created on first
    sighting.

    Locked because every caller reads the row, updates it in Python and writes it back: two
    *different* answers on one component in flight together otherwise both read the same
    prior, and the second write erases the first (S34). ``FOR UPDATE`` makes the second wait
    for the first to commit. ``populate_existing`` makes it then see the committed values: a
    session that already loaded this row — the chat check reads the priors before grading —
    would otherwise be handed its stale identity-map object, lock or no lock.

    Creation goes through ``ON CONFLICT DO NOTHING`` against the (learner, KC) unique
    constraint: two answers arriving together on a KC the learner has never been assessed
    on would both read "no state" and both insert, and one would fail the whole
    transaction. Losing the race here is not an error — it just means someone else created
    the row, so re-read it (locked, like the first read).
    """
    locked = (
        select(LearnerKCState)
        .where(LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id == kc_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    state = await session.scalar(locked)
    if state is not None:
        return state
    await session.execute(
        pg_insert(LearnerKCState)
        .values(learner_id=learner_id, kc_id=kc_id)
        .on_conflict_do_nothing(index_elements=["learner_id", "kc_id"])
    )
    created = await session.scalar(locked)
    assert created is not None  # the row exists now: we inserted it, or the other writer did
    return created


async def estimate_kc(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_id: uuid.UUID,
    *,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
) -> Estimate:
    """Current mastery for one KC, with uncertainty decayed to ``now``. Read-only.

    An unseen KC returns the unknown prior (ability 0, wide uncertainty).
    """
    now = now or datetime.now(UTC)
    state = await session.scalar(
        select(LearnerKCState).where(
            LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id == kc_id
        )
    )
    if state is None:
        return Estimate()
    return estimator.decay(_estimate_of(state), elapsed_days=_elapsed_days(state.last_seen_at, now))


async def estimate_kcs(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_ids: Sequence[uuid.UUID],
    *,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
) -> dict[uuid.UUID, Estimate]:
    """Current mastery for many KCs at once — one query, whatever the graph's size (S62).

    Every caller that wanted more than one estimate was fetching them one row at a time, and
    the rollups then fetched the same rows again to aggregate them. A KC with no state row
    still appears here, at the unknown prior: absent from the table is a fact about the
    learner, not a reason to leave it out of the answer.
    """
    now = now or datetime.now(UTC)
    if not kc_ids:
        return {}
    states = (
        await session.scalars(
            select(LearnerKCState).where(
                LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id.in_(kc_ids)
            )
        )
    ).all()
    by_kc = {
        state.kc_id: estimator.decay(
            _estimate_of(state), elapsed_days=_elapsed_days(state.last_seen_at, now)
        )
        for state in states
    }
    return {kc_id: by_kc.get(kc_id, Estimate()) for kc_id in kc_ids}


def is_provisional(state: LearnerKCState) -> bool:
    """A head start not yet confirmed here (S24). Never mastered, whatever the estimate says."""
    return state.transferred_at is not None and state.transfer_confirmed_at is None


STAKES_KEY = "stakes"
"""The ``learner_preferences`` key a learner's own stakes level for a subject is stored under
(W5). Not in the settings catalog: it has a floor, and ``services.stakes`` is what sets it."""


def _unsourced_clause(learner_id: uuid.UUID) -> ColumnElement[bool]:
    """A component resting on the model's knowledge alone, for this learner (W6): no web source,
    and none of their own passages tagged to it. Only in subjects that track it."""
    has_source = select(KCSource.id).where(KCSource.kc_id == KC.id).exists()
    has_passage = (
        select(ChunkKC.chunk_id)
        .join(Chunk, Chunk.id == ChunkKC.chunk_id)
        .join(Source, Source.id == Chunk.source_id)
        .where(
            ChunkKC.kc_id == KC.id,
            Source.learner_id == learner_id,
            Source.archived_at.is_(None),
            Chunk.superseded_at.is_(None),
        )
        .exists()
    )
    return and_(Subject.grounding_tracked.is_(True), ~has_source, ~has_passage)


class JudgedAt(NamedTuple):
    """What a component is judged by for one learner, besides their own answers."""

    stakes: Stakes = DEFAULT_STAKES
    unsourced: bool = False
    modality: Modality = Modality.WRITTEN

    @property
    def certifiable(self) -> bool:
        """Whether any amount of evidence may be called mastery here (W6, W8)."""
        return not self.unsourced and certifiable(self.modality, self.stakes)


async def judged_at(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, JudgedAt]:
    """The stakes level each component is judged at (W5): its subject's, or the learner's own
    choice for that subject; whether anything stands behind it (W6); and what can show it (W8).
    A component not found gets the defaults."""
    found = dict.fromkeys(kc_ids, JudgedAt())
    if not found:
        return found
    rows = await session.execute(
        select(
            KC.id,
            Subject.stakes,
            LearnerPreference.value,
            _unsourced_clause(learner_id),
            KC.evidence,
        )
        .join(Topic, Topic.id == KC.topic_id)
        .join(Subject, Subject.id == Topic.subject_id)
        .outerjoin(
            LearnerPreference,
            and_(
                LearnerPreference.learner_id == learner_id,
                LearnerPreference.subject_id == Subject.id,
                LearnerPreference.key == STAKES_KEY,
            ),
        )
        .where(KC.id.in_(list(found)))
    )
    for kc_id, subject, chosen, unsourced, shown_by in rows:
        found[kc_id] = JudgedAt(
            effective_stakes(parse_stakes(subject), parse_stakes(chosen)),
            bool(unsourced),
            parse_modality(shown_by),
        )
    return found


async def stakes_by_kc(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, Stakes]:
    """Just the stakes level of each component."""
    return {kc: at.stakes for kc, at in (await judged_at(session, learner_id, kc_ids)).items()}


class KCStanding(BaseModel):
    """Everything the mastery *state row* knows about one component.

    Both estimates are carried because they answer different questions, and the difference is
    load-bearing: ``current`` has uncertainty decayed to now and is what "can they do this
    today" means, while ``at_measurement`` is what we actually saw and is what "we measured
    them at the bar, and it was a long time ago" means. Deriving one from the other at each
    call site is how two callers come to disagree about staleness.
    """

    kc_id: uuid.UUID
    # None when the component has no *ability* evidence — the meaning S56 pinned. A placement
    # seed writes a state row and leaves this unset, which is what keeps a background claim
    # from reading as mastery.
    measured_at: datetime | None
    at_measurement: Estimate
    current: Estimate
    achieved_at: datetime | None
    # A head start not yet confirmed by a run of passes here (S24) — see ``is_provisional``.
    # Every caller of "mastered" must refuse this regardless of what the estimate says.
    provisional: bool = False
    # Measured and inferred evidence together (W3), decayed to now. What the learner's level
    # is best guessed at; never what mastery is decided on. Equal to ``current`` until
    # something has been inferred.
    combined: Estimate = Estimate()
    inferred_at: datetime | None = None
    measured_weight: float = 0.0
    inferred_weight: float = 0.0

    stakes: Stakes = DEFAULT_STAKES
    # Nothing but the model's own knowledge behind it (W6): it may be moved on from, and is
    # never called mastered until a source attaches.
    unsourced: bool = False
    # What can show it (W8). A form Guru cannot judge well enough is never called mastered.
    modality: Modality = Modality.WRITTEN

    @property
    def certifiable(self) -> bool:
        return not self.unsourced and certifiable(self.modality, self.stakes)

    @property
    def policy(self) -> MasteryPolicy:
        return mastery_policy(self.stakes)

    @property
    def ready(self) -> bool:
        """Measured here, not provisional, and the conservative *measured* estimate at the bar:
        what the planner moves on from. Not a claim of mastery — see ``status``."""
        return (
            self.measured_at is not None
            and not self.provisional
            and self.current.conservative >= self.policy.bar
        )

    def status(self, evidence: "KCEvidence | None") -> rollups.KCStatus:
        """Where this component stands. The one place ``mastered`` is decided (W5): achieved
        already, or ready with the unaided evidence its stakes level asks for. Inferred evidence
        lives in ``combined``, which this never reads."""
        if self.measured_at is None:
            if self.inferred_at is not None or self.provisional:
                return rollups.KCStatus.INFERRED
            return rollups.KCStatus.UNTESTED
        if self.achieved_at is not None:
            return rollups.KCStatus.MASTERED
        if self.ready and self.certifiable and evidence is not None and evidence.meets(self.policy):
            return rollups.KCStatus.MASTERED
        return rollups.KCStatus.IN_PROGRESS

    def reason(self, evidence: "KCEvidence | None", *, now: datetime) -> str | None:
        """Why this is not mastered yet, in one line (``mastery_policy.status_reason``)."""
        first = evidence.first_unassisted_at if evidence is not None else None
        if self.achieved_at is None and not certifiable(self.modality, self.stakes):
            return uncertifiable_reason(self.modality)
        if (
            self.unsourced
            and self.ready
            and self.achieved_at is None
            and evidence is not None
            and evidence.meets(self.policy)
        ):
            return UNSOURCED_REASON
        return status_reason(
            self.status(evidence),
            self.policy,
            ready=self.ready,
            provisional=self.provisional,
            checks=evidence.unassisted_attempts if evidence is not None else 0,
            items=evidence.unassisted_items if evidence is not None else 0,
            days_since_first=(
                (naive_utc(now) - first).total_seconds() / _SECONDS_PER_DAY if first else None
            ),
        )


async def kc_standings(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_ids: Sequence[uuid.UUID],
    *,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
) -> dict[uuid.UUID, KCStanding]:
    """State-row facts for many components, in two queries whatever their number.

    Like ``estimate_kcs``, a component with no row still appears, at the unknown prior with
    ``measured_at=None``: absent from the table is a fact about the learner, not a reason to
    leave it out of the answer.
    """
    now = now or datetime.now(UTC)
    if not kc_ids:
        return {}
    states = (
        await session.scalars(
            select(LearnerKCState).where(
                LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id.in_(kc_ids)
            )
        )
    ).all()
    judged = await judged_at(session, learner_id, kc_ids)
    by_kc = {
        state.kc_id: KCStanding(
            kc_id=state.kc_id,
            measured_at=state.last_seen_at,
            at_measurement=_estimate_of(state),
            current=estimator.decay(
                _estimate_of(state), elapsed_days=_elapsed_days(state.last_seen_at, now)
            ),
            achieved_at=state.achieved_at,
            provisional=is_provisional(state),
            combined=_combined_of(state, now, estimator),
            inferred_at=state.inferred_at,
            measured_weight=state.measured_weight,
            inferred_weight=state.inferred_weight,
            stakes=judged[state.kc_id].stakes,
            unsourced=judged[state.kc_id].unsourced,
            modality=judged[state.kc_id].modality,
        )
        for state in states
    }
    return {
        kc_id: by_kc.get(
            kc_id,
            KCStanding(
                kc_id=kc_id,
                measured_at=None,
                at_measurement=Estimate(),
                current=Estimate(),
                achieved_at=None,
                stakes=judged[kc_id].stakes,
                unsourced=judged[kc_id].unsourced,
                modality=judged[kc_id].modality,
            ),
        )
        for kc_id in kc_ids
    }


async def kc_statuses(
    session: AsyncSession, learner_id: uuid.UUID, standings: Mapping[uuid.UUID, KCStanding]
) -> dict[uuid.UUID, rollups.KCStatus]:
    """Each standing's status, reading evidence only where it could change the answer."""
    undecided = [kc for kc, s in standings.items() if s.ready and s.achieved_at is None]
    evidence = await kc_evidence(session, learner_id, undecided)
    return {kc: s.status(evidence.get(kc)) for kc, s in standings.items()}


class Stand(NamedTuple):
    """Where a component stands and why, as the learner is told it."""

    status: rollups.KCStatus
    reason: str | None
    measured: bool
    reading: understanding.Reading


def stand(
    standing: KCStanding, evidence: "KCEvidence | None", *, lapsed: bool, now: datetime
) -> Stand:
    """One component's stand, from facts already read."""
    status = standing.status(evidence)
    return Stand(
        status,
        understanding.LAPSED_REASON if lapsed else standing.reason(evidence, now=now),
        standing.measured_at is not None,
        understanding.read(
            status, measured=standing.current, combined=standing.combined, lapsed=lapsed
        ),
    )


async def lapsed(
    session: AsyncSession, learner_id: uuid.UUID, standings: Iterable[KCStanding]
) -> set[uuid.UUID]:
    """The achieved components a later answer went badly on, that have not been back at their
    bar since (W10). Time alone never puts one here: it widens the estimate, and a check being
    due says so. The achievement itself is kept either way."""
    bars = {
        s.kc_id: s.policy.bar
        for s in standings
        if s.achieved_at is not None and s.at_measurement.conservative < s.policy.bar
    }
    if not bars:
        return set()
    achieved = LearnerKCState.achieved_at
    rows = await session.execute(
        select(
            LearningEvent.kc_id,
            LearningEvent.payload["score"].astext.cast(Float),
            LearningEvent.payload["posterior_ability"].astext.cast(Float),
            LearningEvent.payload["posterior_uncertainty"].astext.cast(Float),
        )
        .join(
            LearnerKCState,
            and_(
                LearnerKCState.kc_id == LearningEvent.kc_id,
                LearnerKCState.learner_id == LearningEvent.learner_id,
            ),
        )
        .where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.kc_id.in_(bars),
            _demonstrated_clause(),
            observed_when() > func.timezone("UTC", achieved),
        )
        .order_by(observed_when(), LearningEvent.id)
    )
    found: set[uuid.UUID] = set()
    for kc_id, score, ability, uncertainty in rows:
        if ability is not None and uncertainty is not None:
            after = Estimate(ability=ability, uncertainty=uncertainty)
            if after.conservative >= bars[kc_id]:
                found.discard(kc_id)
                continue
        if score is not None and score < PASS_THRESHOLD:
            found.add(kc_id)
    return found


async def where_it_stands(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Stand]:
    """Each component's state with its one-line reason (W9). Read before and after an answer, it
    says what the answer changed; the same rule the progress map uses."""
    now = datetime.now(UTC)
    standings = await kc_standings(session, learner_id, kc_ids, now=now)
    evidence = await kc_evidence(session, learner_id, kc_ids)
    fallen = await lapsed(session, learner_id, standings.values())
    return {
        kc: stand(s, evidence.get(kc), lapsed=kc in fallen, now=now) for kc, s in standings.items()
    }


async def _record_achievements(
    session: AsyncSession,
    learner_id: uuid.UUID,
    states: Sequence[LearnerKCState],
    stakes: Mapping[uuid.UUID, Stakes],
    *,
    now: datetime,
    estimator: MasteryEstimator,
) -> None:
    """Stamp ``achieved_at`` on components that have just earned it, once and for good.

    Called after ``record_observation``'s flush rather than inside its loop: retention comes
    from ``kc_evidence``, which queries the event log, and the event that earns the
    achievement is still pending in the session until that flush. Placed here explicitly
    rather than left to the session's own ``autoflush`` to paper over the ordering —
    ``autoflush`` is on by default in both ``app.core.db`` and the test suite's sessions, so
    it would currently save a call made from inside the loop too, and quietly stop doing so
    the day someone disables it. The explicit flush is what makes the ordering true by
    construction instead of by whatever the session happens to be configured with.

    The bar is checked first because it is free — the state is already in memory — and most
    observations do not clear it, so the event-log query runs only for the components that
    could actually be achieved, and not at all when none can.
    """
    # Decay is the identity for a state written moments ago; it matters for ``rejudge``, which
    # comes back to older ones.
    candidates = [
        state
        for state in states
        if state.achieved_at is None
        and state.last_seen_at is not None
        and not is_provisional(state)
        and estimator.decay(
            _estimate_of(state), elapsed_days=_elapsed_days(state.last_seen_at, now)
        ).conservative
        >= mastery_policy(stakes[state.kc_id]).bar
    ]
    if not candidates:
        return
    judged = await judged_at(session, learner_id, [state.kc_id for state in candidates])
    candidates = [state for state in candidates if judged[state.kc_id].certifiable]
    evidence = await kc_evidence(session, learner_id, [state.kc_id for state in candidates])
    for state in candidates:
        found = evidence.get(state.kc_id)
        if found is not None and found.meets(mastery_policy(stakes[state.kc_id])):
            state.achieved_at = now


async def rejudge(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_ids: Collection[uuid.UUID],
    *,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
) -> None:
    """Re-read measured components under the rule now in force, after their stakes changed
    (W5). An achievement already recorded stays; a looser rule may record one."""
    now = now or datetime.now(UTC)
    states = (
        await session.scalars(
            select(LearnerKCState)
            .where(
                LearnerKCState.learner_id == learner_id,
                LearnerKCState.kc_id.in_(list(kc_ids)),
                LearnerKCState.last_seen_at.is_not(None),
            )
            .order_by(LearnerKCState.kc_id)
            .with_for_update()
        )
    ).all()
    stakes = await stakes_by_kc(session, learner_id, [s.kc_id for s in states])
    await _record_achievements(session, learner_id, states, stakes, now=now, estimator=estimator)
    await _mark_evidence(session, learner_id, states, stakes, now=now)
    await session.flush()


async def _mark_evidence(
    session: AsyncSession,
    learner_id: uuid.UUID,
    states: Sequence[LearnerKCState],
    stakes: Mapping[uuid.UUID, Stakes],
    *,
    now: datetime,
) -> None:
    """Record each component's evidence milestones from ``kc_evidence`` (S62).

    The one definition of retention and transfer stays ``kc_evidence``; this stores its answer
    to the three questions the due checks start from. Retention means the evidence this
    component's stakes level asks for (W5), so checks keep coming until it is there. Retention
    and transfer, once shown, stay shown (more evidence cannot undo them), so a stored "yes"
    holds until something changes the definition — and then clearing ``evidence_marked_at``
    makes the next read recompute it.
    """
    if not states:
        return
    evidence = await kc_evidence(session, learner_id, [s.kc_id for s in states])
    for state in states:
        found = evidence.get(state.kc_id)
        last = found.last_unassisted_at if found is not None else None
        state.unaided_last_at = last.replace(tzinfo=UTC) if last is not None else None
        shown = found is not None and found.meets(mastery_policy(stakes[state.kc_id]))
        if not shown:
            state.retention_shown_at = None
        elif state.retention_shown_at is None:
            state.retention_shown_at = now
        transferred = found is not None and found.transfer_shown
        if not transferred:
            state.setting_transfer_at = None
        elif state.setting_transfer_at is None:
            state.setting_transfer_at = now
        state.evidence_marked_at = now


async def record_observation(
    session: AsyncSession,
    obs: Observation,
    *,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
    rules: evidence.Rules = evidence.TRACER,
) -> list[LearnerKCState]:
    """Fold one graded interaction into every tagged KC and append per-KC events.

    Each KC's prior is first decayed to ``now`` (uncertainty grows with the gap since it
    was last seen), then updated with its apportioned share of the item's evidence — scaled
    by how much the attempt counts under ``rules`` (:mod:`app.learning.evidence`). One immutable
    ``learning_event`` is written per KC — the replayable, KC-tagged substrate the learner
    profile (§7.8) and DKT (§7.5) consume later.

    An answer that is not in the form a tagged component is shown by (W8) is recorded as
    self-reported, however it was graded: describing how to do something is the learner's
    account of it. Decided here because every answer is recorded here. One such component
    settles it for the whole answer, which can only lose evidence, never invent it.
    """
    if session.info.get("admin_actor_id"):
        states = []
        attempt_id = obs.attempt_id or uuid.uuid4()
        for kc_id in obs.kc_weights:
            state = await session.scalar(
                select(LearnerKCState).where(
                    LearnerKCState.learner_id == obs.learner_id, LearnerKCState.kc_id == kc_id
                )
            )
            # Return an unpersisted population default where no learner evidence exists.
            states.append(
                state
                if state is not None
                else LearnerKCState(
                    learner_id=obs.learner_id,
                    kc_id=kc_id,
                    ability=0.0,
                    uncertainty=1.0,
                    last_seen_at=None,
                    fsrs_card=None,
                    due_at=None,
                )
            )
            session.add(
                LearningEvent(
                    learner_id=obs.learner_id,
                    kc_id=kc_id,
                    event_type="admin_observation",
                    attempt_id=attempt_id,
                    payload={
                        "score": (obs.kc_scores or {}).get(kc_id, obs.score),
                        "item_score": obs.score,
                        "component_scored": obs.kc_scores is not None,
                        "correct": obs.correct,
                        "detail": obs.detail,
                        "diagnosis": (obs.kc_diagnoses or {}).get(kc_id),
                        "response": obs.response,
                        "hints_used": obs.hints_used,
                        "prior_attempts": obs.prior_attempts,
                        "item_id": str(obs.item_id) if obs.item_id else None,
                        "grading": obs.grading,
                        "admin_actor_id": session.info["admin_actor_id"],
                        "admin_action_id": session.info.get("admin_action_id"),
                    },
                )
            )
        await session.flush()
        return states
    now = now or datetime.now(UTC)
    total_w = sum(obs.kc_weights.values())
    # One id shared by this answer's whole per-KC fan-out, so consumers can tell "one learner
    # action tagged to three components" from "three separate attempts" (see LearningEvent).
    # A caller-supplied id doubles as an idempotency key, enforced by a unique index.
    attempt_id = obs.attempt_id or uuid.uuid4()
    updated: list[LearnerKCState] = []
    # Only the ability path appends here. The self-report branch appends to `updated` and
    # returns before the ability assignment, so a rating is structurally unable to reach the
    # achievement check — the same way it cannot reach `last_seen_at`.
    demonstrated_states: list[LearnerKCState] = []
    # What this answer passes to the prerequisites of what it measured (W3). Their rows are
    # locked here, with the tagged ones and in the same ascending order, before any is
    # written: taking them after the tagged rows would let two answers lock one pair of rows
    # in opposite orders.
    upstream: list[propagation.Edge] = []
    upstream_names: dict[uuid.UUID, str] = {}
    sources: list[_Source] = []
    judged: dict[uuid.UUID, JudgedAt] = {}
    if obs.evidence_kind is not EvidenceKind.SELF_REPORTED:
        judged = await judged_at(session, obs.learner_id, list(obs.kc_weights))
        if any(at.modality is not obs.modality for at in judged.values()):
            obs = obs.model_copy(update={"evidence_kind": EvidenceKind.SELF_REPORTED})
    if obs.evidence_kind is not EvidenceKind.SELF_REPORTED:
        upstream, upstream_names = await _upstream(session, list(obs.kc_weights))
        await _lock_states(
            session, obs.learner_id, set(obs.kc_weights) | {e.prereq for e in upstream}
        )
    # Ascending id, so two multi-component answers take their row locks in the same order and
    # neither can hold a row the other is waiting on (S34).
    for kc_id, raw_w in sorted(obs.kc_weights.items()):
        weight = raw_w / total_w
        # The score for *this* component where the grader could tell them apart, the item's
        # aggregate where it could not. Both are recorded below; this is the one the estimate
        # and the review schedule are built from, because both are per-KC facts.
        kc_score = obs.score if obs.kc_scores is None else obs.kc_scores.get(kc_id, obs.score)
        state = await _get_or_create_state(session, obs.learner_id, kc_id)
        if obs.evidence_kind is EvidenceKind.SELF_REPORTED:
            # Retention only (S56). The learner is reporting whether the memory came back,
            # which is precisely the signal FSRS was built on and precisely not a measurement
            # of what they can do unaided. `last_seen_at` is untouched on purpose: it is read
            # only by decay, so refreshing it here would let self-report suppress the
            # uncertainty growth that makes a stale estimate look stale.
            state.fsrs_card, state.due_at = scheduler.review(
                state.fsrs_card, score=kc_score, now=now
            )
            session.add(
                LearningEvent(
                    learner_id=obs.learner_id,
                    kc_id=kc_id,
                    event_type=SELF_REPORT_EVENT,
                    attempt_id=attempt_id,
                    payload={
                        "score": kc_score,
                        "item_score": obs.score,
                        "component_scored": obs.kc_scores is not None,
                        "difficulty": obs.difficulty,
                        "weight": weight,
                        "item_id": str(obs.item_id) if obs.item_id is not None else None,
                        "response": obs.response,
                        "latency_ms": obs.latency_ms,
                        "hints_used": obs.hints_used,
                        "prior_attempts": obs.prior_attempts,
                        "correct": obs.correct,
                        "detail": obs.detail,
                        "schema_version": EVENT_SCHEMA_VERSION,
                        "observed_at": now.isoformat(),
                        "due_at": state.due_at.isoformat() if state.due_at else None,
                        "grading": obs.grading,
                        "evidence": {
                            "tier": evidence.Tier.SELF_REPORTED,
                            "modality": obs.modality,
                        },
                        **_taught_first_payload(obs),
                    },
                )
            )
            updated.append(state)
            continue
        elapsed_days = _elapsed_days(state.last_seen_at, now)
        decayed = estimator.decay(_estimate_of(state), elapsed_days=elapsed_days)
        # The model's belief *before* seeing this answer. Recorded rather than recomputed
        # later, so calibration measures what the learner was actually predicted to do
        # instead of what today's estimator would have predicted (S56).
        predicted = estimator.expected(decayed, difficulty=obs.difficulty)
        # How much this answer counts. Hints and re-asks make it a weaker measurement of
        # unaided ability, so it moves the estimate less *and* shrinks its uncertainty less —
        # the estimator's `weight` does both. `credit` is everything but the KC's share.
        counted = evidence.weigh(
            rules,
            hints_used=obs.hints_used,
            prior_attempts=obs.prior_attempts,
            taught_first=obs.taught_first,
            item_type=obs.item_type,
            gap_days=elapsed_days if state.last_seen_at is not None else None,
            probe_days=get_settings().retention_probe_days,
            new_setting=(
                await _is_new_setting(session, obs.learner_id, kc_id, obs.setting, now=now)
                if rules.new_setting_weight != 1.0
                else None
            ),
            unsourced=judged[kc_id].unsourced,
            modality=obs.modality,
        )
        capped = evidence.cap_factor(
            rules,
            weight * counted.value,
            await _sitting_weight(session, obs.learner_id, kc_id, now=now)
            if rules.session_cap is not None
            else 0.0,
        )
        credit = counted.value * capped
        kc_outcome = evidence.outcome(rules, kc_score, obs.item_type)
        post = estimator.update(
            decayed, score=kc_outcome, difficulty=obs.difficulty, weight=weight * credit
        )
        if state.combined_ability is not None:
            # Measured evidence moves the combined estimate too (W3): it is the measured one
            # plus what has been inferred, not a second opinion that ignores answers.
            combined = estimator.update(
                _combined_of(state, now, estimator),
                score=kc_outcome,
                difficulty=obs.difficulty,
                weight=weight * credit,
            )
            state.combined_ability = combined.ability
            state.combined_uncertainty = combined.uncertainty
        state.ability = post.ability
        state.uncertainty = post.uncertainty
        state.last_seen_at = now
        state.measured_weight += weight * credit
        sources.append(
            _Source(
                kc_id=kc_id,
                weight=weight * credit,
                outcome=kc_outcome,
                diagnosis=(obs.kc_diagnoses or {}).get(kc_id),
            )
        )
        # Advance FSRS retention scheduling for this KC and denormalize the next due date.
        state.fsrs_card, state.due_at = scheduler.review(state.fsrs_card, score=kc_score, now=now)
        session.add(
            LearningEvent(
                learner_id=obs.learner_id,
                kc_id=kc_id,
                event_type="observation",
                attempt_id=attempt_id,
                payload={
                    # This KC's own score. Every consumer of an observation event — the
                    # profile estimators, the evidence summary, replay — is asking a per-KC
                    # question, so the per-KC number is the one that belongs under this key.
                    "score": kc_score,
                    # What the item scored as a whole, kept so an answer can still be
                    # reassembled from its per-KC fan-out.
                    "item_score": obs.score,
                    # Whether `score` above is a *distinct* judgement of this component or
                    # just the item's aggregate landing on it. Without the flag a replay
                    # cannot tell the two apart, and would hand back a per-component
                    # breakdown for an MCQ that never had one — resolution invented after
                    # the fact, which is worse than none.
                    "component_scored": obs.kc_scores is not None,
                    "difficulty": obs.difficulty,
                    "weight": weight,
                    "item_id": str(obs.item_id) if obs.item_id is not None else None,
                    "response": obs.response,
                    "latency_ms": obs.latency_ms,
                    "hints_used": obs.hints_used,
                    "prior_attempts": obs.prior_attempts,
                    "credit": credit,
                    "correct": obs.correct,
                    "detail": obs.detail,
                    "diagnosis": (obs.kc_diagnoses or {}).get(kc_id),
                    "estimator": estimator.name,
                    # Everything a replay needs to reproduce this step exactly (S56).
                    # `observed_at` rather than the row's `created_at`: `created_at` is the
                    # transaction's clock, so a batch written together ties, and the decay gap
                    # inferred from it would be zero for every step.
                    "schema_version": EVENT_SCHEMA_VERSION,
                    "estimator_config": estimator.config,
                    "observed_at": now.isoformat(),
                    "elapsed_days": elapsed_days,
                    "predicted": predicted,
                    "prior_ability": decayed.ability,
                    "prior_uncertainty": decayed.uncertainty,
                    "posterior_ability": post.ability,
                    "posterior_uncertainty": post.uncertainty,
                    "grading": obs.grading,
                    # Why `credit` is what it is (W2), and the score the update used.
                    "evidence": {
                        "tier": evidence.Tier.MEASURED,
                        "modality": obs.modality,
                        "factors": {**counted.factors, "session_cap": capped},
                        "outcome": kc_outcome,
                    },
                    **_taught_first_payload(obs),
                    **({"test_out": True} if obs.test_out else {}),
                },
            )
        )
        demonstrated_states.append(state)
        updated.append(state)
    await session.flush()
    await _confirm_transfers(session, obs.learner_id, demonstrated_states, now=now)
    stakes = {kc_id: at.stakes for kc_id, at in judged.items()}
    await _record_achievements(
        session, obs.learner_id, demonstrated_states, stakes, now=now, estimator=estimator
    )
    # Only demonstrated answers: a self-rating is not an unaided demonstration (S56).
    await _mark_evidence(session, obs.learner_id, demonstrated_states, stakes, now=now)
    await _propagate(
        session,
        obs.learner_id,
        sources,
        upstream,
        upstream_names,
        attempt_id=attempt_id,
        difficulty=obs.difficulty,
        now=now,
        estimator=estimator,
    )
    await session.flush()
    return updated


class _Source(BaseModel):
    """One measured component of an answer, as propagation needs it."""

    kc_id: uuid.UUID
    weight: float
    outcome: float
    diagnosis: dict | None = None


async def _upstream(
    session: AsyncSession, kc_ids: Sequence[uuid.UUID]
) -> tuple[list[propagation.Edge], dict[uuid.UUID, str]]:
    """The prerequisite edges within ``propagation.MAX_DEPTH`` levels above ``kc_ids``, and
    the prerequisites' names, which a grader's named prerequisite is matched against."""
    edges: list[propagation.Edge] = []
    names: dict[uuid.UUID, str] = {}
    seen = set(kc_ids)
    frontier = set(kc_ids)
    for _ in range(propagation.MAX_DEPTH):
        if not frontier:
            break
        rows = (
            await session.execute(
                select(KCEdge.prereq_kc_id, KCEdge.kc_id, KCEdge.weight, KC.name)
                .join(KC, KC.id == KCEdge.prereq_kc_id)
                .where(KCEdge.kc_id.in_(frontier))
                .order_by(KCEdge.created_at, KCEdge.id)
            )
        ).all()
        frontier = set()
        for prereq, kc, weight, name in rows:
            edges.append(propagation.Edge(prereq=prereq, kc=kc, weight=weight))
            names[prereq] = name
            if prereq not in seen:
                seen.add(prereq)
                frontier.add(prereq)
    return edges, names


async def _lock_states(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Collection[uuid.UUID]
) -> None:
    """Lock the learner's existing state rows for ``kc_ids``, in ascending id order (S34)."""
    if not kc_ids:
        return
    await session.execute(
        select(LearnerKCState.id)
        .where(LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id.in_(kc_ids))
        .order_by(LearnerKCState.kc_id)
        .with_for_update()
    )


def _named_prerequisite(
    source: _Source, edges: Sequence[propagation.Edge], names: Mapping[uuid.UUID, str]
) -> uuid.UUID | None:
    """The direct prerequisite of ``source`` the grader blamed by name, if it names one (S09).
    Matched the way the planner matches it, loosely by name; a name matching none is ignored."""
    raw = source.diagnosis
    if not isinstance(raw, dict) or raw.get("kind") != FailureKind.PREREQUISITE.value:
        return None
    named = str(raw.get("prerequisite", "")).strip()
    if not named:
        return None
    direct = [e.prereq for e in edges if e.kc == source.kc_id]
    index, _ = prereq_index.index_by_name([(str(kc), names.get(kc, "")) for kc in direct])
    found = index.get(prereq_index.normalise(named))
    return uuid.UUID(found) if found is not None else None


async def _propagate(
    session: AsyncSession,
    learner_id: uuid.UUID,
    sources: Sequence[_Source],
    edges: Sequence[propagation.Edge],
    names: Mapping[uuid.UUID, str],
    *,
    attempt_id: uuid.UUID,
    difficulty: float,
    now: datetime,
    estimator: MasteryEstimator,
) -> None:
    """Pass one answer's evidence to the prerequisites of what it measured (W3).

    Into each prerequisite's *combined* estimate only, under the cap, with one
    ``prerequisite_inference`` event per prerequisite that moved. A component the answer
    measured directly is skipped: it has better evidence than an inference about itself.
    """
    if not sources or not edges:
        return
    tagged = {source.kc_id for source in sources}
    targets = {edge.prereq for edge in edges} - tagged
    if not targets:
        return
    states = {
        state.kc_id: state
        for state in (
            await session.scalars(
                select(LearnerKCState).where(
                    LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id.in_(targets)
                )
            )
        ).all()
    }
    uncertainty = {
        kc: _combined_of(state, now, estimator).uncertainty for kc, state in states.items()
    }
    threshold = get_settings().detour_failure_threshold
    by_source = {source.kc_id: source for source in sources}
    shares = propagation.strongest(
        [
            propagation.success(source.kc_id, source.weight, edges)
            if source.outcome >= threshold
            else propagation.blame(
                source.kc_id,
                source.weight,
                edges,
                uncertainty,
                named=_named_prerequisite(source, edges, names),
            )
            for source in sources
        ]
    )
    for kc_id in sorted(set(shares) - tagged):
        share = shares[kc_id]
        state = await _get_or_create_state(session, learner_id, kc_id)
        applied = propagation.allowed(
            share.weight, inferred=state.inferred_weight, measured=state.measured_weight
        )
        if applied <= 0.0:
            continue
        source = by_source[share.source]
        prior = _combined_of(state, now, estimator)
        post = estimator.update(prior, score=source.outcome, difficulty=difficulty, weight=applied)
        state.combined_ability = post.ability
        state.combined_uncertainty = post.uncertainty
        state.inferred_at = now
        state.inferred_weight += applied
        session.add(
            LearningEvent(
                learner_id=learner_id,
                kc_id=kc_id,
                event_type=INFERENCE_EVENT,
                # In the payload, not the column: the column's unique index and every reader
                # that counts attempts by it mean "an answer at this component".
                payload={
                    "source_kc_id": str(share.source),
                    "source_attempt_id": str(attempt_id),
                    "direction": share.direction.value,
                    "depth": share.depth,
                    "named": share.named,
                    "score": source.outcome,
                    "difficulty": difficulty,
                    "requested_weight": share.weight,
                    "weight": applied,
                    "capped": applied < share.weight,
                    "prior_ability": prior.ability,
                    "prior_uncertainty": prior.uncertainty,
                    "posterior_ability": post.ability,
                    "posterior_uncertainty": post.uncertainty,
                    "observed_at": now.isoformat(),
                    "schema_version": EVENT_SCHEMA_VERSION,
                    "evidence": {"tier": evidence.Tier.INFERRED},
                },
            )
        )


async def _confirm_transfers(
    session: AsyncSession, learner_id: uuid.UUID, states: Sequence[LearnerKCState], *, now: datetime
) -> None:
    """Confirm head starts that a run of passes here has now earned (S24). After the flush, so
    the answer that completes the run is visible to ``passed_since``; before the achievement
    check, so that same answer can also earn the achievement."""
    pending = {state.kc_id: state.transferred_at for state in states if is_provisional(state)}
    if not pending:
        return
    settings = get_settings()
    confirmed = await passed_since(
        session,
        learner_id,
        {kc_id: at for kc_id, at in pending.items() if at is not None},
        threshold=settings.detour_failure_threshold,
        passes=settings.transfer_confirm_passes,
    )
    for state in states:
        if state.kc_id in confirmed:
            state.transfer_confirmed_at = now


async def _sitting_weight(
    session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID, *, now: datetime
) -> float:
    """The evidence weight this component has already taken in the current sitting (W2).

    A sitting is the profile's gap (``profile_session_gap_minutes``) back from ``now``, as
    ``recent_attempts_at_item`` reads it. Read after the component's state row is locked, so
    two answers in flight together cannot both see room under the cap.
    """
    end = now.astimezone(UTC).replace(tzinfo=None)
    start = end - timedelta(minutes=get_settings().profile_session_gap_minutes)
    when = observed_when()
    used = await session.scalar(
        select(
            func.sum(
                LearningEvent.payload["weight"].astext.cast(Float)
                * func.coalesce(LearningEvent.payload["credit"].astext.cast(Float), 1.0)
            )
        ).where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.kc_id == kc_id,
            _demonstrated_clause(),
            when > start,
            when <= end,
        )
    )
    return float(used or 0.0)


async def _is_new_setting(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_id: uuid.UUID,
    setting: str | None,
    *,
    now: datetime,
) -> bool:
    """Whether this component was attempted before, never in ``setting`` (W2 transfer factor).

    A first attempt is never new: there is nothing it was applied beyond. The same reading of
    a setting as ``_settings_evidence``: none, or a deleted item, is abstract.
    """
    mine = transfer.setting_of(setting)
    seen = func.coalesce(Item.setting, transfer.ABSTRACT)
    row = (
        await session.execute(
            select(func.count(), func.count().filter(seen == mine))
            .select_from(LearningEvent)
            .outerjoin(Item, cast(Item.id, String) == LearningEvent.payload["item_id"].astext)
            .where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.kc_id == kc_id,
                LearningEvent.event_type.in_(ATTEMPT_EVENTS),
                observed_when() <= now.astimezone(UTC).replace(tzinfo=None),
            )
        )
    ).one()
    return row[0] > 0 and row[1] == 0


def _taught_first_payload(obs: Observation) -> dict[str, bool]:
    """The ``taught_first`` key, present only on the rows that have it: every other attempt
    reads it as absent, which ``passed_since`` coalesces to false."""
    return {"taught_first": True} if obs.taught_first else {}


async def recent_attempts_at_item(
    session: AsyncSession,
    learner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    now: datetime | None = None,
    within_minutes: int | None = None,
) -> int:
    """How many times this learner already attempted this item in the current sitting.

    Repeat exposure only costs evidence while the question is still fresh: re-answering
    something you were just told you got wrong is not an independent demonstration, but
    meeting it again weeks later is exactly the retention practice FSRS schedules. The window
    is therefore the same "one sitting" gap the learner profile uses.

    Counts *attempts*, not rows — one answer writes one event per tagged KC. Rows predating
    ``attempt_id`` (and any whose KC was since deleted) each stand alone, matching how the
    rest of the engine reads an unattributed row.

    ``LearningEvent.created_at`` is a naive ``TIMESTAMP`` written by Postgres's ``now()``,
    which is UTC in this deployment, so the cutoff drops tzinfo — the same convention as
    ``services.analytics.get_activity``.
    """
    now = now or datetime.now(UTC)
    minutes = (
        within_minutes if within_minutes is not None else get_settings().profile_session_gap_minutes
    )
    since = (now - timedelta(minutes=minutes)).replace(tzinfo=None)
    return (
        await session.scalar(
            select(func.count(distinct(func.coalesce(LearningEvent.attempt_id, LearningEvent.id))))
            .select_from(LearningEvent)
            .where(
                LearningEvent.learner_id == learner_id,
                # Both kinds: "have they just seen this question" is true whoever marked it.
                LearningEvent.event_type.in_(ATTEMPT_EVENTS),
                LearningEvent.created_at >= since,
                LearningEvent.payload["item_id"].astext == str(item_id),
            )
        )
        or 0
    )


async def seed_prior(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_id: uuid.UUID,
    estimate: Estimate,
    *,
    source: str = "placement",
) -> LearnerKCState | None:
    """Set an initial ability/uncertainty for a KC that has no evidence yet.

    Unlike ``record_observation``, this sets a state directly rather than Bayesian-updating
    a prior — there's no real interaction to weigh, just a soft signal (e.g. placement
    inference). It sets the *combined* estimate, where teaching starts from, and leaves the
    measured one at the population prior: what a learner says about themselves never counts
    toward mastery (W5). Only writes if the learner has no existing state for this KC, so it never
    overwrites real evidence (from an answered item or an earlier seed). Logs a
    ``LearningEvent`` like any other tracer write, for replayability.
    """
    if session.info.get("admin_actor_id"):
        return None
    existing = await session.scalar(
        select(LearnerKCState).where(
            LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id == kc_id
        )
    )
    if existing is not None:
        return None
    state = LearnerKCState(
        learner_id=learner_id,
        kc_id=kc_id,
        combined_ability=estimate.ability,
        combined_uncertainty=estimate.uncertainty,
    )
    session.add(state)
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=kc_id,
            event_type="placement_seed",
            payload={
                "ability": estimate.ability,
                "uncertainty": estimate.uncertainty,
                "source": source,
                "schema_version": EVENT_SCHEMA_VERSION,
                "evidence": {"tier": evidence.Tier.SELF_REPORTED},
            },
        )
    )
    await session.flush()
    return state


async def seed_transfer(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    target_kc_id: uuid.UUID,
    source_kc_id: uuid.UUID,
    link_id: uuid.UUID,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
) -> LearnerKCState | None:
    """Give ``target_kc_id`` a provisional head start from ``source_kc_id`` (S24).

    Only when the source has ability evidence and the target has none — a placement guess on
    the target may be replaced, an answer never. The estimate is the source's, decayed to now,
    with uncertainty raised to ``transfer_uncertainty_floor``, and it becomes the target's
    *combined* estimate only: mastery here is earned here (W5). With several sources, the one
    giving the higher conservative estimate wins, so a later, weaker link changes nothing.
    Returns the target's state when it was seeded, ``None`` when nothing changed.
    """
    now = now or datetime.now(UTC)
    source = await session.scalar(
        select(LearnerKCState).where(
            LearnerKCState.learner_id == learner_id, LearnerKCState.kc_id == source_kc_id
        )
    )
    if source is None or source.last_seen_at is None:
        return None
    # Spec §5.1's payload names the source's subject, so a reader of the event log knows where
    # a head start came from without re-joining KC -> Topic -> Subject itself.
    source_subject_id = await session.scalar(
        select(Topic.subject_id).join(KC, KC.topic_id == Topic.id).where(KC.id == source_kc_id)
    )
    current = estimator.decay(
        _estimate_of(source), elapsed_days=_elapsed_days(source.last_seen_at, now)
    )
    seeded = Estimate(
        ability=current.ability,
        uncertainty=max(current.uncertainty, get_settings().transfer_uncertainty_floor),
    )
    target = await _get_or_create_state(session, learner_id, target_kc_id)
    if target.last_seen_at is not None:
        return None
    if (
        target.transferred_at is not None
        and _combined_of(target, now, estimator).conservative >= seeded.conservative
    ):
        return None
    # Replaces whatever the combined estimate was built on (W3). What was inferred stays
    # counted against the cap.
    target.combined_ability, target.combined_uncertainty = seeded.ability, seeded.uncertainty
    target.transferred_from_kc_id = source_kc_id
    target.transferred_at = now
    target.transfer_confirmed_at = None
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=target_kc_id,
            event_type=TRANSFER_SEED_EVENT,
            payload={
                "link_id": str(link_id),
                "source_kc_id": str(source_kc_id),
                "source_subject_id": (
                    str(source_subject_id) if source_subject_id is not None else None
                ),
                "ability": seeded.ability,
                "uncertainty": seeded.uncertainty,
                "schema_version": EVENT_SCHEMA_VERSION,
                "evidence": {"tier": evidence.Tier.INFERRED},
            },
        )
    )
    await session.flush()
    return target


async def revoke_transfer(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    target_kc_id: uuid.UUID,
    source_kc_id: uuid.UUID,
    link_id: uuid.UUID,
) -> bool:
    """Withdraw the head start ``source_kc_id`` gave ``target_kc_id`` — only if no answer here
    has built on it yet (S24). Once there are answers the estimate rests on them and stands,
    still provisional until confirmed. Returns whether anything was withdrawn."""
    target = await _get_or_create_state(session, learner_id, target_kc_id)
    if target.transferred_from_kc_id != source_kc_id or target.last_seen_at is not None:
        return False
    target.combined_ability = target.combined_uncertainty = None
    target.transferred_from_kc_id = None
    target.transferred_at = None
    target.transfer_confirmed_at = None
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=target_kc_id,
            event_type=TRANSFER_REVOKED_EVENT,
            payload={"link_id": str(link_id), "source_kc_id": str(source_kc_id)},
        )
    )
    await session.flush()
    return True


async def provisional_kc_ids(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    ids = list(kc_ids)
    if not ids:
        return set()
    return set(
        await session.scalars(
            select(LearnerKCState.kc_id).where(
                LearnerKCState.learner_id == learner_id,
                LearnerKCState.kc_id.in_(ids),
                LearnerKCState.transferred_at.is_not(None),
                LearnerKCState.transfer_confirmed_at.is_(None),
            )
        )
    )


async def due_reviews(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    now: datetime | None = None,
    limit: int | None = None,
) -> list[ReviewItem]:
    """KCs whose FSRS review has come due (``due_at <= now``), soonest-due first.

    This is the retention half of the tracer: the lesson-plan policy interleaves these
    into new material so knowledge stays durable (§7.7). Capped at ``settings.due_reviews_limit``
    by default — a real (if generous) bound, distinct from ``reviews_due_item_limit`` which
    separately bounds how many of these get an item eagerly resolved.
    """
    now = now or datetime.now(UTC)
    limit = limit if limit is not None else get_settings().due_reviews_limit
    states = (
        await session.scalars(
            select(LearnerKCState)
            .where(
                LearnerKCState.learner_id == learner_id,
                LearnerKCState.due_at.is_not(None),
                LearnerKCState.due_at <= now,
            )
            .order_by(LearnerKCState.due_at)
            .limit(limit)
        )
    ).all()
    return [ReviewItem.model_validate(s) for s in states]


class RetentionCheck(BaseModel):
    """A component due a delayed, independent check of retention (S14)."""

    kc_id: uuid.UUID
    due_at: datetime
    ability: float
    uncertainty: float


def naive_utc(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


async def _marked_states(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_ids: Collection[uuid.UUID] | None,
    *,
    now: datetime,
) -> list[LearnerKCState]:
    """The learner's states (optionally only ``kc_ids``), milestones filled in where missing."""
    stmt = select(LearnerKCState).where(LearnerKCState.learner_id == learner_id)
    if kc_ids is not None:
        stmt = stmt.where(LearnerKCState.kc_id.in_(list(kc_ids)))
    states = list((await session.scalars(stmt)).all())
    unmarked = [s for s in states if s.evidence_marked_at is None]
    if unmarked:
        stakes = await stakes_by_kc(session, learner_id, [s.kc_id for s in unmarked])
        await _mark_evidence(session, learner_id, unmarked, stakes, now=now)
        await session.flush()
    return states


async def due_retention_checks(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    kc_ids: Collection[uuid.UUID] | None = None,
    now: datetime | None = None,
) -> list[RetentionCheck]:
    """Components owed the second unaided demonstration retention needs, soonest first.

    Due when the component has an unaided answer, has not shown retention, the latest unaided
    answer is at least ``retention_min_days`` old (sooner could not count) — and either FSRS
    has brought its review up or ``retention_probe_days`` have passed. FSRS may bring a check
    forward; the interval makes sure one arrives. Derived, never stored, so a missed check
    stays due. Stops once retention is shown: keeping it fresh afterwards is not this.

    Read from the milestones (S62): a component with an unaided answer and no retention shown
    is a candidate, and its dates are all on the state row, so no event is read once the row is
    marked. ``kc_ids`` limits the read to those components.
    """
    now_aware = now or datetime.now(UTC)
    states = await _marked_states(session, learner_id, kc_ids, now=now_aware)
    return _retention_due(states, now=now_aware)


def _retention_due(states: Sequence[LearnerKCState], *, now: datetime) -> list[RetentionCheck]:
    """The retention checks ``states`` owe at ``now`` — milestones and dates only, no reads."""
    settings = get_settings()
    now_naive = naive_utc(now)
    min_days = settings.retention_min_days
    probe_days = max(settings.retention_probe_days, min_days)
    due: list[RetentionCheck] = []
    for state in states:
        if state.unaided_last_at is None or state.retention_shown_at is not None:
            continue
        last = naive_utc(state.unaided_last_at)
        earliest = last + timedelta(days=min_days)
        by_interval = last + timedelta(days=probe_days)
        # The earlier of FSRS's date and the interval, never before a check could count.
        fsrs = naive_utc(state.due_at) if state.due_at is not None else None
        when = min(by_interval, max(fsrs, earliest)) if fsrs is not None else by_interval
        if when <= now_naive:
            due.append(
                RetentionCheck(
                    kc_id=state.kc_id,
                    # Aware again on the way out: it is served over the API, and a timestamp
                    # without a zone is read as the browser's local time.
                    due_at=when.replace(tzinfo=UTC),
                    ability=state.ability,
                    uncertainty=state.uncertainty,
                )
            )
    return sorted(due, key=lambda c: c.due_at)


class Struggle(BaseModel):
    """How badly, and why, a learner is currently stuck on one component (S11).

    ``consecutive_failures`` counts back from the most recent attempt and stops at the first
    one that went well — a learner who failed twice and then succeeded is not stuck, and a
    lifetime tally would say they were forever.
    """

    consecutive_failures: int = 0
    diagnosed_prerequisite: str = ""
    """The prerequisite the grader named in the most recent attempt that blamed one (S09).
    Free text, and not resolved to a KC here: the planner owns the graph."""


async def recent_struggle(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_id: uuid.UUID,
    *,
    threshold: float,
    limit: int = 10,
) -> Struggle:
    """Read the learner's recent run of attempts at ``kc_id``, newest first.

    A missed test-out question is left out: the learner asked to be tested, and a miss corrects
    the estimate without sending them anywhere (W5). A passed one still ends a run.

    Ordered by ``observed_at``, not ``created_at``, for the reason S56 recorded: `created_at`
    is the transaction's clock, so a batch written together ties and the "most recent"
    attempt would be whichever row the scan happened to reach first.
    """
    when = func.coalesce(
        LearningEvent.payload["observed_at"].astext.cast(DateTime), LearningEvent.created_at
    )
    rows = (
        await session.execute(
            select(
                LearningEvent.payload["score"].astext.cast(Float),
                LearningEvent.payload["diagnosis"],
            )
            .where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.kc_id == kc_id,
                # Both kinds: a run of "Again" is a learner asking for help, which is not a claim.
                LearningEvent.event_type.in_(ATTEMPT_EVENTS),
                or_(
                    LearningEvent.payload["test_out"].astext.is_(None),
                    LearningEvent.payload["score"].astext.cast(Float) >= threshold,
                ),
            )
            .order_by(when.desc(), LearningEvent.id.desc())
            .limit(limit)
        )
    ).all()

    failures = 0
    for score, _ in rows:
        if score is None or score >= threshold:
            break
        failures += 1

    named = ""
    for _, raw in rows:
        if isinstance(raw, dict) and raw.get("kind") == FailureKind.PREREQUISITE.value:
            named = str(raw.get("prerequisite", "")).strip()
            if named:
                break
    return Struggle(consecutive_failures=failures, diagnosed_prerequisite=named)


async def prior_failure_kinds(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_ids: Sequence[uuid.UUID],
    *,
    limit: int = 20,
) -> dict[uuid.UUID, dict[FailureKind, int]]:
    """How often each failure kind has already come up per component (S09).

    A diagnosis was a property of one attempt and nothing joined them up, so a misconception
    recurring five times was indistinguishable from five unrelated slips — and those want
    opposite responses. The fifth repetition of one wrong idea means the explanation is not
    working and the approach has to change; five different slips mean the learner is basically
    fine and having a bad run.

    This is deliberately a **count, not a confidence**. The per-diagnosis ``confidence`` is the
    model's own and is not calibrated, so nothing may gate on it (``app.learning.diagnosis``).
    Recurrence is evidence of a different kind: the same label arising independently across
    separate attempts, on separate items, graded in separate calls. It costs nothing to compute
    and it does not ask the model to be right about how sure it is.

    Ordered by ``observed_at`` for the reason S56 recorded — ``created_at`` is the transaction
    clock — and capped per component, so a learner with years of history pays a bounded read.
    """
    if not kc_ids:
        return {}
    when = func.coalesce(
        LearningEvent.payload["observed_at"].astext.cast(DateTime), LearningEvent.created_at
    )
    counts: dict[uuid.UUID, dict[FailureKind, int]] = {}
    for kc_id in kc_ids:
        rows = (
            await session.execute(
                select(LearningEvent.payload["diagnosis"])
                .where(
                    LearningEvent.learner_id == learner_id,
                    LearningEvent.kc_id == kc_id,
                    LearningEvent.event_type == "observation",
                )
                .order_by(when.desc(), LearningEvent.id.desc())
                .limit(limit)
            )
        ).all()
        per_kc: dict[FailureKind, int] = {}
        for (raw,) in rows:
            if not isinstance(raw, dict):
                continue
            try:
                kind = FailureKind(str(raw.get("kind")))
            except ValueError:
                continue  # a vocabulary that has since changed is not a reason to fail
            if kind in ACTIONABLE:
                per_kc[kind] = per_kc.get(kind, 0) + 1
        if per_kc:
            counts[kc_id] = per_kc
    return counts


DETOUR_EVENT = "detour"
"""``LearningEvent.event_type`` for a prerequisite detour being taken (S11).

Tagged to the **blocked** component rather than the prerequisite the learner is sent to,
because the question this record exists to answer is "did detouring help *this* component" —
the prerequisite is where they went, not what was stuck. Every other reader of the event log
filters on ``"observation"`` explicitly, so this adds a row type without changing what any of
them see.
"""


def record_detour(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    blocked_kc_id: uuid.UUID,
    prereq_kc_id: uuid.UUID,
    reason: str,
    consecutive_failures: int,
    proposed: bool = False,
) -> None:
    """Record that a learner was sent to ``prereq_kc_id`` before ``blocked_kc_id``.

    Detours were a plan mutation and nothing else: the step appeared, the step closed, and no
    trace survived that a decision had been made. "Does detouring help?" is precisely the kind
    of question S59 exists to ask, and it could not be asked of the data at all — there was no
    data. Added to the session, not committed: it belongs to the same transaction as the plan
    revision that caused it, so a rolled-back revision does not leave a detour on the record
    that never happened.

    ``proposed`` (S11): whether this trip was only *offered* (exploration guidance) rather than
    taken outright (guided). An offer is still worth recording — it is still a route the
    learner was sent, and the cap on repeat trips (``detour_attempts``) does not care whether
    the learner had a say in taking it.
    """
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=blocked_kc_id,
            event_type="admin_detour" if session.info.get("admin_actor_id") else DETOUR_EVENT,
            payload={
                "admin_actor_id": session.info.get("admin_actor_id"),
                "admin_action_id": session.info.get("admin_action_id"),
                "prereq_kc_id": str(prereq_kc_id),
                "reason": reason,
                "consecutive_failures": consecutive_failures,
                "proposed": proposed,
            },
        )
    )


async def detour_attempts(
    session: AsyncSession, learner_id: uuid.UUID, blocked_kc_id: uuid.UUID
) -> dict[uuid.UUID, int]:
    """How many times this learner has been detoured to each prerequisite of one component.

    What the cap is read from: a prerequisite the learner has already been sent to twice, and
    is still failing the blocked component after, is not the blocker — or detouring to it is
    not the remedy. Either way a third trip is not the answer, and without this count nothing
    stopped the same detour firing on every failed attempt forever.
    """
    rows = (
        await session.execute(
            select(LearningEvent.payload["prereq_kc_id"].astext).where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.kc_id == blocked_kc_id,
                LearningEvent.event_type == DETOUR_EVENT,
            )
        )
    ).all()
    counts: dict[uuid.UUID, int] = {}
    for (raw,) in rows:
        try:
            kc_id = uuid.UUID(str(raw))
        except (TypeError, ValueError):
            continue  # a payload written by hand or by a future shape; not a reason to fail
        counts[kc_id] = counts.get(kc_id, 0) + 1
    return counts


PROBE_OFFER_EVENT = "probe_offer"
"""Guru offered to check the likeliest prerequisite after a failed answer (W3/W4): "this may be
down to X, want to check it?". Tagged to the component that was failed, like ``DETOUR_EVENT``.
A decision about what to offer, not evidence about the learner's ability."""

PROBE_RESPONSE_EVENT = "probe_response"
"""What the learner did with a probe offer: ``accept`` or ``decline``, or ``auto`` when it ran
by itself because they switched that on. Read by the steering belief (W4)."""


DETOUR_OUTCOME_EVENT = "detour_outcome"
"""``LearningEvent.event_type`` for how a detour ended (S11): the gap was real
(``"mastered"``), it wasn't (``"disproved"``), or the learner declined the trip
(``"skipped"``).

A decision about the plan, not evidence about the learner — it never touches the tracer or
FSRS. Tagged to the **blocked** component, like ``DETOUR_EVENT``, for the same reason: the
record is about whether that route helped *it*.
"""


def record_detour_outcome(
    session: AsyncSession,
    *,
    learner_id: uuid.UUID,
    blocked_kc_id: uuid.UUID,
    prereq_kc_id: uuid.UUID,
    outcome: str,
) -> None:
    """Record how a detour to ``prereq_kc_id`` (for ``blocked_kc_id``) ended.

    Added to the session, not committed — like ``record_detour``, it belongs to the same
    transaction as the plan revision that closed the detour, so a rolled-back revision does
    not leave an outcome on the record that never happened.
    """
    session.add(
        LearningEvent(
            learner_id=learner_id,
            kc_id=blocked_kc_id,
            event_type=(
                "admin_detour_outcome"
                if session.info.get("admin_actor_id")
                else DETOUR_OUTCOME_EVENT
            ),
            payload={
                "admin_actor_id": session.info.get("admin_actor_id"),
                "admin_action_id": session.info.get("admin_action_id"),
                "prereq_kc_id": str(prereq_kc_id),
                "outcome": outcome,
            },
        )
    )


CLOSED_DETOUR_OUTCOMES = frozenset({"skipped"})
"""Outcomes that bar a route from being offered again for this blocked component (S11).

Only the learner's own "no". Not ``"mastered"``: mastering the prerequisite is success, not a
reason to bar the route should it ever legitimately reopen. Not ``"disproved"`` either: that
is an inference from a handful of answers and can be wrong, and a permanent bar would make a
wrong one unrecoverable — ``detour_max_repeats`` already stops a route being tried forever."""


async def closed_detour_routes(
    session: AsyncSession, learner_id: uuid.UUID, blocked_kc_id: uuid.UUID
) -> set[uuid.UUID]:
    """Prerequisites whose detour route for ``blocked_kc_id`` is closed for good.

    A route closes the moment any outcome event for it lands on ``"skipped"`` — the learner
    already declined it, and offering it again would ask a question they have answered.
    """
    rows = (
        await session.execute(
            select(
                LearningEvent.payload["prereq_kc_id"].astext,
                LearningEvent.payload["outcome"].astext,
            ).where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.kc_id == blocked_kc_id,
                LearningEvent.event_type == DETOUR_OUTCOME_EVENT,
            )
        )
    ).all()
    closed: set[uuid.UUID] = set()
    for raw_prereq, outcome in rows:
        if outcome not in CLOSED_DETOUR_OUTCOMES:
            continue
        try:
            closed.add(uuid.UUID(str(raw_prereq)))
        except (TypeError, ValueError):
            continue  # a payload written by hand or by a future shape; not a reason to fail
    return closed


async def passed_since(
    session: AsyncSession,
    learner_id: uuid.UUID,
    opened: Mapping[uuid.UUID, datetime],
    *,
    threshold: float,
    passes: int,
) -> set[uuid.UUID]:
    """Which of these KCs the learner has answered well, alone, ``passes`` times running since
    each one's detour began.

    What disproves a detour (S11). One answer is too small a sample to conclude anything — a
    guess or an easy item gets there — so this looks for a run: counting back from the latest
    demonstrated attempt, ``passes`` unassisted, untaught passes on different questions before
    any failure. A failure ends the run; a pass that was helped or taught is neither, so it
    neither counts nor breaks it. A self-rating is not an answer, help turns an answer into a
    joint one, and an answer given straight after a worked example (guided practice) shows the
    teaching landed — the detour working, not the detour being unnecessary. Questions are told
    apart by ``item_id``; an attempt with none is its own question.
    """
    if not opened:
        return set()
    when = observed_when()
    # `when` reads as a naive UTC timestamp — `LearningEvent.created_at` is written naive by
    # Postgres's `now()` (UTC in this deployment), and `observed_at`'s offset is dropped on
    # cast to `DateTime`. Every `at` compared against it must be naive UTC too, or asyncpg
    # refuses to bind an offset-aware value against a `timestamp without time zone` column.
    naive_opened = {
        kc: at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo is not None else at
        for kc, at in opened.items()
    }
    score = LearningEvent.payload["score"].astext.cast(Float)
    counts = and_(
        unassisted_clause(),
        func.coalesce(LearningEvent.payload["taught_first"].astext, "false") != "true",
    )
    rows = await session.execute(
        select(
            LearningEvent.kc_id,
            score >= threshold,
            counts,
            func.coalesce(LearningEvent.payload["item_id"].astext, LearningEvent.id.cast(String)),
        )
        .where(
            LearningEvent.learner_id == learner_id,
            _demonstrated_clause(),
            or_(*(and_(LearningEvent.kc_id == kc, when >= at) for kc, at in naive_opened.items())),
        )
        .order_by(LearningEvent.kc_id, when.desc(), LearningEvent.created_at.desc())
    )
    items: dict[uuid.UUID, set[str]] = {}
    broken: set[uuid.UUID] = set()
    for kc_id, passed, counted, item in rows:
        if kc_id in broken:
            continue
        if not passed:
            broken.add(kc_id)  # the run, counted back from the latest, ends at a failure
        elif counted:
            items.setdefault(kc_id, set()).add(item)
    return {kc_id for kc_id, seen in items.items() if len(seen) >= passes}


async def on_a_run(
    session: AsyncSession,
    learner_id: uuid.UUID,
    kc_ids: Collection[uuid.UUID],
    *,
    threshold: float,
    passes: int,
) -> set[uuid.UUID]:
    """Which of these the learner has passed alone on ``passes`` different questions since they
    last failed one (W7): the run ``passed_since`` looks for, over their whole history.

    Counted by the database, so what it returns does not grow with that history: this is read
    on every plan revision.
    """
    if not kc_ids:
        return set()
    score = LearningEvent.payload["score"].astext.cast(Float)
    mine = and_(
        LearningEvent.learner_id == learner_id,
        LearningEvent.kc_id.in_(kc_ids),
        _demonstrated_clause(),
    )
    failed = (
        select(LearningEvent.kc_id, func.max(observed_when()).label("at"))
        .where(mine, score < threshold)
        .group_by(LearningEvent.kc_id)
        .subquery()
    )
    item = func.coalesce(LearningEvent.payload["item_id"].astext, LearningEvent.id.cast(String))
    rows = await session.scalars(
        select(LearningEvent.kc_id)
        .outerjoin(failed, failed.c.kc_id == LearningEvent.kc_id)
        .where(
            mine,
            score >= threshold,
            unassisted_clause(),
            or_(failed.c.at.is_(None), observed_when() > failed.c.at),
        )
        .group_by(LearningEvent.kc_id)
        .having(func.count(distinct(item)) >= passes)
    )
    return {kc_id for kc_id in rows if kc_id is not None}


async def reported_well(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Collection[uuid.UUID]
) -> set[uuid.UUID]:
    """Which of these the learner last said went well (W8). Only their word: it lets a plan move
    past what Guru cannot check, and nothing that decides mastery reads it."""
    if not kc_ids:
        return set()
    rows = await session.execute(
        select(LearningEvent.kc_id, LearningEvent.payload["score"].astext.cast(Float))
        .distinct(LearningEvent.kc_id)
        .where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.kc_id.in_(kc_ids),
            LearningEvent.event_type == SELF_REPORT_EVENT,
        )
        .order_by(LearningEvent.kc_id, observed_when().desc(), LearningEvent.id.desc())
    )
    return {kc_id for kc_id, score in rows if kc_id is not None and score >= REPORTED_WELL}


async def got_last_right(
    session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID, *, threshold: float
) -> bool:
    """Whether the learner's latest judged answer on ``kc_id`` was right with no hints (W7).

    A worked example straight before it is fine: this asks whether they are ready to try the
    next one alone, not whether they have already shown they can.
    """
    row = (
        await session.execute(
            select(
                LearningEvent.payload["score"].astext.cast(Float),
                func.coalesce(LearningEvent.payload["hints_used"].astext.cast(Integer), 0),
            )
            .where(
                LearningEvent.learner_id == learner_id,
                LearningEvent.kc_id == kc_id,
                _demonstrated_clause(),
            )
            .order_by(observed_when().desc(), LearningEvent.id.desc())
            .limit(1)
        )
    ).first()
    return row is not None and row[0] is not None and row[0] >= threshold and row[1] == 0


async def rollup_topic(
    session: AsyncSession,
    learner_id: uuid.UUID,
    topic_id: uuid.UUID,
    *,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
) -> rollups.Rollup:
    """Roll a topic's components up (equal weight per component), with coverage (W3)."""
    kc_ids = (await session.scalars(select(KC.id).where(KC.topic_id == topic_id))).all()
    standings = await kc_standings(session, learner_id, kc_ids, now=now, estimator=estimator)
    statuses = await kc_statuses(session, learner_id, standings)
    return rollups.components([(s.current, statuses[kc]) for kc, s in standings.items()])


async def subject_level(
    session: AsyncSession, learner_id: uuid.UUID, subject_id: uuid.UUID
) -> Estimate:
    """The best guess at a learner's level across a subject, head starts and inferred evidence
    included — for pitching a question, never for a mastery claim."""
    kc_ids = (
        await session.scalars(
            select(KC.id).join(Topic, Topic.id == KC.topic_id).where(Topic.subject_id == subject_id)
        )
    ).all()
    standings = await kc_standings(session, learner_id, kc_ids)
    return aggregate([s.combined for s in standings.values()])


async def rollup_subject(
    session: AsyncSession,
    learner_id: uuid.UUID,
    subject_id: uuid.UUID,
    *,
    now: datetime | None = None,
    estimator: MasteryEstimator = DEFAULT_ESTIMATOR,
) -> rollups.Rollup:
    """Roll a subject's topics up, each weighted by its number of components, with coverage."""
    # Two queries, not two per topic: the whole subject's KCs, then every state row for them,
    # then the aggregation in memory (S62).
    rows = (
        await session.execute(
            select(KC.id, KC.topic_id)
            .join(Topic, Topic.id == KC.topic_id)
            .where(Topic.subject_id == subject_id)
        )
    ).all()
    kcs_by_topic: dict[uuid.UUID, list[uuid.UUID]] = {}
    for kc_id, topic_id in rows:
        kcs_by_topic.setdefault(topic_id, []).append(kc_id)
    standings = await kc_standings(
        session, learner_id, [kc_id for kc_id, _ in rows], now=now, estimator=estimator
    )
    statuses = await kc_statuses(session, learner_id, standings)
    return rollups.nodes(
        [
            rollups.components([(standings[k].current, statuses[k]) for k in kc_ids])
            for kc_ids in kcs_by_topic.values()
        ]
    )


@runtime_checkable
class KnowledgeTracer(Protocol):
    """The stateful, DB-backed tracer seam (TECHNICAL_DESIGN §7.2).

    Three operations: ``estimate`` a KC's current mastery, ``update`` from one graded
    interaction (mastery + FSRS scheduling + event log), and list ``due_reviews``. The
    *pure* mastery math sits one layer down behind :class:`MasteryEstimator`; swapping
    Elo/Glicko → DKT means a new implementation of *this* interface, not new call sites.
    """

    name: str

    async def estimate(
        self, session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID
    ) -> Estimate: ...

    async def update(self, session: AsyncSession, obs: Observation) -> Sequence[LearnerKCState]: ...

    async def due_reviews(
        self, session: AsyncSession, learner_id: uuid.UUID
    ) -> Sequence[ReviewItem]: ...


class GlickoTracer:
    """The current ``KnowledgeTracer``: continuous Elo/Glicko mastery + FSRS retention.

    A thin facade over this module's functions, holding the swappable estimator — the same
    Protocol-plus-default-instance shape as :class:`MasteryEstimator` / ``DEFAULT_ESTIMATOR``.
    """

    name = "glicko+fsrs"

    def __init__(self, estimator: MasteryEstimator = DEFAULT_ESTIMATOR) -> None:
        self._estimator = estimator

    async def estimate(
        self, session: AsyncSession, learner_id: uuid.UUID, kc_id: uuid.UUID
    ) -> Estimate:
        return await estimate_kc(session, learner_id, kc_id, estimator=self._estimator)

    async def update(self, session: AsyncSession, obs: Observation) -> list[LearnerKCState]:
        return await record_observation(session, obs, estimator=self._estimator)

    async def due_reviews(self, session: AsyncSession, learner_id: uuid.UUID) -> list[ReviewItem]:
        return await due_reviews(session, learner_id)


DEFAULT_TRACER: KnowledgeTracer = GlickoTracer()
"""The tracer the engine runs today. Swapping it (→ DKT) touches only this binding."""


class KCEvidence(BaseModel):
    """What a KC's mastery estimate actually rests on (S14).

    The estimate is one number and cannot say whether it came from solving four different
    problems unaided over three weeks or from answering the same question four times in ten
    minutes after being told the answer. Those are not the same claim about a learner, and
    only one of them is what "mastered" is meant to mean.

    Counting is over the KC-tagged event log, so it needs no new table and covers history
    recorded before this existed.
    """

    kc_id: uuid.UUID
    attempts: int
    # Distinct items, and distinct items answered with no hint and no earlier look at that
    # same question in the sitting — the assistance signal S13 already records.
    distinct_items: int
    unassisted_items: int
    # Distinct unassisted attempts, and the days between the first and the last of them.
    # Both endpoints are unassisted on purpose: a span measured from the first attempt of
    # *any* kind reported a hinted January and an unaided March as sixty days of retention,
    # on one demonstration. The span is None below two attempts, because one demonstration
    # has no span to measure and a 0.0 would read as "measured, and it was zero".
    unassisted_attempts: int
    unassisted_span_days: float | None
    # When the first and the latest unaided demonstration were (naive UTC), or None. A
    # retention check is timed from the latest (S14).
    first_unassisted_at: datetime | None = None
    last_unassisted_at: datetime | None = None
    # Every setting this component's attempts were set in (S14; NULL and deleted items are
    # abstract), and the setting of the earliest unaided, judged, correct answer in a setting
    # no earlier attempt used — transfer. None until then. A first answer is never transfer:
    # there is nothing it was applied *beyond*.
    practised_settings: frozenset[str] = frozenset()
    transfer_setting: str | None = None
    # Self-rated attempts at this component (S56). Counted separately rather than folded in:
    # a rating is not backing for the estimate, but it is not nothing either, and an
    # interaction that vanished from the summary would make the history a lie of omission.
    self_reported_attempts: int

    @property
    def transfer_shown(self) -> bool:
        """Applied unaided, correctly, in a setting it was never practised in (S14)."""
        return self.transfer_setting is not None

    def meets(self, policy: MasteryPolicy) -> bool:
        """Whether there is the unaided evidence ``policy`` asks for besides its bar (W5)."""
        return policy.evidence_met(
            checks=self.unassisted_attempts,
            items=self.unassisted_items,
            span_days=self.unassisted_span_days,
        )

    def retention_shown(self, *, min_days: float) -> bool:
        """Demonstrated unaided at least twice, at least ``min_days`` apart.

        Both conditions are stated although a positive ``min_days`` implies the count: a
        configured 0 would otherwise silently collapse this back to "was ever answered
        unaided", which is the bug this rule replaced.
        """
        return (
            self.unassisted_attempts >= 2
            and self.unassisted_span_days is not None
            and self.unassisted_span_days >= min_days
        )


def _demonstrated_clause() -> ColumnElement[bool]:
    """An attempt the learner was judged on, as opposed to one they rated themselves (S56)."""
    return LearningEvent.event_type == "observation"


def unassisted_clause() -> ColumnElement[bool]:
    """An attempt made with no hints, not a re-look at the same question, and not given straight
    after a worked example of it (S14). Guided practice teaches before it asks; an answer given
    moments after being shown how is not the independent demonstration retention needs."""
    return and_(
        func.coalesce(LearningEvent.payload["hints_used"].astext.cast(Integer), 0) == 0,
        func.coalesce(LearningEvent.payload["prior_attempts"].astext.cast(Integer), 0) == 0,
        func.coalesce(LearningEvent.payload["taught_first"].astext, "false") != "true",
    )


def observed_when() -> ColumnElement[datetime]:
    """`observed_at` and not `created_at`, for the reason S56 records: `created_at` is the
    transaction's clock, so a batch written together ties and an event recorded with an
    explicit time does not match it at all. Older rows have no `observed_at` and fall back."""
    return func.coalesce(
        LearningEvent.payload["observed_at"].astext.cast(DateTime), LearningEvent.created_at
    )


async def kc_evidence(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, KCEvidence]:
    """Evidence quality for many KCs in one query.

    One query for the whole set, like ``estimate_kcs``: this is read alongside a subject's
    mastery roll-up, and a per-KC call there would put the page back where S62 found it.
    A KC with no attempts at all (demonstrated or self-reported) is absent from the result
    rather than present and empty — the caller already knows which it asked for, and "no
    evidence" is not a row. A KC whose only history is self-reports *is* present, with every
    demonstrated count at zero: the self-reports are why it has a row, and
    ``self_reported_attempts`` says so (S56).
    """
    if not kc_ids:
        return {}
    # An attempt is unassisted when it used no hints and was not a re-look at the same
    # question in the same sitting. Both are recorded per event by ``record_observation``.
    unassisted = unassisted_clause()
    item = LearningEvent.payload["item_id"].astext
    when = observed_when()
    attempt_key = func.coalesce(LearningEvent.attempt_id, LearningEvent.id)
    # The row set now includes self-reports (S56), so every aggregate that used to describe
    # "the evidence" must say which rows demonstrated something and which merely claimed it.
    # A self-rating gets its own count instead of vanishing, so the history stays honest.
    demonstrated = _demonstrated_clause()
    self_rated = LearningEvent.event_type == SELF_REPORT_EVENT
    # Every retention endpoint is an unassisted demonstration; see KCEvidence.
    unassisted_when = case((and_(demonstrated, unassisted), when))
    rows = await session.execute(
        select(
            LearningEvent.kc_id,
            func.count(distinct(case((demonstrated, attempt_key)))),
            func.count(distinct(case((demonstrated, item)))),
            func.count(distinct(case((and_(demonstrated, unassisted), item)))),
            func.count(distinct(case((and_(demonstrated, unassisted), attempt_key)))),
            func.min(unassisted_when),
            func.max(unassisted_when),
            func.count(distinct(case((self_rated, attempt_key)))),
        )
        .where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.event_type.in_(ATTEMPT_EVENTS),
            LearningEvent.kc_id.in_(kc_ids),
        )
        .group_by(LearningEvent.kc_id)
    )
    out: dict[uuid.UUID, KCEvidence] = {}
    for (
        kc_id,
        attempts,
        items,
        unassisted_items,
        unassisted_attempts,
        first_unassisted_at,
        last_unassisted_at,
        self_reported,
    ) in rows:
        if kc_id is None:
            continue
        unassisted_attempts = int(unassisted_attempts or 0)
        span = None
        if unassisted_attempts >= 2:
            span = (last_unassisted_at - first_unassisted_at).total_seconds() / _SECONDS_PER_DAY
        out[kc_id] = KCEvidence(
            kc_id=kc_id,
            attempts=int(attempts or 0),
            distinct_items=int(items or 0),
            unassisted_items=int(unassisted_items or 0),
            unassisted_attempts=unassisted_attempts,
            unassisted_span_days=span,
            first_unassisted_at=first_unassisted_at,
            last_unassisted_at=last_unassisted_at,
            self_reported_attempts=int(self_reported or 0),
        )
    for kc_id, (practised, transfer_setting) in (
        await _settings_evidence(session, learner_id, kc_ids)
    ).items():
        if kc_id in out:
            out[kc_id] = out[kc_id].model_copy(
                update={
                    "practised_settings": frozenset(practised),
                    "transfer_setting": transfer_setting,
                }
            )
    return out


async def _settings_evidence(
    session: AsyncSession, learner_id: uuid.UUID, kc_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[set[str], str | None]]:
    """Per component: the settings its attempts were set in, and where transfer was shown.

    Transfer is a claim about *earlier* attempts: an answer counts only if no attempt before it
    used its setting, and at least one attempt came first. So each attempt is compared with the
    first time its setting appeared for the component and with the component's first attempt —
    window functions over the events — and the database returns one row per (component,
    setting), at most a dozen per component however long the history. This runs on every
    graded answer (via the due checks), so it must not grow with a learner's lifetime.
    """
    when = observed_when()
    # Compared as text, as `find_item_for_kc` does: a malformed legacy id must not make every
    # evidence read fail, and a deleted item simply finds no row — which is abstract.
    setting = func.coalesce(Item.setting, transfer.ABSTRACT)
    success = and_(
        _demonstrated_clause(),
        unassisted_clause(),
        LearningEvent.payload["correct"].astext == "true",
    )
    attempts = (
        select(
            LearningEvent.kc_id.label("kc_id"),
            setting.label("setting"),
            when.label("at"),
            success.label("success"),
            func.min(when).over(partition_by=[LearningEvent.kc_id, setting]).label("setting_first"),
            func.min(when).over(partition_by=LearningEvent.kc_id).label("kc_first"),
        )
        .select_from(LearningEvent)
        .outerjoin(Item, cast(Item.id, String) == LearningEvent.payload["item_id"].astext)
        .where(
            LearningEvent.learner_id == learner_id,
            LearningEvent.event_type.in_(ATTEMPT_EVENTS),
            LearningEvent.kc_id.in_(kc_ids),
        )
        .subquery()
    )
    shown_at = func.min(
        case(
            (
                and_(
                    attempts.c.success,
                    attempts.c.at == attempts.c.setting_first,
                    attempts.c.at > attempts.c.kc_first,
                ),
                attempts.c.at,
            )
        )
    )
    rows = await session.execute(
        select(attempts.c.kc_id, attempts.c.setting, shown_at).group_by(
            attempts.c.kc_id, attempts.c.setting
        )
    )
    found: dict[uuid.UUID, tuple[set[str], str | None]] = {}
    earliest: dict[uuid.UUID, datetime] = {}
    for kc_id, name, at in rows:
        if kc_id is None:
            continue
        practised, shown = found.get(kc_id, (set(), None))
        practised.add(name)
        if at is not None and (kc_id not in earliest or at < earliest[kc_id]):
            earliest[kc_id] = at
            shown = name
        found[kc_id] = (practised, shown)
    return found


class TransferCheck(BaseModel):
    """A component due a check that it applies in a setting it was never practised in (S14)."""

    kc_id: uuid.UUID
    due_at: datetime
    ability: float
    uncertainty: float
    # The setting the check should be asked in — the next one never practised. Carried so the
    # queue that found it does not read the component's evidence again to resolve its item.
    setting: str


async def due_transfer_checks(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    kc_ids: Collection[uuid.UUID] | None = None,
    now: datetime | None = None,
    limit: int | None = None,
) -> list[TransferCheck]:
    """Components owed a transfer check, soonest first (S14).

    Due when retention is shown, transfer is not, some catalogue setting is still unpractised,
    and at least ``retention_min_days`` have passed since the component's latest judged answer
    — so it does not follow straight on from other practice, and a failed check waits before
    the next. Derived, never stored, like retention checks.

    Candidates come from the milestones — retention shown, transfer not — and are due
    ``retention_min_days`` after the latest judged answer (``last_seen_at``, which only a judged
    answer moves). Evidence is read for the soonest ``limit`` of them (``due_reviews_limit`` by
    default) to confirm a setting is still unpractised; the rest stay due and surface as the
    queue drains (S62).
    """
    now_aware = now or datetime.now(UTC)
    states = await _marked_states(session, learner_id, kc_ids, now=now_aware)
    return await _transfer_due(session, learner_id, states, now=now_aware, limit=limit)


async def _transfer_due(
    session: AsyncSession,
    learner_id: uuid.UUID,
    states: Sequence[LearnerKCState],
    *,
    now: datetime,
    limit: int | None = None,
) -> list[TransferCheck]:
    """The transfer checks ``states`` owe at ``now``; one evidence read for the capped few."""
    settings = get_settings()
    now_naive = naive_utc(now)
    min_days = settings.retention_min_days
    cap = limit if limit is not None else settings.due_reviews_limit
    candidates: list[tuple[datetime, LearnerKCState]] = []
    for state in states:
        if (
            state.retention_shown_at is None
            or state.setting_transfer_at is not None
            or state.last_seen_at is None
        ):
            continue
        when = naive_utc(state.last_seen_at) + timedelta(days=min_days)
        if when <= now_naive:
            candidates.append((when, state))
    if candidates:
        # A setting is a property of a written question. A task done again is asked for
        # somewhere new by its own retention check (W8), which nothing can verify.
        done = set(
            await session.scalars(
                select(KC.id).where(
                    KC.id.in_([s.kc_id for _, s in candidates]), KC.evidence != Modality.WRITTEN
                )
            )
        )
        candidates = [c for c in candidates if c[1].kc_id not in done]
    candidates.sort(key=lambda c: c[0])
    candidates = candidates[:cap]
    evidence = await kc_evidence(session, learner_id, [s.kc_id for _, s in candidates])
    due: list[TransferCheck] = []
    for when, state in candidates:
        found = evidence.get(state.kc_id)
        setting = transfer.next_setting(found.practised_settings) if found is not None else None
        if found is None or found.transfer_shown or setting is None:
            continue
        due.append(
            TransferCheck(
                kc_id=state.kc_id,
                due_at=when.replace(tzinfo=UTC),
                ability=state.ability,
                uncertainty=state.uncertainty,
                setting=setting,
            )
        )
    return due


async def due_checks(
    session: AsyncSession,
    learner_id: uuid.UUID,
    *,
    kc_ids: Collection[uuid.UUID] | None = None,
    now: datetime | None = None,
) -> tuple[list[RetentionCheck], list[TransferCheck]]:
    """Retention and transfer checks from one read of the learner's states (S62).

    What the review queue and plan revision both need; asked separately, each read every state.
    """
    now_aware = now or datetime.now(UTC)
    states = await _marked_states(session, learner_id, kc_ids, now=now_aware)
    return (
        _retention_due(states, now=now_aware),
        await _transfer_due(session, learner_id, states, now=now_aware),
    )


async def mark_unmarked(session: AsyncSession) -> int:
    """Fill the evidence milestones of every unmarked state, committing per learner (S62).

    Run by the deploy after migrations (``poe db-upgrade``, the compose migrate service). A due
    read also fills missing milestones, but a GET never commits, so a learner left to it would
    pay a full-history evidence read on every queue load. Returns how many states it marked;
    a second run marks nothing.
    """
    learners = (
        await session.scalars(
            select(LearnerKCState.learner_id)
            .where(LearnerKCState.evidence_marked_at.is_(None))
            .distinct()
        )
    ).all()
    marked = 0
    for learner_id in learners:
        states = (
            await session.scalars(
                select(LearnerKCState).where(
                    LearnerKCState.learner_id == learner_id,
                    LearnerKCState.evidence_marked_at.is_(None),
                )
            )
        ).all()
        stakes = await stakes_by_kc(session, learner_id, [s.kc_id for s in states])
        await _mark_evidence(session, learner_id, states, stakes, now=datetime.now(UTC))
        await session.commit()
        marked += len(states)
    return marked


def _main(argv: list[str]) -> None:
    if argv != ["mark-evidence"]:
        raise SystemExit("usage: python -m app.learning.mastery mark-evidence")

    async def run() -> int:
        from app.core.db import SessionFactory

        async with SessionFactory() as session:
            return await mark_unmarked(session)

    print(f"evidence milestones marked for {asyncio.run(run())} component states")


if __name__ == "__main__":
    _main(sys.argv[1:])
