"""Every tutoring mode states the same reply-format rule (short turns, math the client reads)."""

import pytest

from app.services import agentic, chat, workflow
from app.services.reply_format import REPLY_FORMAT


@pytest.mark.parametrize(
    "prompt",
    [
        chat.TUTOR_SYSTEM_PROMPT,
        workflow.WORKFLOW_SYSTEM_PROMPT,
        workflow.CHECK_FIRST_SYSTEM_PROMPT,
        agentic.AGENTIC_SYSTEM_PROMPT,
    ],
)
def test_every_tutoring_mode_is_told_how_to_write_a_reply(prompt: str) -> None:
    assert prompt.endswith(REPLY_FORMAT)


def test_the_rule_asks_for_the_delimiters_the_renderer_reads() -> None:
    assert "$x^2$" in REPLY_FORMAT and "$$...$$" in REPLY_FORMAT
    assert "\\$5" in REPLY_FORMAT
