"""Every tutoring mode states the same reply-format rule (short turns, math the client reads)."""

import json
from pathlib import Path

import pytest
import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.learning.lesson_blocks import LessonBlock
from app.models.chat import Conversation
from app.models.learner import Learner
from app.services import agentic, chat, workflow
from app.services.reply_format import REPLY_FORMAT, REPLY_WORD_LIMIT, over_limit
from app.services.turn_common import add_message


@pytest.mark.parametrize(
    "prompt",
    [
        chat.TUTOR_SYSTEM_PROMPT,
        workflow.WORKFLOW_SYSTEM_PROMPT,
        workflow.CHECK_FIRST_SYSTEM_PROMPT,
        workflow.TRY_ALONE_SYSTEM_PROMPT,
        workflow.SKILL_SYSTEM_PROMPT,
        workflow.SKILL_ALONE_SYSTEM_PROMPT,
        agentic.AGENTIC_SYSTEM_PROMPT,
    ],
)
def test_every_tutoring_mode_is_told_how_to_write_a_reply(prompt: str) -> None:
    assert prompt.endswith(REPLY_FORMAT)


def test_the_rule_asks_for_the_delimiters_the_renderer_reads() -> None:
    assert "$x^2$" in REPLY_FORMAT and "$$...$$" in REPLY_FORMAT
    assert "\\$5" in REPLY_FORMAT


# --- the length limit (W9) ----------------------------------------------------------------------

SHARED = json.loads((Path(__file__).parent / "fixtures" / "reply_parts.json").read_text())


def test_the_limit_is_stated_in_the_prompt_and_is_the_one_the_client_folds_at() -> None:
    assert f"never over {REPLY_WORD_LIMIT}" in REPLY_FORMAT
    assert SHARED["word_limit"] == REPLY_WORD_LIMIT


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda c: c["name"])
def test_a_reply_the_client_folds_is_one_the_server_counts_as_too_long(case: dict) -> None:
    text = "\n\n".join(" ".join(["word"] * n) + "." for n in case["paragraphs"])
    assert over_limit(text) is (len(case["parts"]) > 1)


async def test_a_reply_over_the_limit_is_counted_unless_it_is_laid_out_in_blocks(
    db_session: AsyncSession,
) -> None:
    learner = Learner(handle="reply-limit")
    db_session.add(learner)
    await db_session.flush()
    conversation = Conversation(learner_id=learner.id)
    db_session.add(conversation)
    await db_session.flush()
    long = "word " * (REPLY_WORD_LIMIT + 1)
    with structlog.testing.capture_logs() as logs:
        await add_message(db_session, conversation.id, "assistant", "word " * REPLY_WORD_LIMIT)
        await add_message(db_session, conversation.id, "user", long)
        await add_message(
            db_session, conversation.id, "assistant", long, blocks=[LessonBlock(kind="idea")]
        )
        assert logs == []
        await add_message(db_session, conversation.id, "assistant", long)
    assert [(e["event"], e["words"]) for e in logs] == [("reply.over_limit", REPLY_WORD_LIMIT + 1)]
