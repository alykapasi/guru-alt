"""stakes on subjects and curriculum proposals; self-reported and linked seeds leave the
measured estimate (W5)

``subjects.stakes`` is how costly a wrong mastery claim is, inferred from the goal when the
curriculum is generated and carried to the subject by ``curriculum_proposals.stakes``. NULL
reads as the default level, whose rule is the one every subject had before.

A placement seed and a linked head start used to be written onto the measured estimate, which
mastery reads. Where nothing has been answered yet the row holds only the seed, so it moves to
the combined estimate exactly. Rows with answers are left alone: their estimate was built on the
seed and cannot be separated from it here.

Numbered 0083 to leave 0082 to W4's ``0082_w4_profile_beliefs``; whichever merges second points
its ``down_revision`` at the other.

Revision ID: 0083_w5_mastery_claims
Revises: 0081_message_blocks
Create Date: 2026-12-21 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0083_w5_mastery_claims"
down_revision: str | Sequence[str] | None = "0081_message_blocks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("subjects", sa.Column("stakes", sa.String(), nullable=True))
    op.add_column("curriculum_proposals", sa.Column("stakes", sa.String(), nullable=True))
    # Every graded answer asks whether its question was part of a test-out.
    op.create_index(
        "ix_learning_events_test_out",
        "learning_events",
        ["learner_id"],
        postgresql_where=sa.text("event_type = 'test_out'"),
    )
    # A combined estimate already there was built on this seed plus what was inferred since.
    op.execute(
        """
        UPDATE learner_kc_state
        SET combined_ability = COALESCE(combined_ability, ability),
            combined_uncertainty = COALESCE(combined_uncertainty, uncertainty),
            ability = 0.0,
            uncertainty = 1.0
        WHERE last_seen_at IS NULL AND (ability <> 0.0 OR uncertainty <> 1.0)
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Back onto the measured estimate, for the rows that hold only a seed. One that has also had
    # evidence inferred into it cannot be told apart from inference alone, so it stays combined.
    op.execute(
        """
        UPDATE learner_kc_state
        SET ability = combined_ability,
            uncertainty = combined_uncertainty,
            combined_ability = NULL,
            combined_uncertainty = NULL
        WHERE last_seen_at IS NULL AND inferred_at IS NULL AND combined_ability IS NOT NULL
        """
    )
    op.drop_index("ix_learning_events_test_out", table_name="learning_events")
    op.drop_column("curriculum_proposals", "stakes")
    op.drop_column("subjects", "stakes")
