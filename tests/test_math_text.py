"""LaTeX inside a model's JSON survives being read, however many backslashes it was given (W9)."""

import json

import pytest

from app.learning import item_generation, math_text, note_distill
from app.services import content


@pytest.mark.parametrize(
    ("raw", "read"),
    [
        (r'{"s": "Half is $\frac{1}{2}$"}', r"Half is $\frac{1}{2}$"),  # \f would be a form feed
        (r'{"s": "Half is $\\frac{1}{2}$"}', r"Half is $\frac{1}{2}$"),
        (r'{"s": "$\sqrt{2} \times \beta$"}', r"$\sqrt{2} \times \beta$"),
        (r'{"s": "$\nu \neq \rho$"}', r"$\nu \neq \rho$"),
        (r'{"s": "Take \(x\)"}', r"Take \(x\)"),
        (r'{"s": "One\nTwo costs \\$5\tnow"}', "One\nTwo costs \\$5\tnow"),
        (r'{"s": "say \"hi\" caf\u00e9"}', 'say "hi" café'),
        (r'{"s": "$5 for\none, $6 for two"}', "$5 for\none, $6 for two"),
    ],
)
def test_latex_backslashes_are_kept(raw: str, read: str) -> None:
    assert math_text.loads(raw) == {"s": read}


def test_a_reply_that_is_not_json_still_says_so() -> None:
    with pytest.raises(json.JSONDecodeError):
        math_text.loads("no json here")


@pytest.mark.parametrize(
    "prompt",
    [
        item_generation._SYSTEM_PROMPT,
        item_generation._FILL_BLANK_SYSTEM_PROMPT,
        item_generation._SHORT_SYSTEM_PROMPT,
        item_generation._FLASHCARD_SYSTEM_PROMPT,
        item_generation.CRITERIA_SYSTEM_PROMPT,
        note_distill.DISTILL_SYSTEM_PROMPT,
        note_distill.ABSORB_SYSTEM_PROMPT,
        note_distill.RENDER_SYSTEM_PROMPT,
        content._SYSTEM_PROMPT.format(guidance="a", scope_rule="b"),
        content._UNGROUNDED_SYSTEM_PROMPT.format(guidance="a"),
    ],
)
def test_everything_written_for_a_learner_asks_for_math_the_client_reads(prompt: str) -> None:
    assert "LaTeX between dollar signs" in prompt
