"""How a learner-facing reply is written: short, one idea at a time, math the renderer reads.

Before this the tutor prompts said nothing about form, and a reply was as long as the model
felt like making it — the "wall of text" learners named first. The renderer (KaTeX through
remark-math) reads ``$…$`` and ``$$…$$``; a model left to itself also writes ``\\(…\\)``,
``\\[…\\]`` or bare ``[ … ]``, and the last of those cannot be told apart from ordinary
brackets. Asking for the one form the client reads is cheaper than guessing afterwards.

Depth is not lost by keeping turns short: the explanation-level and pace settings still decide
how much is taught, and a longer explanation becomes more turns rather than a longer one.
"""

from app.learning.math_text import MATH_FORMAT

REPLY_WORDS_ASKED = 120
REPLY_WORD_LIMIT = 150
"""The longest a reply's plain prose may run (W9). A lesson is laid out in blocks and has no such
limit. The model is asked for less than this; when it writes more anyway, the learner sees the
first part and a "Keep going" button (``frontend/src/components/chat/replyParts.ts``, which holds
the same number), so nothing is lost and no second model call is made."""


def over_limit(reply: str) -> bool:
    """Whether a reply not laid out in blocks is longer than a learner should meet at once."""
    return len(reply.split()) > REPLY_WORD_LIMIT


REPLY_FORMAT = (
    f"How to write each reply: keep it short, usually under {REPLY_WORDS_ASKED} words and never "
    f"over {REPLY_WORD_LIMIT}, and teach at most one new idea per reply; if there is more to say, "
    "stop and continue in the next turn. Say the idea, show it with one example, then hand it "
    "back to the learner. Use short paragraphs, and a numbered list for steps. In an example "
    "show only the steps that matter. End with at most one question for the learner. " + MATH_FORMAT
)


def with_reply_format(base: str) -> str:
    """``base`` followed by the reply-format rule, the way every tutoring mode states it."""
    return f"{base}\n\n{REPLY_FORMAT}"
