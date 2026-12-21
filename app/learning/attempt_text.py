"""An answer and why it fell short, in words a learner can read (W10).

Notes and the understanding web both show past answers. What is shown is what is stored: the
learner's own words exactly, and a cause only where a grader gave one.

Pure: no database.
"""

from collections.abc import Mapping

from app.learning.diagnosis import FailureKind

CAUSE_UNKNOWN = "not recorded, because this kind of question only shows right or wrong"

CAUSES: Mapping[FailureKind, str] = {
    FailureKind.NOTATION: "notation (the idea was right, the symbol or name wasn't)",
    FailureKind.PROCEDURAL: "procedural (the right method, but a step went wrong)",
    FailureKind.CARELESS: "careless (the idea and method were right, with a slip along the way)",
    FailureKind.CONCEPTUAL: "conceptual (the idea itself needs another look)",
    FailureKind.PREREQUISITE: "something earlier it builds on",
}


def answer_text(response: object, answer_key: object = None) -> str | None:
    """What the learner answered, exactly, or ``None`` where there are no words to show."""
    if not isinstance(response, Mapping):
        return None
    text = response.get("text")
    if isinstance(text, str):
        return text.strip() or None
    blanks = response.get("blanks")
    if isinstance(blanks, list):
        return ", ".join(str(b).strip() for b in blanks if str(b).strip()) or None
    chosen = response.get("choice")
    choices = answer_key.get("choices") if isinstance(answer_key, Mapping) else None
    if isinstance(chosen, int) and isinstance(choices, list) and 0 <= chosen < len(choices):
        return str(choices[chosen])
    return None


def failure_kind(diagnosis: object) -> FailureKind | None:
    """The kind a stored diagnosis names, or ``None`` without one this code knows."""
    if not isinstance(diagnosis, Mapping):
        return None
    try:
        return FailureKind(str(diagnosis.get("kind")))
    except ValueError:
        return None


def cause_text(diagnosis: object) -> str | None:
    """Why the answer fell short, or ``None`` where nothing named a specific failure."""
    kind = failure_kind(diagnosis)
    if kind is None or kind not in CAUSES:
        return None
    if kind is FailureKind.PREREQUISITE and isinstance(diagnosis, Mapping):
        named = str(diagnosis.get("prerequisite", "")).strip()
        return f"{CAUSES[kind]}, {named}" if named else CAUSES[kind]
    return CAUSES[kind]


def quoted(diagnosis: object) -> str | None:
    """The learner's words the grader pointed at, only if they really wrote them (S09)."""
    if not isinstance(diagnosis, Mapping) or diagnosis.get("evidence_verbatim") is not True:
        return None
    return str(diagnosis.get("evidence", "")).strip() or None
