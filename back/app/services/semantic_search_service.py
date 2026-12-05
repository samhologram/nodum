"""Incremental indexing of note passages with the owner's OpenAI credential."""

from textwrap import wrap
from uuid import UUID

import httpx
from sqlalchemy import ColumnElement, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.ai import AICredential
from app.models.vaults import Note, Vault
from app.models.vaults.note import NoteSearchPassage
from app.services.embedding_service import OPENAI_EMBEDDINGS_ENDPOINT, openai_embeddings

logger = get_logger("semantic_index")
_BATCH_SIZE = 64


async def openai_key(db: AsyncSession, user_id: UUID, vault_id: UUID) -> str | None:
    # AI chat itself uses the shared search service.
    from app.services import ai_service

    result = await ai_service.resolve(db, user_id, provider="openai", vault_id=vault_id)
    if result.data is None:
        return None
    credential, key = result.data
    if credential.base_url and credential.base_url.rstrip("/") != OPENAI_EMBEDDINGS_ENDPOINT:
        return None
    return key


def pending_notes() -> ColumnElement[bool]:
    return ~select(NoteSearchPassage.note_id).where(NoteSearchPassage.note_id == Note.id).exists()


async def index_pending(db: AsyncSession, limit: int = 40) -> int:
    """Fill missing embeddings, including notes imported before this feature."""
    has_credential = (
        select(AICredential.id)
        .where(
            AICredential.user_id == Vault.user_id,
            AICredential.provider == "openai",
            or_(
                AICredential.base_url.is_(None),
                AICredential.base_url.in_(("", OPENAI_EMBEDDINGS_ENDPOINT, f"{OPENAI_EMBEDDINGS_ENDPOINT}/")),
            ),
            or_(AICredential.vault_id.is_(None), AICredential.vault_id == Vault.id),
        )
        .exists()
    )
    rows = (
        await db.execute(
            select(Note.id, Note.title, Note.content, Note.vault_id, Vault.user_id)
            .join(Vault, Vault.id == Note.vault_id)
            .where(pending_notes(), has_credential)
            .order_by(Note.updated_at.desc(), Note.id)
            .limit(limit)
        )
    ).all()
    await db.rollback()

    indexed = 0
    failed_vaults = set()
    async with httpx.AsyncClient(timeout=20) as client:
        for note_id, title, content, vault_id, user_id in rows:
            if vault_id in failed_vaults:
                continue
            key = await openai_key(db, user_id, vault_id)
            await db.rollback()
            if not key:
                failed_vaults.add(vault_id)
                continue

            passages = wrap(content, width=900) or [title]
            vectors = []
            try:
                for start in range(0, len(passages), _BATCH_SIZE):
                    inputs = [f"{title}\n{part}" for part in passages[start : start + _BATCH_SIZE]]
                    vectors.extend(await openai_embeddings(client, key, inputs))
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                logger.warning("openai_index_request_failed", vault_id=str(vault_id), status=status)
                failed_vaults.add(vault_id)
                continue

            # Recheck under the row lock after inference in case an edit,
            # deletion or another worker won the race in the meantime.
            current = (
                await db.execute(select(Note.title, Note.content).where(Note.id == note_id).with_for_update())
            ).one_or_none()
            if current == (title, content) and await db.scalar(select(pending_notes()).where(Note.id == note_id)):
                await db.execute(
                    insert(NoteSearchPassage),
                    [
                        {"note_id": note_id, "position": position, "passage": passage, "embedding": vector}
                        for position, (passage, vector) in enumerate(zip(passages, vectors, strict=True))
                    ],
                )
                indexed += 1
            await db.commit()
    return indexed
