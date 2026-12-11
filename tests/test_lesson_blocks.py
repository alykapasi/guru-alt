"""The lesson convention, read the same way by the server and the client.

The cases live in ``tests/fixtures/lesson_blocks.json`` because the client parses the same
convention while a reply streams (``frontend/src/components/lessons/lessonBlocks.ts``) and is
tested against the same file: a block the server stores and a block the learner watched being
written must be the same block.
"""

import json
from pathlib import Path

import pytest

from app.learning.lesson_blocks import BLOCK_FORMAT_SYSTEM_PROMPT, parse_blocks

CASES = json.loads((Path(__file__).parent / "fixtures" / "lesson_blocks.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_parses_the_shared_cases(case: dict) -> None:
    assert [b.model_dump() for b in parse_blocks(case["text"])] == case["blocks"]


def test_the_format_it_asks_for_is_the_format_it_reads() -> None:
    """The example layout in the instruction, filled in, parses to the three blocks."""
    filled = BLOCK_FORMAT_SYSTEM_PROMPT.split("\n")[1:7]
    kinds = [b.kind for b in parse_blocks("\n".join(filled))]
    assert kinds == ["idea", "example", "check"]
