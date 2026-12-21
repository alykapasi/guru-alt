"""What Guru says when it teaches something the learner does, not something they know (W8).

Three things it must not do: ask for the skill to be shown in writing, talk as if it had seen an
attempt it has not, or approve form it cannot judge in a skill that could injure someone.
"""

from collections.abc import Sequence

from app.agent.untrusted import as_untrusted
from app.learning.modality import UNSEEN, Modality, judged
from app.learning.photo_grading import Criterion, Verdict

SAFETY_NOTE = (
    "Done wrong, this could injure someone. Teach general principles only. Do not say their "
    "form is right or that they are ready to do it alone or with more load: say plainly what "
    "you cannot see, and tell them to have a coach or qualified instructor watch in person."
)


def teaching_note(modality: Modality, criteria: Sequence[str], *, safety: bool) -> str:
    """How to teach this component. Nothing for a written one."""
    if modality is Modality.WRITTEN:
        return ""
    shown = (
        "They show it by doing it and sending a photo of the result from the practice panel."
        if judged(modality)
        else f"You cannot check it: that would need Guru to {UNSEEN[modality]}. Say so if it "
        "comes up. They can tell you how it went, which is their word and not proof."
    )
    parts = [
        "This is something the learner does, not something they explain. Do not quiz them on it "
        f"in words or treat a description as proof they can do it. {shown} You have not seen "
        "any attempt unless you are told what a photo showed.",
        "What a good result looks like, to teach towards and refer to by name: "
        + "; ".join(criteria)
        + ".",
    ]
    if safety:
        parts.append(SAFETY_NOTE)
    return " ".join(parts)


def feedback_note(checked: Sequence[Criterion], *, recorded: bool) -> str:
    """What the photo showed, and what to do about it."""
    words = {
        Verdict.MET: "met",
        Verdict.NOT_MET: "not met",
        Verdict.UNCLEAR: "could not be seen",
    }
    seen = as_untrusted(
        "PHOTO CHECK",
        "\n".join(
            f"- {c.criterion}: {words[c.verdict]}" + (f" ({c.note})" if c.note else "")
            for c in checked
        ),
    )
    if recorded:
        move = (
            "Go through the criteria by name: what the photo showed was right, and for anything "
            "not met, the one change in technique most likely to fix it next time."
        )
    else:
        move = (
            "The photo did not show enough to mark, so nothing was marked and nothing counts "
            "against them. Say which criteria could not be seen and what photo to add to these "
            "ones, of the same attempt. Do not guess how those parts went."
        )
    return f"The learner did the task and sent a photo. A separate check found:\n{seen}\n\n{move}"


SELF_REPORT_NOTE = (
    "The learner did this and told you how it went, without a photo. You have not seen it. "
    "Thank them, give one tip for next time, and do not say or imply that it was checked or that "
    "it counts as shown."
)
