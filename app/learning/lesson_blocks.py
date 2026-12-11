"""A presented lesson as short typed blocks: an idea, a worked example, your turn.

The tutor writes the lesson as Markdown under three fixed headings, and this module turns that
into blocks. Headings rather than JSON on purpose: a small model follows a heading convention
reliably and keeps streaming token by token, while a JSON-only reply would arrive all at once
and fail outright on the first stray character. What the model writes is still the message's
``content``; the blocks are a reading of it, stored beside it.

A reply that ignores the convention parses to no blocks at all (``[]``), and the client shows
it as the prose it is. Partial structure is kept: text before the first heading joins the
first block, and an unrecognised heading stays inside the block it appears in.

``frontend/src/components/lessons/lessonBlocks.ts`` parses the same convention while a reply
is still streaming, so blocks appear as they are written; ``tests/fixtures/lesson_blocks.json``
holds the cases both parsers are tested against, which is what keeps the two in step.
"""

import re
from typing import Literal

from pydantic import BaseModel

BlockKind = Literal["idea", "example", "check"]

BLOCK_FORMAT_SYSTEM_PROMPT = (
    "Lay the lesson out in blocks, each starting with its own heading line, in this order:\n"
    "### Idea: <a short title>\n"
    "The one idea, in two to four sentences.\n"
    "### Example: <a short title>\n"
    "A worked example as a numbered list, one step per line.\n"
    "### Your turn\n"
    "The practice problem, exactly as given, and nothing after it.\n"
    "Leave out a block the instructions above rule out (never the last one), and write no "
    "other headings."
)
"""Appended to the system prompt only when a lesson is presented, so the feedback turns that
follow stay prose. The first line is the marker ``app/llm/providers/shaped.py`` recognises."""

# A Markdown heading or a bolded lead (``**Idea:** ...``), both of which models write for "a
# heading" interchangeably.
_HEADING = re.compile(
    r"^\s{0,3}(?:#{1,4}\s*|\*\*)(idea|worked example|example|your turn|check)\b"
    r"\s*(?:\*\*)?\s*[:\-\u2013\u2014]?\s*(?:\*\*)?\s*(.*?)\s*(?:\*\*|#*)\s*$",
    re.IGNORECASE,
)
_KINDS: dict[str, BlockKind] = {
    "idea": "idea",
    "example": "example",
    "worked example": "example",
    "your turn": "check",
    "check": "check",
}
_STEP = re.compile(r"^\s{0,3}\d+[.)]\s+(.*)$")


class LessonBlock(BaseModel):
    kind: BlockKind
    title: str = ""
    # Markdown. For an example, whatever is not a numbered step (a lead-in line, say).
    body: str = ""
    # An example's numbered steps, in order; empty for the other kinds.
    steps: list[str] = []


def _finish(kind: BlockKind, title: str, lines: list[str]) -> LessonBlock:
    if kind != "example":
        return LessonBlock(kind=kind, title=title, body="\n".join(lines).strip())
    body: list[str] = []
    steps: list[str] = []
    for line in lines:
        if step := _STEP.match(line):
            steps.append(step.group(1).strip())
        elif steps and line.strip() and line[:1].isspace():
            # An indented line continues the step above it (a second sentence, a formula).
            steps[-1] = f"{steps[-1]}\n{line.strip()}"
        elif steps and line.strip():
            # Prose after the list (a closing sentence) belongs to the last step, not before
            # the list, where it would read out of order.
            steps[-1] = f"{steps[-1]}\n\n{line.strip()}"
        else:
            body.append(line)
    return LessonBlock(kind=kind, title=title, body="\n".join(body).strip(), steps=steps)


def parse_blocks(text: str) -> list[LessonBlock]:
    """The blocks ``text`` is laid out in, or ``[]`` when it uses none of the headings."""
    blocks: list[LessonBlock] = []
    lead: list[str] = []
    current: tuple[BlockKind, str] | None = None
    lines: list[str] = []
    fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        heading = None if fence else _HEADING.match(line)
        if heading is None:
            (lines if current else lead).append(line)
            continue
        if current is not None:
            blocks.append(_finish(*current, lines))
        current = (_KINDS[heading.group(1).lower()], heading.group(2).strip())
        # Whatever the model wrote before its first heading (a greeting) opens the first block
        # rather than being dropped: it is what the learner was told.
        lines = lead if not blocks else []
        lead = []
    if current is None:
        return []
    blocks.append(_finish(*current, lines))
    return [b for b in blocks if b.body or b.steps or b.kind == "check"]
