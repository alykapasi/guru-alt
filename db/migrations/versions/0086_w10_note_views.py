"""which atoms a cached note was written from (W10)

A note has two views. The full one is written from every atom, the focus one from those whose
ideas are not solid yet, so a cached render has to say which it is. Every render that exists was
written from all of them.

Revision ID: 0086_w10_note_views
Revises: 0085_w8_practical_skills
Create Date: 2026-12-22 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0086_w10_note_views"
down_revision: str | Sequence[str] | None = "0085_w8_practical_skills"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KEY = "note_renders_note_id_revision_ordinal_format_key"
NEW_KEY = "note_renders_note_id_revision_ordinal_format_selection_key"


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "note_renders", sa.Column("selection", sa.String(), server_default="full", nullable=False)
    )
    op.drop_constraint(OLD_KEY, "note_renders", type_="unique")
    op.create_unique_constraint(
        NEW_KEY, "note_renders", ["note_id", "revision_ordinal", "format", "selection"]
    )


def downgrade() -> None:
    """Downgrade schema. A render is a cache, so the focus ones are dropped, not converted."""
    op.execute("DELETE FROM note_renders WHERE selection <> 'full'")
    op.drop_constraint(NEW_KEY, "note_renders", type_="unique")
    op.create_unique_constraint(OLD_KEY, "note_renders", ["note_id", "revision_ordinal", "format"])
    op.drop_column("note_renders", "selection")
