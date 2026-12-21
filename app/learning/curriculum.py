"""Curriculum generation: pure policy layer for turning a goal + materials into a Subject/Topic/KC breakdown.

Mirrors ``app/learning/item_generation.py``'s pattern — an LLM policy function that returns
a structured proposal (tolerant parsing, returns None on failure, not fatal).
"""

import json
from dataclasses import dataclass, replace

import structlog

from app.core.redact import fingerprint
from app.learning import prerequisites
from app.learning.mastery_policy import Stakes, parse_stakes
from app.learning.modality import Modality, parse_criteria, parse_modality
from app.llm import ChatMessage, ChatRole, LLMClient
from app.llm.types import JsonSchema, ModelRole, Usage

log = structlog.get_logger(__name__)

CURRICULUM_SYSTEM_PROMPT = (
    "You are an expert curriculum designer. Given a learning goal and optional reference materials, "
    "propose a structured breakdown of the subject into topics and knowledge components (KCs). "
    "Each KC is a specific, testable concept. Aim for 3-5 topics with 2-4 KCs per topic. "
    "For each KC also give `requires`: the names of the other KCs in this curriculum that a "
    "learner should master first. Name them exactly as you named them, refer only to KCs in "
    "this curriculum, and make sure the result has no cycles — if A requires B then B must not "
    "require A, directly or through any chain. Leave `requires` empty for a starting point. "
    "Also give `evidence`, how a learner can show they have it. Most are `written`: understanding, "
    "facts, reasoning, anything shown by explaining or solving. For something they must do with "
    "their own hands or body, name what would show it: `photo` when the finished result shows in "
    "a still picture (a poached egg, a drawing, a knot), `audio` when it is heard (singing, "
    "piano), `video` when the movement itself matters (a handstand, a lift), `timed` for a "
    "measured time or count. Keep the knowing and the doing in separate KCs. For a `photo`, "
    "`audio`, `video` or `timed` one give 2 to 4 `criteria`: single things a stranger could check "
    "in that evidence alone, such as `the white is fully set`; leave `criteria` empty for "
    "`written`. "
    "Also give `stakes`, how much a wrong belief that the learner has mastered this would cost: "
    "`safety` only if acting on a mistake could physically injure someone (medication doses, "
    "electrical work, diving), `exam` for an exam, a course or professional use, and `curiosity` "
    "for personal interest. If the goal does not say, use `exam`. "
    "Return a JSON object only, no other text."
)


# How a component is shown (W8), the same in every prompt that names components.
SHOWN_BY: dict[str, dict] = {
    "evidence": {"type": "string", "enum": [m.value for m in Modality]},
    "criteria": {"type": "array", "items": {"type": "string"}},
}

_NAME = {"type": "string", "minLength": 1}
_TEXT = {"type": "string"}

