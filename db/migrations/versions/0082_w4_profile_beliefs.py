"""profile_dimensions.belief: the posterior behind each dimension (W4)

Each dimension's uncertainty now comes from a belief rather than a count of answers, and the
planner draws from it, so the belief's parameters are stored beside the value. NULL until the
next refresh recomputes the row.

``score_by_format`` is no longer estimated: ``format_beliefs`` replaced it, and its own
description said a higher score there was not evidence a format teaches better. Its stored
rows go, so nothing reads or shows them again.

Numbered 0082 to leave 0081 to the UI branch's ``0081_message_blocks``; whichever merges second
points its ``down_revision`` at the other.

Revision ID: 0082_w4_profile_beliefs
Revises: 0080_w3_inferred_evidence
Create Date: 2026-12-21 18:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0082_w4_profile_beliefs"
down_revision: str | Sequence[str] | None = "0080_w3_inferred_evidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "profile_dimensions",
        sa.Column("belief", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.execute("DELETE FROM profile_dimensions WHERE key = 'score_by_format'")


def downgrade() -> None:
    # The deleted score_by_format rows are not restored: nothing estimates them any more.
    op.drop_column("profile_dimensions", "belief")
