"""Store explicit vault opt-in and indexing retry time."""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "vaults", sa.Column("semantic_search_enabled", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column("vaults", sa.Column("semantic_index_retry_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("vaults", "semantic_index_retry_at")
    op.drop_column("vaults", "semantic_search_enabled")
