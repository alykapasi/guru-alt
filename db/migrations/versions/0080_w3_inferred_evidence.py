"""learner_kc_state: inferred evidence kept beside the measured estimate (W3)

Evidence propagated from a component to its prerequisites moves a separate *combined*
estimate, never ``ability``/``uncertainty``, which mastery reads. ``measured_weight`` and
``inferred_weight`` are the running totals the inferred-weight cap compares. The measured total
is backfilled from the observation events; nothing has been inferred yet.

Revision ID: 0080_w3_inferred_evidence
Revises: 0079_message_turn_id
Create Date: 2026-12-21 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0080_w3_inferred_evidence"
down_revision: str | Sequence[str] | None = "0079_message_turn_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "learner_kc_state"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("combined_ability", sa.Float(), nullable=True))
    op.add_column(_TABLE, sa.Column("combined_uncertainty", sa.Float(), nullable=True))
    op.add_column(_TABLE, sa.Column("inferred_at", sa.DateTime(timezone=True), nullable=True))
    for column in ("measured_weight", "inferred_weight"):
        op.add_column(
            _TABLE, sa.Column(column, sa.Float(), nullable=False, server_default=sa.text("0"))
        )
    op.execute(
        """
        UPDATE learner_kc_state AS s
        SET measured_weight = e.total
        FROM (
            SELECT learner_id, kc_id,
                   sum(coalesce((payload ->> 'weight')::float, 1.0)
                       * coalesce((payload ->> 'credit')::float, 1.0)) AS total
            FROM learning_events
            WHERE event_type = 'observation' AND kc_id IS NOT NULL
            GROUP BY learner_id, kc_id
        ) AS e
        WHERE s.learner_id = e.learner_id AND s.kc_id = e.kc_id
        """
    )


def downgrade() -> None:
    for column in (
        "inferred_weight",
        "measured_weight",
        "inferred_at",
        "combined_uncertainty",
        "combined_ability",
    ):
        op.drop_column(_TABLE, column)