# The shape the parser below accepts, as a schema the provider holds the model to: every field
# whose absence fails the parse is required and non-empty, so a reply the model is allowed to
# write is one the learner gets. JSON mode alone left a 3B model free to drop a topic's
# concepts or name, and the wizard then failed. It also sets a floor of two topics of two
# concepts: a smaller reply (one topic, two concepts, in 3 of 8 local runs) is not a
# curriculum to study. The prompt's aim stays 3-5 topics of 2-4.
CURRICULUM_SCHEMA = JsonSchema(
    name="curriculum",
    schema={
        "type": "object",
        "properties": {
            "subject_name": _NAME,
            "subject_description": _TEXT,
            "stakes": {"type": "string", "enum": [level.value for level in Stakes]},
            "topics": {
                "type": "array",
                "minItems": 2,
                "items": {
                    "type": "object",
                    "properties": {
                        "name": _NAME,
                        "description": _TEXT,
                        "kcs": {
                            "type": "array",
                            "minItems": 2,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": _NAME,
                                    "description": _TEXT,
                                    "requires": {"type": "array", "items": {"type": "string"}},
                                    **SHOWN_BY,
                                },
                                "required": ["name", "description", "requires", *SHOWN_BY],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["name", "description", "kcs"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["subject_name", "subject_description", "stakes", "topics"],
        "additionalProperties": False,
    },
)


@dataclass(frozen=True)
class KCProposal:
    """A single knowledge component proposal."""

    name: str
    description: str
    # A stable handle for this KC within this proposal. Assigned here rather than taken from
    # the model, because it has to survive the learner renaming the KC in the review step
    # before commit — prerequisites resolved by name at parse time stay pointing at the right
    # concept afterwards, where a name-based reference would silently break.
    key: str = ""
    # Keys of the KCs that come first. Already resolved, deduplicated, self-references
    # removed, and guaranteed not to close a cycle (see app.learning.prerequisites).
    requires: tuple[str, ...] = ()
    # What can show it, and what an observer would check (W8).
    evidence: Modality = Modality.WRITTEN
    criteria: tuple[str, ...] = ()


@dataclass(frozen=True)
class TopicProposal:
    """A topic with its KCs."""

    name: str
    description: str
    kcs: tuple[KCProposal, ...]


@dataclass(frozen=True)
class CurriculumProposal:
    """The full curriculum proposal."""

    subject_name: str
    subject_description: str
    topics: tuple[TopicProposal, ...]
    # How strict to be about mastery (W5); None when the model did not give a level we know.
    stakes: Stakes | None = None


async def generate_curriculum(
    llm: LLMClient,
    goal: str,
    materials: list[str] | None,
) -> tuple[CurriculumProposal | None, Usage]:
    """Generate a curriculum proposal from a goal and optional materials.

    Returns ``(proposal, usage)`` — usage on **every** path, including the parse failures.
    A call that produced unusable output still cost what it cost, and returning only the
    proposal meant a failed generation was billed to nobody.

    Args:
        llm: LLM client (uses SMART role for higher-stakes structural output)
        goal: Refined goal string from the onboarding gate
        materials: Optional list of representative chunk excerpts (50-200 words each),
                   or None for purely knowledge-based curriculum

    Returns:
        CurriculumProposal or None if parsing fails (not fatal).
    """
    materials_section = ""
    if materials:
        materials_text = "\n\n".join(f"- {m}" for m in materials)
        materials_section = (
            f"\n\nGround your breakdown in these reference materials:\n{materials_text}"
        )
    else:
        materials_section = "\n\nNo reference materials provided; use your domain knowledge."

    prompt = (
        f"Goal: {goal}{materials_section}\n\n"
        f"Propose a curriculum breakdown as a JSON object with this structure:\n"
        f'{{"subject_name": "...", "subject_description": "...", "stakes": "exam", '
        f'"topics": [{{"name": "...", "description": "...", '
        f'"kcs": [{{"name": "...", "description": "...", '
        f'"requires": ["name of an earlier KC", "..."], "evidence": "written", '
        f'"criteria": []}}]}}]}}'
    )

    completion = await llm.complete(
        ModelRole.SMART,
        [ChatMessage(role=ChatRole.USER, content=prompt)],
        system=CURRICULUM_SYSTEM_PROMPT,
        max_tokens=2048,
        json_output=CURRICULUM_SCHEMA,
    )
    reply, usage = completion.content, completion.usage

    try:
        # Tolerant JSON parsing — extract JSON robustly from possibly-wrapped reply
        reply_clean = _extract_json(reply)
        data = json.loads(reply_clean)

        # Validate required fields
        if not isinstance(data, dict):
            log.warning("curriculum.parse_failed", reason="not_a_dict", reply=fingerprint(reply))
            return None, usage
        if not data.get("subject_name") or not data.get("topics"):
            log.warning(
                "curriculum.parse_failed", reason="missing_fields", reply=fingerprint(reply)
            )
            return None, usage
        if not isinstance(data["topics"], list) or len(data["topics"]) == 0:
            log.warning("curriculum.parse_failed", reason="empty_topics", reply=fingerprint(reply))
            return None, usage

        # Parse topics and KCs. Prerequisites are gathered by name on this pass and resolved
        # on a second one, because a KC may require something defined in a later topic.
        topics = []
        raw_requires: dict[str, list[str]] = {}
        named_keys: list[tuple[str, str]] = []
        for ti, topic_data in enumerate(data["topics"]):
            if not isinstance(topic_data, dict):
                log.warning("curriculum.parse_failed", reason="topic_not_dict")
                return None, usage
            if not topic_data.get("name") or not topic_data.get("kcs"):
                log.warning("curriculum.parse_failed", reason="topic_missing_fields")
                return None, usage
            kcs_raw = topic_data.get("kcs")
            if not isinstance(kcs_raw, list):
                log.warning("curriculum.parse_failed", reason="kcs_not_a_list")
                return None, usage
            kcs = []
            for ki, kc_data in enumerate(kcs_raw):
                if not isinstance(kc_data, dict):
                    log.warning("curriculum.parse_failed", reason="kc_invalid")
                    return None, usage
                kc_name = kc_data.get("name")
                if not isinstance(kc_name, str) or not kc_name:
                    log.warning("curriculum.parse_failed", reason="kc_invalid")
                    return None, usage
                kc_desc = kc_data.get("description")
                key = f"t{ti}k{ki}"
                named_keys.append((key, kc_name))
                wanted = kc_data.get("requires")
                raw_requires[key] = (
                    [r for r in wanted if isinstance(r, str)] if isinstance(wanted, list) else []
                )
                kcs.append(
                    KCProposal(
                        name=kc_name,
                        description=kc_desc if isinstance(kc_desc, str) else "",
                        key=key,
                        evidence=parse_modality(kc_data.get("evidence")),
                        criteria=tuple(parse_criteria(kc_data.get("criteria"))),
                    )
                )
            topic_name = topic_data.get("name")
            topic_desc = topic_data.get("description")
            if not isinstance(topic_name, str):
                log.warning("curriculum.parse_failed", reason="topic_missing_fields")
                return None, usage
            topics.append(
                TopicProposal(
                    name=topic_name,
                    description=topic_desc if isinstance(topic_desc, str) else "",
                    kcs=tuple(kcs),
                )
            )

        resolved = _resolve_prerequisites(named_keys, raw_requires)
        topics = [
            TopicProposal(
                name=topic.name,
                description=topic.description,
                kcs=tuple(
                    replace(kc, requires=tuple(resolved.get(kc.key, ()))) for kc in topic.kcs
                ),
            )
            for topic in topics
        ]

        return (
            CurriculumProposal(
                subject_name=data["subject_name"],
                subject_description=data.get("subject_description", ""),
                topics=tuple(topics),
                stakes=parse_stakes(data.get("stakes")),
            ),
            usage,
        )

    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        log.warning(
            "curriculum.parse_failed",
            reason="json_or_validation_error",
            # The exception type, not its message: a pydantic ValidationError repeats
            # the input it rejected, which is the model's reply to a learner goal.
            error=type(exc).__name__,
            reply=fingerprint(reply),
        )
        return None, usage


def _resolve_prerequisites(
    named_keys: list[tuple[str, str]], raw_requires: dict[str, list[str]]
) -> dict[str, list[str]]:
    """Turn the model's by-name prerequisites into keys, dropping whatever cannot be used.

    Everything dropped is logged and nothing raises: a curriculum whose edges are partly
    wrong is still better than the one we generated before this existed, which had none.
    """
    index, duplicated = prerequisites.index_by_name(named_keys)
    if duplicated:
        log.warning("curriculum.duplicate_kc_names", names=duplicated)

    edges: list[prerequisites.KeyEdge] = []
    unresolved: list[str] = []
    for key, wanted in raw_requires.items():
        found, missing = prerequisites.resolve(key, wanted, index)
        unresolved.extend(missing)
        edges.extend((prereq, key) for prereq in found)
    if unresolved:
        # The model naming something outside the curriculum it just wrote. Common enough to
        # be routine, and a foreign-key error at commit time if it were passed through.
        log.warning("curriculum.unresolved_prerequisites", count=len(unresolved))

    kept, dropped = prerequisites.acyclic(edges)
    if dropped:
        log.warning("curriculum.cyclic_prerequisites_dropped", count=len(dropped))

    by_kc: dict[str, list[str]] = {}
    for prereq, dependent in kept:
        by_kc.setdefault(dependent, []).append(prereq)
    return by_kc


def _extract_json(content: str) -> str:
    """Extract JSON object from possibly-wrapped reply (e.g. markdown fences).

    Finds the first '{' and last '}' in the content.
    Raises ValueError if no JSON object is found.
    """
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end < start:
        raise ValueError("no JSON object in reply")
    return content[start : end + 1]
