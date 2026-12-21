"""branches not yet mapped, component sources, and grounding tracked per subject (W6)

``topics.mapped`` is false for a branch of a coarse map that has no components yet. Every topic
that exists today is mapped. ``topics.sourcing`` is where its background source search got to.

``subjects.grounding_tracked`` is true only for subjects created from here on. Existing ones keep
the mastery rule they had: none of their components has a source, so tracking them would stop
all of them from being mastered.

``kc_sources`` holds what a web search found for a component. It is separate from ``sources``,
which is the learner's own material and stops a subject from ever being published.

Revision ID: 0084_w6_goal_first
Revises: 0082_w4_profile_beliefs
Create Date: 2026-12-21 23:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0084_w6_goal_first"
down_revision: str | Sequence[str] | None = "0082_w4_profile_beliefs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "subjects",
        sa.Column("grounding_tracked", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("subjects", sa.Column("goal", sa.Text(), nullable=True))
    op.add_column("subjects", sa.Column("left_out", sa.Text(), nullable=True))
    op.add_column(
        "topics", sa.Column("mapped", sa.Boolean(), server_default=sa.true(), nullable=False)
    )
    op.add_column("topics", sa.Column("sourcing", sa.String(), nullable=True))
    op.add_column("topics", sa.Column("position", sa.Integer(), nullable=True))
    op.add_column("topics", sa.Column("expanding_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("curriculum_proposals", sa.Column("goal", sa.Text(), nullable=True))
    op.add_column("curriculum_proposals", sa.Column("left_out", sa.Text(), nullable=True))
    op.add_column("curriculum_proposals", sa.Column("outline", postgresql.JSONB(), nullable=True))
    op.add_column("kcs", sa.Column("contested", sa.Text(), nullable=True))
    op.create_table(
        "kc_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kc_id", sa.Uuid(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("site", sa.String(), nullable=False),
        sa.Column("tier", sa.String(), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["kc_id"], ["kcs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kc_id", "url"),
    )
    op.create_index("ix_kc_sources_kc_id", "kc_sources", ["kc_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_kc_sources_kc_id", table_name="kc_sources")
    op.drop_table("kc_sources")
    op.drop_column("kcs", "contested")
    op.drop_column("curriculum_proposals", "outline")
    op.drop_column("curriculum_proposals", "left_out")
    op.drop_column("curriculum_proposals", "goal")
    op.drop_column("topics", "expanding_at")
    op.drop_column("topics", "position")
    op.drop_column("topics", "sourcing")
    op.drop_column("topics", "mapped")
    op.drop_column("subjects", "left_out")
    op.drop_column("subjects", "goal")
    op.drop_column("subjects", "grounding_tracked")
