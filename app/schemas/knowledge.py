"""Request/response schemas for the knowledge graph."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.learning.mastery_policy import Stakes
from app.learning.modality import Modality, judged
from app.learning.sourcing import Grounding, SearchState, SourceTier

Slug = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9-]*$")


class SubjectCreate(BaseModel):
    slug: str = Slug
    name: str = Field(min_length=1)
    description: str | None = None


class SubjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    description: str | None
    # NULL means curated (S25). Safe to expose: a learner is only ever shown their own subjects
    # and curated ones, so the only non-NULL value that can reach them is their own id, which
    # they already have. It lets the app offer sharing on a subject that is theirs and not on
    # the shared library, instead of offering it everywhere and letting the API refuse.
    owner_learner_id: uuid.UUID | None = None
    # Exposed so the app can say *why* sharing is unavailable rather than offering an action
    # that answers 422 (S25b D4). It is not what enforces anything — the API refuses the
    # request whatever the browser renders — it is what keeps a learner from being shown a
    # door that refuses them. Same reasoning as `is_admin` on `LearnerRead`.
    private_source_derived: bool = False
    # The owner's source switches (S26); curated subjects always carry the defaults.
    include_untagged_sources: bool = False
    sources_only: bool = False
    # What the map deliberately leaves out (W6), in one sentence.
    left_out: str | None = None


class StakesRead(BaseModel):
    """How strict Guru is about mastery in this subject, for this learner (W5)."""

    level: Stakes
    source: Literal["chosen", "inferred", "default"]
    locked: bool
    options: list[Stakes]
    line: str
    """One line to confirm the level with the learner."""


class StakesUpdate(BaseModel):
    level: Stakes | None
    """``null`` goes back to the subject's own level."""


class SourceSettingsUpdate(BaseModel):
    """A partial change to a subject's source switches; a field left out stays as it is."""

    include_untagged_sources: bool | None = None
    sources_only: bool | None = None


class TopicCreate(BaseModel):
    slug: str = Slug
    name: str = Field(min_length=1)
    description: str | None = None


class TopicRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subject_id: uuid.UUID
    slug: str
    name: str
    description: str | None


class KCCreate(BaseModel):
    slug: str = Slug
    name: str = Field(min_length=1)
    description: str | None = None


class KCRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    topic_id: uuid.UUID
    slug: str
    name: str
    description: str | None
    # What can show it (W8). ``judged`` is false where Guru has no way to check that yet.
    evidence: Modality = Modality.WRITTEN
    criteria: list[str] | None = None

    @computed_field
    @property
    def judged(self) -> bool:
        return judged(self.evidence)


class PrerequisiteCreate(BaseModel):
    """Declare that ``prereq_kc_id`` is a prerequisite of the KC in the path."""

    prereq_kc_id: uuid.UUID
    weight: float = Field(default=1.0, gt=0.0)


class PrerequisiteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    prereq_kc_id: uuid.UUID
    kc_id: uuid.UUID
    weight: float


class KCSourceRead(BaseModel):
    """A page found for a component (W6)."""

    model_config = ConfigDict(from_attributes=True)

    url: str
    title: str
    site: str
    tier: SourceTier


class GroundingRead(BaseModel):
    """What stands behind a component (W6), for the learner asking."""

    state: Grounding
    sources: list[KCSourceRead]
    # Passages of the learner's own material about it.
    uploads: int
    # What good sources disagree about here, naming the positions.
    contested: str | None


class KCDetail(KCRead):
    """A KC plus its inbound prerequisite edges and what stands behind it."""

    prerequisites: list[PrerequisiteRead] = []
    grounding: GroundingRead | None = None


class MapKCRead(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    grounding: GroundingRead


class MapTopicRead(BaseModel):
    """One branch. Not ``mapped`` means it has a scope and no components yet."""

    id: uuid.UUID
    name: str
    description: str | None
    mapped: bool
    # The search for its sources: null when none was asked for, "off" when search is not set up.
    sourcing: SearchState | None
    kcs: list[MapKCRead]


class SubjectMapRead(BaseModel):
    subject_id: uuid.UUID
    left_out: str | None
    # Whether a component with no source is kept from being called mastered here.
    grounding_tracked: bool
    editable: bool
    topics: list[MapTopicRead]
