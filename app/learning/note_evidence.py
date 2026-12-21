"""The parts of a note taken from the learner's own answers, and what each view shows (W10).

A mistake and an explanation are written here, by code, from the stored answer: the learner's
exact words, the recorded cause, and a pointer to the attempt. No model writes, rewrites or drops
one, so what a note says someone did is what they did.

``focus`` is the adaptive view: an idea that is solid shrinks to a line, and comes back whole if
it slips. The full view shows every atom.

Pure: no database.
"""

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from app.learning import attempt_text
from app.learning.diagnosis import FailureKind
from app.learning.note_distill import EVIDENCE_KINDS
from app.learning.rubric_grading import PASS_THRESHOLD
from app.learning.understanding import State

MIN_EXPLANATION_WORDS = 5
"""Below this a right answer is a word or a number, not an explanation."""

FOCUS_MISTAKES = 3
FOCUS_EXPLANATIONS = 1
"""The newest of each kept in focus for one idea. The full view keeps them all."""

SOLID_HEADING = "## Solid for now"


@dataclass(frozen=True)
class Answer:
    """One graded answer, as one component of it was judged."""

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    kc_id: uuid.UUID
    kc_name: str
    at: datetime
    question: str | None
    written: bool
    """An open question answered in the learner's own words."""
    response: object
    answer_key: object
    score: float
    diagnosis: object


def atoms_from(answers: Sequence[Answer]) -> list[dict]:
    """The mistakes and explanations in ``answers``, oldest first. An answer that covers several
    components gives one atom for each different reason it fell short, not one per component."""
    made: dict[tuple, tuple[Answer, str, list[Answer]]] = {}
    for answer in answers:
        kind = _kind(answer)
        if kind is None:
            continue
        cause = attempt_text.cause_text(answer.diagnosis) if kind == "mistake" else None
        key = (answer.attempt_id, kind, cause)
        made.setdefault(key, (answer, kind, []))[2].append(answer)
    return [
        {
            "id": f"{kind[0]}-{first.event_id.hex[:12]}",
            "kind": kind,
            "kc_ids": [str(a.kc_id) for a in group],
            "md": _md(first, kind, [a.kc_name for a in group]),
            "provenance": {
                "evidence": [
                    {"kind": "attempt", "id": str(a.attempt_id), "kc_id": str(a.kc_id)}
                    for a in group
                ]
            },
        }
        for first, kind, group in made.values()
    ]


def _kind(answer: Answer) -> str | None:
    words = attempt_text.answer_text(answer.response, answer.answer_key)
    if answer.score < PASS_THRESHOLD:
        # Nothing was shown either way (S09), so there is no mistake to report.
        if attempt_text.failure_kind(answer.diagnosis) is FailureKind.INCOMPLETE:
            return None
        return "mistake" if words is not None else None
    if answer.written and words is not None and len(words.split()) >= MIN_EXPLANATION_WORDS:
        return "explanation"
    return None


def _md(answer: Answer, kind: str, names: Sequence[str]) -> str:
    words = attempt_text.answer_text(answer.response, answer.answer_key) or ""
    parts = [f"**{', '.join(names)}** ({answer.at.day} {answer.at:%B %Y})"]
    if answer.question:
        parts.append(f"The question: {answer.question}")
    parts.append("\n".join(f"> {line}".rstrip() for line in words.splitlines()))
    if kind == "mistake":
        cause = attempt_text.cause_text(answer.diagnosis) or attempt_text.CAUSE_UNKNOWN
        parts.append(f"Why it fell short: {cause}.")
        quote = attempt_text.quoted(answer.diagnosis)
        if quote is not None and quote != words:
            parts.append(f"The part to look at: “{quote}”")
    return "\n\n".join(parts)


def is_evidence(atom: dict) -> bool:
    return atom.get("kind") in EVIDENCE_KINDS


def focus(atoms: Sequence[dict], states: Mapping[str, State]) -> tuple[list[dict], list[str]]:
    """What the focus view shows, and the ids of the solid components it shortened.

    An atom goes only when every component it is about is solid. One that is untagged, or that
    the learner wrote, always stays.
    """
    kept: list[dict] = []
    shortened: list[str] = []
    for atom in atoms:
        about = [kc for kc in atom.get("kc_ids", []) if kc in states]
        if (
            atom.get("kind") != "learner"
            and about
            and all(states[kc] is State.SOLID for kc in about)
        ):
            shortened.extend(kc for kc in about if kc not in shortened)
        else:
            kept.append(atom)
    return _newest(kept), shortened


def _newest(atoms: Sequence[dict]) -> list[dict]:
    """``atoms`` with only the newest few mistakes and explanations of each component."""
    room = {"mistake": FOCUS_MISTAKES, "explanation": FOCUS_EXPLANATIONS}
    seen: dict[tuple[str, str], int] = {}
    kept: list[dict] = []
    for atom in reversed(atoms):
        kind = atom.get("kind", "")
        if kind in room:
            keys = [(kind, kc) for kc in atom["kc_ids"]]
            if all(seen.get(key, 0) >= room[kind] for key in keys):
                continue
            for key in keys:
                seen[key] = seen.get(key, 0) + 1
        kept.append(atom)
    return kept[::-1]


def solid_md(names: Collection[str]) -> str:
    """The line a solid idea shrinks to."""
    if not names:
        return ""
    return "\n".join([SOLID_HEADING, "", *(f"- {name}" for name in names)])
