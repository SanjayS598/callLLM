"""repositories"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("repository", sa.String(length=200), nullable=True))
    op.add_column("goals", sa.Column("publish", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("goals", "publish")
    op.drop_column("workspaces", "repository")
