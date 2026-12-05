"""Store the account MCP mode and expiration for OAuth grants."""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_tokens", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("mcp_oauth_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.execute("DELETE FROM api_tokens WHERE kind = 'mcp' AND expires_at IS NOT NULL")
    op.drop_column("api_tokens", "expires_at")
    op.drop_column("users", "mcp_oauth_enabled")
