"""The one form of mathematics Guru writes, and reading it back out of a model's JSON (W9).

The client renders LaTeX between dollar signs. Whoever writes something a learner reads, a
reply, a question or a note, is asked for that form, because a client cannot tell a bare
``[ ... ]`` from ordinary brackets.
"""

import json
import re
from typing import Any

MATH_FORMAT = (
    "Write all mathematics in LaTeX between dollar signs: $x^2$ inline, and $$...$$ on a line "
    "of its own for a displayed equation. Never use \\( \\), \\[ \\] or plain square brackets "
    "around mathematics. Write an amount of money with an escaped dollar sign, like \\$5, so it "
    "is not read as mathematics."
)

MATH_IN_JSON = (
    " If you write mathematics, use LaTeX between dollar signs, like $x^2$, and since this is "
    'JSON write each backslash twice: "$\\\\frac{1}{2}$".'
)
"""``MATH_FORMAT`` for a prompt whose answer is JSON."""

_MATH = re.compile(r"\$[^$]*\$")
# One backslash before a letter, not half of an escaped pair. ``\n`` is left alone unless what
# follows spells a LaTeX command, and ``\uXXXX`` always is.
_LONE = re.compile(
    r"(?<!\\)((?:\\\\)*)\\(?!u[0-9a-fA-F]{4})(?:(?=[a-mo-zA-Z])|(?=n(?:u|abla|eq?|ot|eg|i|less|gtr)\b))"
)
_INVALID = re.compile(r'(?<!\\)((?:\\\\)*)\\(?!["\\/bfnrtu])')


def loads(text: str) -> Any:
    """``json.loads`` for a reply that may hold LaTeX with its backslashes left single.

    Models forget to double them, and JSON then either refuses the reply (``\\sqrt``) or quietly
    turns ``\\frac`` into a form feed and ``rac``. Raises ``json.JSONDecodeError`` as usual when
    the reply is not JSON at all.
    """
    text = _MATH.sub(lambda m: _LONE.sub(r"\1\\\\", m.group()), text)
    return json.loads(_INVALID.sub(r"\1\\\\", text))
