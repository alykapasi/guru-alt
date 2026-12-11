"""How a learner-facing reply is written: short, one idea at a time, math the renderer reads.

Before this the tutor prompts said nothing about form, and a reply was as long as the model
felt like making it — the "wall of text" learners named first. The renderer (KaTeX through
remark-math) reads ``$…$`` and ``$$…$$``; a model left to itself also writes ``\\(…\\)``,
``\\[…\\]`` or bare ``[ … ]``, and the last of those cannot be told apart from ordinary
brackets. Asking for the one form the client reads is cheaper than guessing afterwards.

Depth is not lost by keeping turns short: the explanation-level and pace settings still decide
how much is taught, and a longer explanation becomes more turns rather than a longer one.
"""

REPLY_FORMAT = (
    "How to write each reply: keep it short, usually under 150 words, and teach at most one "
    "new idea per reply; if there is more to say, stop and continue in the next turn. Use "
    "short paragraphs, and a numbered list for steps. A worked example may run a little "
    "longer, but show only the steps that matter. End with at most one question for the "
    "learner. Write all mathematics in LaTeX between dollar signs: $x^2$ inline, and $$...$$ "
    "on a line of its own for a displayed equation. Never use \\( \\), \\[ \\] or plain "
    "square brackets around mathematics. Write an amount of money with an escaped dollar "
    "sign, like \\$5, so it is not read as mathematics."
)


def with_reply_format(base: str) -> str:
    """``base`` followed by the reply-format rule, the way every tutoring mode states it."""
    return f"{base}\n\n{REPLY_FORMAT}"
