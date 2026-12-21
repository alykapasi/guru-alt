"""Request/response schemas for the learner profile."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.learning.claims import CLAIM_TEXT_MAX_CHARS, ClaimDimension
from app.learning.posterior import Band, Dirichlet, band, from_json


class BeliefRead(BaseModel):
    """One belief behind a dimension (W4): where it sits and how sure Guru is of it. ``mean``
    is a share per category for a categorical belief."""

    mean: float | dict[str, float]
    uncertainty: float
    band: Band


class DimensionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    kind: str
    source: str
    value: Any
    uncertainty: float
    updated_at: datetime
    # What this dimension is, in the learner's words, and what was actually observed to
    # produce it (S44). Filled from the catalog rather than the row — see
    # ``app.learning.profile_estimators.describe``. Without these a client has only the key,
    # and a title-cased key states a finding the measurement does not support.
    label: str = ""
    observation: str = ""
    # Estimated from what the learner typed, and not updated while memory is paused (O07).
    paused: bool = False
    # How sure Guru is (W4): "fairly sure" once the beliefs behind it have settled, "still
    # working out" before, when the planner uses its plain defaults instead.
    band: Band = "still working out"
    # The evidence behind it, belief by belief. Empty on a row not recomputed since W4.
    beliefs: dict[str, BeliefRead] = Field(default_factory=dict)


def to_read(dimension: Any, *, memory_paused: bool = False) -> DimensionRead:
    """One stored dimension, described. Import-local to avoid a schema->learning import at
    module scope; the catalog is the single source of truth for what a key means."""
    from app.learning.profile_estimators import describe, reads_messages

    read = DimensionRead.model_validate(dimension)
    read.label, read.observation = describe(read.key)
    read.paused = memory_paused and reads_messages(read.key)
    read.band = band(read.uncertainty)
    raw = getattr(dimension, "belief", None)
    for name, stored in (raw or {}).items():
        belief = from_json(stored)
        if belief is None:
            continue
        mean = (
            {k: round(v, 3) for k, v in belief.means.items()}
            if isinstance(belief, Dirichlet)
            else round(belief.mean, 3)
        )
        read.beliefs[name] = BeliefRead(
            mean=mean, uncertainty=round(belief.uncertainty, 3), band=band(belief.uncertainty)
        )
    return read


class ProfileSnapshotRead(BaseModel):
    dimensions: list[DimensionRead]


# --- Stated claims (W4) --------------------------------------------------------------


class ChoiceStatement(BaseModel):
    """Picked from a list: formats that help, or one of ``claims.STEERING_CHOICES``."""

    kind: Literal["choice"]
    dimension: ClaimDimension
    options: list[str] = Field(min_length=1, max_length=10)


class ScaleStatement(BaseModel):
    """A position on a scale from 0 to 1: how much a format helps, or how much Guru should
    lead. A format scale names its format in ``target``."""

    kind: Literal["scale"]
    dimension: ClaimDimension
    target: str | None = None
    value: float = Field(ge=0.0, le=1.0)


class RankingStatement(BaseModel):
    """Formats ordered from most to least helpful."""

    kind: Literal["ranking"]
    order: list[str] = Field(min_length=1, max_length=10)


class TextStatement(BaseModel):
    """In the learner's own words. Only the claims found in it are kept."""

    kind: Literal["text"]
    text: str = Field(min_length=1, max_length=CLAIM_TEXT_MAX_CHARS)


Statement = Annotated[
    ChoiceStatement | ScaleStatement | RankingStatement | TextStatement,
    Field(discriminator="kind"),
]


class ClaimRead(BaseModel):
    dimension: ClaimDimension
    target: str | None
    mean: float
    via: str


class StatedClaimsRead(BaseModel):
    """What was recorded. Empty when free text said nothing a belief covers."""

    claims: list[ClaimRead]
