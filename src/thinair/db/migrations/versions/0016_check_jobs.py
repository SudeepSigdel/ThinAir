"""check jobs: the JobKind value "CHECK" and Job.new_dependencies

Downgrading deletes check jobs: an older server cannot read their kind.

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE jobkind ADD VALUE IF NOT EXISTS 'CHECK'")
    # In place: rebuilding `job` fails on a database that already has task history.
    op.add_column(
        "job",
        sa.Column("new_dependencies", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    kind = "kind::text" if op.get_bind().dialect.name == "postgresql" else "kind"
    checks = f"SELECT id FROM job WHERE {kind} = 'CHECK'"  # noqa: S608
    for table in ("jobevent", "jobresult"):
        op.execute(f"DELETE FROM {table} WHERE job_id IN ({checks})")  # noqa: S608
    op.execute(f"DELETE FROM job WHERE {kind} = 'CHECK'")  # noqa: S608
    # In place, not by rebuilding `job`: that fails while other tables' rows point at it.
    op.drop_column("job", "new_dependencies")
