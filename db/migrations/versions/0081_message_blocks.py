"""messages.blocks: a presented lesson read as idea / example / your-turn blocks

Revision ID: 0081_message_blocks
Revises: 0080_w3_inferred_evidence
Create Date: 2026-12-11 19:20:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0081_message_blocks"
down_revision: str | Sequence[str] | None = "0080_w3_inferred_evidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "messages", sa.Column("blocks", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("messages", "blocks")
