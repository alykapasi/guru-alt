"""What a component can be judged from (W8): a written answer, or something the learner does.

Explaining how to poach an egg is not poaching one, so a component says what evidence can show
it. Only an answer in that form is evidence of ability; a written description of a skill is the
learner's own account and moves nothing. A form Guru has no grader for is taught and never
certified.

Pure: no database, settings or model calls.
"""

from enum import StrEnum


class Modality(StrEnum):
    WRITTEN = "written"
    """Shown by explaining, answering or solving. The default, and every component before W8."""
    PHOTO = "photo"
    """The finished result shows in a still picture."""
    AUDIO = "audio"
    VIDEO = "video"
    TIMED = "timed"


QUALITY: dict[Modality, float] = {Modality.WRITTEN: 1.0, Modality.PHOTO: 0.5}
"""How far each form's grader is trusted, 0 to 1, and so how much its answers count. A form
missing here has no grader. Photo's starts low because nobody has measured it: raise it only
from how often the grader agrees with labelled photos."""

SAFETY_MIN_QUALITY = 0.8
"""What the grader must reach before it may sign off a skill that could injure someone."""

MAX_CRITERIA = 5

UNSEEN: dict[Modality, str] = {
    Modality.AUDIO: "hear you do it",
    Modality.VIDEO: "watch you do it",
    Modality.TIMED: "measure how you do it",
}


def quality(modality: Modality) -> float:
    return QUALITY.get(modality, 0.0)


def judged(modality: Modality) -> bool:
    """Whether Guru has a grader for this form at all."""
    return modality in QUALITY


def parse_modality(value: object) -> Modality:
    """The form a stored or model-written value names; written when it names none."""
    try:
        return Modality(str(value).strip().lower())
    except ValueError:
        return Modality.WRITTEN


def parse_criteria(value: object) -> list[str]:
    """What an observer would check, from a model or a request: short non-empty strings."""
    if not isinstance(value, list):
        return []
    found = [entry.strip()[:200] for entry in value if isinstance(entry, str) and entry.strip()]
    return list(dict.fromkeys(found))[:MAX_CRITERIA]


def criteria_of(name: str, criteria: list[str] | None) -> list[str]:
    """What to check in an attempt at the component. A skill mapped without criteria is held to
    its own name, so its grader still has something to look for."""
    return criteria or [f"The result shows this done well: {name}"]
