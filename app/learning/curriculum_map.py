"""A map of a goal too broad to teach in one go (W6): branches first, components later.

``outline_goal`` decides whether a goal is broad and, if it is, names its branches, where to
start and what is left out. ``expand_branch`` fills in one branch. Each is one model call, and a
reply that cannot be used is ``None`` rather than an error, as in ``curriculum``.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field

import structlog

from app.core.redact import fingerprint
from app.learning import prerequisites
from app.learning.curriculum import SHOWN_BY
from app.learning.mastery_policy import Stakes, parse_stakes
from app.learning.modality import Modality, parse_criteria, parse_modality
from app.llm import ChatMessage, ChatRole, JsonSchema, LLMClient, ModelRole

log = structlog.get_logger(__name__)

MAX_BRANCHES = 8
MIN_BRANCHES = 5
MAX_BRANCH_KCS = 8

OUTLINE_SYSTEM_PROMPT = (
    "You map out what someone wants to learn before any of it is taught. First decide whether "
    "the goal is broad: more than about fifteen specific, testable ideas would be needed to "
    "cover it. If it is not, set `broad` to false and leave `branches` empty. If it is, name "
    "5 to 8 branches in the order you would teach them, each with a one-line `scope` saying "
    "what it covers. Set `start` to the exact name of the branch to begin with, and "
    "`left_out` to one plain sentence on what the map deliberately leaves out. If the learner "
    "asked for a change to an earlier map, make that change and keep the rest. "
    "Also give `stakes`: `safety` only if acting on a mistake could physically injure someone, "
    "`exam` for an exam, a course or professional use, and `curiosity` for personal interest; "
    "if the goal does not say, use `exam`. Return a JSON object only, no other text."
)

BRANCH_SYSTEM_PROMPT = (
    "You break one branch of a larger subject into knowledge components: specific, testable "
    "ideas. Give 3 to 6, in teaching order, covering this branch only. Do not repeat a "
    "component that already exists, and stay out of the other branches. For each give "
    "`requires`: the exact names of components, new or existing, to master first, with no "
    "cycles. "
    "Also give `evidence`, how a learner can show they have it. Most are `written`: understanding, "
    "facts, reasoning, anything shown by explaining or solving. For something they must do with "
    "their own hands or body, name what would show it: `photo` when the finished result shows in "
    "a still picture (a poached egg, a drawing, a knot), `audio` when it is heard (singing, "
    "piano), `video` when the movement itself matters (a handstand, a lift), `timed` for a "
    "measured time or count. Keep the knowing and the doing in separate components. For a `photo`, "
    "`audio`, `video` or `timed` one give 2 to 4 `criteria`: single things a stranger could check "
    "in that evidence alone, such as `the white is fully set`; leave `criteria` empty for "
    "`written`. "
    "Return a JSON object only, no other text."
)

_NAME = {"type": "string", "minLength": 1}
_TEXT = {"type": "string"}


def _object(name: str, properties: dict) -> JsonSchema:
    return JsonSchema(name=name, schema=_shape(properties))


def _shape(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


OUTLINE_SCHEMA = _object(
    "outline",
    {
        "broad": {"type": "boolean"},
        "subject_name": _NAME,
        "subject_description": _TEXT,
        "stakes": {"type": "string", "enum": [level.value for level in Stakes]},
        "branches": {"type": "array", "items": _shape({"name": _NAME, "scope": _TEXT})},
        "start": _TEXT,
        "left_out": _TEXT,
    },
)

BRANCH_SCHEMA = _object(
    "branch",
    {
        "kcs": {
            "type": "array",
            "minItems": 2,
            "items": _shape(
                {
                    "name": _NAME,
                    "description": _TEXT,
                    "requires": {"type": "array", "items": _TEXT},
                    **SHOWN_BY,
                }
            ),
        }
    },
)


@dataclass(frozen=True)
class Branch:
    name: str
    scope: str


@dataclass(frozen=True)
class Outline:
    broad: bool
    subject_name: str
    subject_description: str
    branches: tuple[Branch, ...] = ()
    start: int = 0
    """Which branch to begin with."""
    left_out: str = ""
    stakes: Stakes | None = None


@dataclass(frozen=True)
class NewKC:
    name: str
    description: str
    requires: tuple[str, ...] = field(default=())
    """Names, of components in this branch or already in the subject."""
    evidence: Modality = Modality.WRITTEN
    criteria: tuple[str, ...] = ()


async def outline_goal(
    llm: LLMClient, goal: str, *, previous: Sequence[Branch] = (), change: str | None = None
) -> Outline | None:
    prompt = f"Goal: {goal}"
    if change:
        prompt += f"\n\nEarlier map:\n{_listed(previous)}\n\nThe learner's change: {change}"
    data = await _ask(llm, OUTLINE_SYSTEM_PROMPT, prompt, OUTLINE_SCHEMA, max_tokens=1024)
    if data is None or not _text(data.get("subject_name")):
        return None
    raw = data.get("branches")
    branches: list[Branch] = []
    for entry in raw if isinstance(raw, list) else []:
        name = _text(entry.get("name")) if isinstance(entry, dict) else ""
        if name and name.casefold() not in {b.name.casefold() for b in branches}:
            branches.append(Branch(name, _text(entry.get("scope"))))
    branches = branches[:MAX_BRANCHES]
    start = _text(data.get("start")).casefold()
    return Outline(
        # Two or more, not the five asked for: a short map is still a map, and refusing it
        # would squeeze the whole goal back into one pass.
        broad=data.get("broad") is True and len(branches) >= 2,
        subject_name=_text(data["subject_name"]),
        subject_description=_text(data.get("subject_description")),
        branches=tuple(branches),
        start=next((i for i, b in enumerate(branches) if b.name.casefold() == start), 0),
        left_out=_text(data.get("left_out")),
        stakes=parse_stakes(data.get("stakes")),
    )


async def expand_branch(
    llm: LLMClient,
    *,
    goal: str,
    branches: Sequence[Branch],
    branch: Branch,
    existing: Sequence[str] = (),
    left_out: str = "",
) -> list[NewKC] | None:
    """The components of ``branch``. ``existing`` names those the subject already has: they may
    be prerequisites here, and are never returned again."""
    prompt = (
        f"Goal: {goal}\n\nThe whole map:\n{_listed(branches)}\n\n"
        f"Deliberately left out: {left_out or 'nothing'}\n\n"
        f"Components that already exist: {'; '.join(existing) or 'none'}\n\n"
        f"Branch to break down: {branch.name}\nIts scope: {branch.scope}"
    )
    data = await _ask(llm, BRANCH_SYSTEM_PROMPT, prompt, BRANCH_SCHEMA, max_tokens=1536)
    raw = data.get("kcs") if data else None
    seen = {prerequisites.normalise(name) for name in existing}
    found: list[NewKC] = []
    for entry in raw if isinstance(raw, list) else []:
        name = _text(entry.get("name")) if isinstance(entry, dict) else ""
        if not name or prerequisites.normalise(name) in seen:
            continue
        seen.add(prerequisites.normalise(name))
        wanted = entry.get("requires")
        found.append(
            NewKC(
                name=name,
                description=_text(entry.get("description")),
                requires=tuple(
                    r for r in (wanted if isinstance(wanted, list) else []) if isinstance(r, str)
                ),
                evidence=parse_modality(entry.get("evidence")),
                criteria=tuple(parse_criteria(entry.get("criteria"))),
            )
        )
    if not found:
        log.warning("curriculum_map.empty_branch")
        return None
    return found[:MAX_BRANCH_KCS]


def _listed(branches: Sequence[Branch]) -> str:
    return "\n".join(f"- {b.name}: {b.scope}" for b in branches)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


async def _ask(
    llm: LLMClient, system: str, prompt: str, schema: JsonSchema, *, max_tokens: int
) -> dict | None:
    completion = await llm.complete(
        ModelRole.SMART,
        [ChatMessage(role=ChatRole.USER, content=prompt)],
        system=system,
        max_tokens=max_tokens,
        json_output=schema,
    )
    return parse_object(completion.content, schema.name)


def parse_object(reply: str, what: str) -> dict | None:
    """The JSON object in a reply that may have text around it, or ``None``."""
    start, end = reply.find("{"), reply.rfind("}")
    try:
        data = json.loads(reply[start : end + 1]) if start != -1 and end > start else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        log.warning("curriculum_map.parse_failed", what=what, reply=fingerprint(reply))
        return None
    return data
