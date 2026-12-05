"""Store semantic search passages, vault opt-in and retry time."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import UUID

revision = "0024"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "note_search_passages",
        sa.Column("note_id", UUID(as_uuid=True), sa.ForeignKey("notes.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("passage", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
    )
    op.execute("""
        CREATE FUNCTION invalidate_note_search_passages() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM note_search_passages WHERE note_id = NEW.id;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER invalidate_note_search_passages
        AFTER UPDATE OF title, content ON notes
        FOR EACH ROW WHEN (OLD.title IS DISTINCT FROM NEW.title OR OLD.content IS DISTINCT FROM NEW.content)
        EXECUTE FUNCTION invalidate_note_search_passages()
    """)

    op.add_column(
        "vaults", sa.Column("semantic_search_enabled", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column("vaults", sa.Column("semantic_index_retry_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("DROP TRIGGER invalidate_note_search_passages ON notes")
    op.execute("DROP FUNCTION invalidate_note_search_passages()")
    op.drop_table("note_search_passages")
    op.drop_column("vaults", "semantic_index_retry_at")
    op.drop_column("vaults", "semantic_search_enabled")
