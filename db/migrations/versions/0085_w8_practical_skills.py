"""what a component is shown by, and the photos that show it (W8)

``kcs.evidence`` is what can show a component: every one that exists today is shown by a written
answer. ``kcs.criteria`` is what an observer would check in an attempt at a hands-on one.

``attempt_photos`` holds the photos learners send as answers. They are separate from
``sources``, which is study material.

Revision ID: 0085_w8_practical_skills
Revises: 0084_w6_goal_first
Create Date: 2026-12-21 23:55:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0085_w8_practical_skills"
down_revision: str | Sequence[str] | None = "0084_w6_goal_first"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "kcs", sa.Column("evidence", sa.String(), server_default="written", nullable=False)
    )
    op.add_column("kcs", sa.Column("criteria", postgresql.JSONB(), nullable=True))
    op.create_table(
        "attempt_photos",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("learner_id", sa.Uuid(), nullable=False),
        sa.Column("item_id", sa.Uuid(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("blob_key", sa.String(), nullable=True),
        sa.Column("attempt_id", sa.Uuid(), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["learner_id"], ["learners.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["item_id"], ["items.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("learner_id", "sha256"),
    )
    for column in ("learner_id", "item_id", "blob_key", "attempt_id"):
        op.create_index(f"ix_attempt_photos_{column}", "attempt_photos", [column])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("attempt_photos")
    op.drop_column("kcs", "criteria")
    op.drop_column("kcs", "evidence")
