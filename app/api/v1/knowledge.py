"""Knowledge-graph CRUD endpoints.

Every route requires an authenticated learner (the stub seam) even though the graph is
global content — this establishes the auth threading from day one.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from app.api.deps import (
    ConceptLinkJudgeEnqueuerDep,
    CurrentLearner,
    IngestionEnqueuerDep,
    LLMClientDep,
    RetagEnqueuerDep,
    SessionDep,
    SourcingEnqueuerDep,
)
from app.learning import prerequisites
from app.learning.lesson_plan import Edge, topo_sort
from app.learning.mastery_policy import Stakes
from app.learning.sourcing import SearchState
from app.models.knowledge import Subject
from app.models.publication import CurriculumProposal
from app.schemas.knowledge import (
    GroundingRead,
    KCCreate,
    KCDetail,
    KCRead,
    KCSourceRead,
    MapKCRead,
    MapTopicRead,
    PrerequisiteCreate,
    PrerequisiteRead,
    SourceSettingsUpdate,
    StakesRead,
    StakesUpdate,
    SubjectCreate,
    SubjectMapRead,
    SubjectRead,
    TopicCreate,
    TopicRead,
)
from app.services import branches as branches_svc
from app.services import concept_links as concept_links_svc
from app.services import ingestion as ingestion_svc
from app.services import knowledge as svc
from app.services import sourcing as sourcing_svc
from app.services import stakes as stakes_svc

router = APIRouter(tags=["knowledge"])


class SubjectCommitRequest(BaseModel):
    """Request to commit a subject with its topics and KCs."""

    subject_name: str
    subject_description: str | None = None
    topics: list[dict]
    source_ids: list[uuid.UUID] | None = None
    # Teach only from ``source_ids`` (W6): the map is kept, and nothing else is drawn on.
    sources_only: bool = False
    # Required, not optional (S25b D4). It names the server's own record of the generation this
    # graph came from, which is where `private_source_derived` is read from — and an *optional*
    # id is one a client can leave out, which is the same hole the record was built to close.
    proposal_id: uuid.UUID


@asynccontextmanager
async def _conflict_409(session: SessionDep) -> AsyncIterator[None]:
    """Translate constraint violations into a 409 (and roll the session back)."""
    try:
        yield
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="resource already exists"
        ) from exc


async def _visible_subject(session, subject_id: uuid.UUID, learner) -> Subject:
    """The subject, if this learner may see it at all (S25).

    A subject owned by somebody else answers 404 rather than 403, and the difference is the
    point: 403 would confirm that a subject with that id exists, which is exactly what a
    learner must not be able to learn about another learner's private curriculum. Absent and
    not-yours are deliberately indistinguishable.
    """
    return await svc.require_visible_subject(session, subject_id, learner.id)


def _require_writable(subject: Subject, learner) -> None:
    """Raise unless this learner may change ``subject``'s graph.

    **Only ever called on a subject the caller can already see**, which is what leaves exactly
    one failing case here: a curated subject, which openly exists and is read-only through this
    API. Saying so plainly is useful and gives nothing away.

    Another learner's subject never reaches this — visibility rejected it as a 404 first, and
    that ordering is the design rather than an accident. An earlier version also handled it
    here, as a 404 for symmetry, and mutation testing showed the branch was unreachable: dead
    authorisation code, which is worse than none, because it reads as a protection that is
    never exercised and nothing would notice if it stopped working.
    """
    if not svc.is_writable_by(subject, learner.id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "curated subjects are read-only; create your own subject to change its graph",
        )


async def _writable_subject_of_topic(session, topic_id: uuid.UUID, learner) -> Subject:
    subject, _ = await svc.require_visible_topic(session, topic_id, learner.id)
    _require_writable(subject, learner)
    return subject


async def _writable_subject_of_kc(session, kc_id: uuid.UUID, learner, *, missing: str) -> Subject:
    # ``missing`` survives because the two ends of an edge answer differently: "kc not found"
    # for the dependent, "prerequisite kc not found" for the prerequisite.
    try:
        subject, _ = await svc.require_visible_kc(session, kc_id, learner.id)
    except svc.NotVisible as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, missing) from exc
    _require_writable(subject, learner)
    return subject


# --- Subjects ---------------------------------------------------------------


@router.post("/subjects", response_model=SubjectRead, status_code=status.HTTP_201_CREATED)
async def create_subject(data: SubjectCreate, session: SessionDep, learner: CurrentLearner):
    """A subject created through this route belongs to its creator (S25). Curated subjects
    carry no owner and are not created here — nothing a learner can reach makes one."""
    async with _conflict_409(session):
        return await svc.create_subject(session, data, owner_learner_id=learner.id)


@router.post("/subjects/commit", response_model=SubjectRead, status_code=status.HTTP_201_CREATED)
async def commit_subject(
    request: SubjectCommitRequest,
    session: SessionDep,
    learner: CurrentLearner,
    retag: RetagEnqueuerDep,
    judge: ConceptLinkJudgeEnqueuerDep,
    enqueue: IngestionEnqueuerDep,
    find_sources: SourcingEnqueuerDep,
):
    """Commit a subject with its full topic/KC graph in one atomic transaction.

    Returns 409 if a subject with this name already exists (case-insensitive).
    """
    record = await session.get(CurriculumProposal, request.proposal_id)
    if record is None or record.learner_id != learner.id:
        # One answer for "no such proposal" and "somebody else's", as everywhere else on this
        # boundary: a caller able to tell them apart could probe for other learners' activity.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such proposal")

    if await svc.subject_name_exists(session, request.subject_name, owner_learner_id=learner.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="subject with this name already exists",
        )

    async with _conflict_409(session):
        result = await svc.create_subject_with_graph(
            session,
            subject_name=request.subject_name,
            subject_description=request.subject_description,
            topics_data=request.topics,
            source_ids=request.source_ids,
            learner_id=learner.id,
            # From what the server observed, never from the body: the row remembers whether
            # the generation read this learner's uploads, and moving sources in is grounding
            # on its own.
            private_source_derived=record.grounded_in_sources or bool(request.source_ids),
            stakes=record.stakes,
            goal=record.goal,
            left_out=record.left_out,
            sources_only=request.sources_only and bool(request.source_ids),
        )
    # Moving a source between subjects invalidated its chunk KC tags, which the call above
    # already deleted. Rebuilding them is a model call per chunk, so it happens in the
    # background rather than holding this request open; until it lands the source simply has
    # no tags, which is the honest state, not a wrong one.
    for source_id in result.reassigned_source_ids:
        await ingestion_svc.dispatch(retag, source_id)
    # Text duplicates the move stranded re-ingest from their own files (S77).
    for source_id in result.released_source_ids:
        await ingestion_svc.dispatch(enqueue, source_id)
    # A new subject can share concepts with the learner's others and the library. Judging a
    # pair is a model call each, so it runs in the background — best-effort, like the retag
    # dispatch above: the subject is already committed, so a queue failure here must not fail
    # the caller. A lost enqueue only delays suggestions until the learner's next commit (S24).
    await concept_links_svc.dispatch_judge(judge, learner.id)
    if not result.subject.sources_only:
        for topic in await svc.list_topics(session, result.subject.id):
            await sourcing_svc.request(session, find_sources, topic.id)
    # Each request above committed, which expired the row the response is built from.
    await session.refresh(result.subject)
    return result.subject


def _stakes_read(found: stakes_svc.SubjectStakes) -> StakesRead:
    return StakesRead(
        level=found.level,
        source=found.source,
        locked=found.locked,
        options=[Stakes.SAFETY] if found.locked else list(Stakes),
        line=found.line,
    )


@router.get("/subjects/{subject_id}/stakes", response_model=StakesRead)
async def get_stakes(subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    """How strict Guru is about mastery here, and why (W5)."""
    subject = await _visible_subject(session, subject_id, learner)
    return _stakes_read(await stakes_svc.read(session, learner.id, subject))


@router.put("/subjects/{subject_id}/stakes", response_model=StakesRead)
async def set_stakes(
    subject_id: uuid.UUID, data: StakesUpdate, session: SessionDep, learner: CurrentLearner
):
    """Choose a level for yourself, curated subjects included; ``null`` clears the choice. A
    safety-relevant subject cannot be set lower."""
    subject = await _visible_subject(session, subject_id, learner)
    try:
        return _stakes_read(await stakes_svc.choose(session, learner.id, subject, data.level))
    except stakes_svc.StakesFloor as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {
                "code": "stakes_floor",
                "message": "This subject is safety-relevant, so its level cannot be lowered.",
            },
        ) from exc


class KCCoverageRead(BaseModel):
    kc_id: uuid.UUID
    slug: str
    name: str
    chunk_count: int


class SacrificedEdgeRead(BaseModel):
    prereq_kc_id: uuid.UUID
    prereq_slug: str
    prereq_name: str
    kc_id: uuid.UUID
    kc_slug: str
    kc_name: str


@router.get(
    "/subjects/{subject_id}/prerequisite-conflicts",
    response_model=list[SacrificedEdgeRead],
)
async def subject_prerequisite_conflicts(
    subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner
):
    """Prerequisites this subject declares that its lesson plans cannot honour (S23).

    A cycle means two components each claim to come before the other. Planning resolves it by
    dropping whichever edge closes the ring, so a plan is still produced — but one component
    is then scheduled before something it was declared to depend on, and until now that showed
    up only in a log line. An empty list is the ordinary answer and means the stored graph
    justifies the order the learner is taught in.
    """
    await _visible_subject(session, subject_id, learner)
    return await svc.sacrificed_prerequisites(session, subject_id)


class ForeignPrerequisiteRead(BaseModel):
    """A prerequisite this subject declares on a component another subject owns (S24)."""

    prereq_kc_id: uuid.UUID
    prereq_name: str
    prereq_subject_id: uuid.UUID
    prereq_subject_name: str
    kc_id: uuid.UUID
    kc_name: str
    met_elsewhere: bool


@router.get(
    "/subjects/{subject_id}/cross-subject-prerequisites",
    response_model=list[ForeignPrerequisiteRead],
)
async def subject_cross_subject_prerequisites(
    subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner
):
    """Prerequisites of this subject that live in another subject (S24).

    A lesson plan sequences one subject's components, so a prerequisite outside it has no step
    that could teach it and planning drops the edge. That is a real weakening of the ordering
    and it used to be invisible — worse than invisible, since carrying the foreign component
    into the sort raised `TypeError` and no plan was produced at all.

    `met_elsewhere` says whether this learner has any presentation of that concept in their
    history. Deliberately not "has mastered it": two components share a concept on the evidence
    of their names, and treating that as transferred mastery would stop the product teaching
    something the learner has never seen.

    An empty list is the ordinary answer.
    """
    await _visible_subject(session, subject_id, learner)
    return await svc.cross_subject_prerequisites(session, subject_id, learner_id=learner.id)


@router.delete("/kcs/{kc_id}/prerequisites/{prereq_kc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_prerequisite(
    kc_id: uuid.UUID,
    prereq_kc_id: uuid.UUID,
    session: SessionDep,
    learner: CurrentLearner,
):
    """Remove one prerequisite edge — the repair path for a graph a plan could not honour.

    The conflict endpoint above reports which edges a plan had to sacrifice and deliberately
    changes nothing, because a cycle means two components each claim to come first and which
    claim is wrong is not something the graph knows. This is how a person acts on that report.

    404 only when the edge does not exist *and* neither does the KC — deleting an edge that is
    already gone succeeds, so a retried request behaves like the one that got through. Only the
    subject's owner may do it: editing the graph is editing the curriculum (S25).
    """
    await _writable_subject_of_kc(session, kc_id, learner, missing="kc not found")
    await svc.remove_prerequisite(session, kc_id=kc_id, prereq_kc_id=prereq_kc_id)


@router.get("/subjects/{subject_id}/coverage", response_model=list[KCCoverageRead])
async def subject_coverage(subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    """Which KCs in this subject the learner's own library actually covers.

    A zero here means the KC can only be taught from the model's own knowledge, with no
    citable passage behind it — which is the more actionable half of the answer.
    """
    await _visible_subject(session, subject_id, learner)
    return await svc.kc_coverage(session, learner_id=learner.id, subject_id=subject_id)


@router.get("/subjects", response_model=list[SubjectRead])
async def list_subjects(session: SessionDep, learner: CurrentLearner):
    """Curated subjects and this learner's own — not everybody's (S25)."""
    return await svc.list_subjects(session, learner_id=learner.id)


@router.get("/subjects/{subject_id}", response_model=SubjectRead)
async def get_subject(subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    return await _visible_subject(session, subject_id, learner)


@router.patch("/subjects/{subject_id}/source-settings", response_model=SubjectRead)
async def update_source_settings(
    subject_id: uuid.UUID, data: SourceSettingsUpdate, session: SessionDep, learner: CurrentLearner
):
    """Change what this subject may draw on (S26). Owner only; curated subjects keep the
    defaults, so the same 403 as any other change to the shared library."""
    subject = await _visible_subject(session, subject_id, learner)
    _require_writable(subject, learner)
    if data.include_untagged_sources is not None:
        subject.include_untagged_sources = data.include_untagged_sources
    if data.sources_only is not None:
        subject.sources_only = data.sources_only
    await session.commit()
    await session.refresh(subject)
    return subject


# --- The map (W6) ------------------------------------------------------------


def _grounding_read(found: sourcing_svc.Backing) -> GroundingRead:
    return GroundingRead(
        state=found.state,
        sources=[KCSourceRead.model_validate(s) for s in found.sources],
        uploads=found.uploads,
        contested=found.contested,
    )


async def _map_read(session, subject: Subject, learner) -> SubjectMapRead:
    topics = await svc.list_topics(session, subject.id)
    found = {kc.id: kc for kc in await svc.list_kcs_for_subject(session, subject.id)}
    # In the order they are taught, as the plan has it, not by name.
    kept, _ = prerequisites.acyclic(
        [(e.prereq_kc_id, e.kc_id) for e in await svc.list_edges_for_subject(session, subject.id)]
    )
    order = topo_sort(found, [Edge(a, b) for a, b in kept], {id_: i for i, id_ in enumerate(found)})
    kcs = [found[id_] for id_ in order]
    backing = await sourcing_svc.backing(session, learner.id, [kc.id for kc in kcs])
    return SubjectMapRead(
        subject_id=subject.id,
        left_out=subject.left_out,
        grounding_tracked=subject.grounding_tracked,
        editable=svc.is_writable_by(subject, learner.id),
        topics=[
            MapTopicRead(
                id=topic.id,
                name=topic.name,
                description=topic.description,
                mapped=topic.mapped,
                sourcing=SearchState(topic.sourcing) if topic.sourcing else None,
                kcs=[
                    MapKCRead(
                        id=kc.id,
                        name=kc.name,
                        description=kc.description,
                        grounding=_grounding_read(backing[kc.id]),
                    )
                    for kc in kcs
                    if kc.topic_id == topic.id
                ],
            )
            for topic in topics
        ],
    )


@router.get("/subjects/{subject_id}/map", response_model=SubjectMapRead)
async def subject_map(subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    """Every branch, mapped or not, and what stands behind each component."""
    subject = await _visible_subject(session, subject_id, learner)
    return await _map_read(session, subject, learner)


@router.post("/topics/{topic_id}/expand", response_model=SubjectMapRead)
async def expand_topic(
    topic_id: uuid.UUID,
    session: SessionDep,
    learner: CurrentLearner,
    llm: LLMClientDep,
    find_sources: SourcingEnqueuerDep,
):
    """Map one branch and start looking for its sources. Asking again changes nothing."""
    subject = await _writable_subject_of_topic(session, topic_id, learner)
    _, topic = await svc.require_visible_topic(session, topic_id, learner.id)
    if not topic.mapped:
        try:
            await branches_svc.expand(session, llm, topic_id)
        except branches_svc.AlreadyMapping as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "this branch is being mapped already"
            ) from exc
        except branches_svc.BranchFailed as exc:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, "couldn't map this branch; please try again"
            ) from exc
        if not subject.sources_only:
            await sourcing_svc.request(session, find_sources, topic_id)
    await session.refresh(subject)
    return await _map_read(session, subject, learner)


@router.post("/topics/{topic_id}/sources", response_model=SubjectMapRead)
async def search_topic_sources(
    topic_id: uuid.UUID,
    session: SessionDep,
    learner: CurrentLearner,
    find_sources: SourcingEnqueuerDep,
):
    """Look for sources again, for instance after changing how far to search."""
    subject = await _writable_subject_of_topic(session, topic_id, learner)
    _, topic = await svc.require_visible_topic(session, topic_id, learner.id)
    if not topic.mapped:
        raise HTTPException(status.HTTP_409_CONFLICT, "this branch is not mapped yet")
    await sourcing_svc.request(session, find_sources, topic_id)
    await session.refresh(subject)
    return await _map_read(session, subject, learner)


# --- Topics -----------------------------------------------------------------


@router.post(
    "/subjects/{subject_id}/topics",
    response_model=TopicRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_topic(
    subject_id: uuid.UUID, data: TopicCreate, session: SessionDep, learner: CurrentLearner
):
    _require_writable(await _visible_subject(session, subject_id, learner), learner)
    async with _conflict_409(session):
        return await svc.create_topic(session, subject_id, data)


@router.get("/subjects/{subject_id}/topics", response_model=list[TopicRead])
async def list_topics(subject_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    await _visible_subject(session, subject_id, learner)
    return await svc.list_topics(session, subject_id)


# --- KCs --------------------------------------------------------------------


@router.post("/topics/{topic_id}/kcs", response_model=KCRead, status_code=status.HTTP_201_CREATED)
async def create_kc(
    topic_id: uuid.UUID, data: KCCreate, session: SessionDep, learner: CurrentLearner
):
    await _writable_subject_of_topic(session, topic_id, learner)
    async with _conflict_409(session):
        return await svc.create_kc(session, topic_id, data)


@router.get("/topics/{topic_id}/kcs", response_model=list[KCRead])
async def list_kcs(topic_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    await svc.require_visible_topic(session, topic_id, learner.id)
    return await svc.list_kcs(session, topic_id)


@router.get("/kcs/{kc_id}", response_model=KCDetail)
async def get_kc(kc_id: uuid.UUID, session: SessionDep, learner: CurrentLearner):
    _, kc = await svc.require_visible_kc(session, kc_id, learner.id)
    edges = await svc.list_prerequisites(session, kc_id)
    return KCDetail(
        id=kc.id,
        topic_id=kc.topic_id,
        slug=kc.slug,
        name=kc.name,
        description=kc.description,
        prerequisites=[PrerequisiteRead.model_validate(e) for e in edges],
        grounding=_grounding_read(
            (await sourcing_svc.backing(session, learner.id, [kc.id]))[kc.id]
        ),
    )


# --- Prerequisite edges -----------------------------------------------------


@router.post(
    "/kcs/{kc_id}/prerequisites",
    response_model=PrerequisiteRead,
    status_code=status.HTTP_201_CREATED,
)
async def add_prerequisite(
    kc_id: uuid.UUID,
    data: PrerequisiteCreate,
    session: SessionDep,
    learner: CurrentLearner,
):
    if kc_id == data.prereq_kc_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "a KC cannot be its own prerequisite")
    # Both ends are checked, not just the dependent. An edge constrains the order both
    # components are taught in, so writing one into a subject the caller does not own is a
    # change to somebody else's curriculum however this end is addressed (S25). The
    # prerequisite may legitimately live in another of the caller's subjects — that is S24's
    # cross-subject edge, and it is theirs to create.
    await _writable_subject_of_kc(session, kc_id, learner, missing="kc not found")
    await _writable_subject_of_kc(
        session, data.prereq_kc_id, learner, missing="prerequisite kc not found"
    )
    # 409 rather than the 400 a self-prerequisite gets, and the difference is real: a
    # self-loop is wrong in isolation, while this edge is only wrong against the graph that
    # happens to be stored. The check lives in the service, under the edge lock, so two
    # requests cannot each pass it against a graph missing the other's edge (S23).
    try:
        async with _conflict_409(session):
            return await svc.add_prerequisite(session, kc_id, data.prereq_kc_id, data.weight)
    except svc.WouldCreateCycle as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "that prerequisite would create a cycle: the proposed prerequisite already "
            "depends on this knowledge component",
        ) from exc
