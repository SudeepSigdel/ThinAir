"""A pull request job's chosen branch name."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job", sa.Column("pr_branch", sa.String(), nullable=True))


def downgrade() -> None:
    # In place, not by rebuilding `job`: that fails while other tables' rows point at it.
    op.drop_column("job", "pr_branch")
