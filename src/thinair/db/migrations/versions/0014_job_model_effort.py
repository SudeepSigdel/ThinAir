"""the model and effort level picked for an agent job (Job.model, Job.effort)

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-28 12:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("job", schema=None) as batch_op:
        batch_op.add_column(sa.Column("model", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("effort", sa.String(), nullable=True))


def downgrade() -> None:
    # In place, not by rebuilding `job`: that fails while other tables' rows point at it.
    op.drop_column("job", "effort")
    op.drop_column("job", "model")
