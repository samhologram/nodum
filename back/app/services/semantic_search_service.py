"""Incremental indexing of note passages with the owner's OpenAI credential."""

from datetime import UTC, datetime, timedelta
from textwrap import wrap
from time import monotonic
from uuid import UUID

import httpx
from sqlalchemy import ColumnElement, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.ai import AICredential
from app.models.vaults import Note, Vault
from app.models.vaults.note import NoteSearchPassage
from app.services.embedding_service import OPENAI_EMBEDDINGS_ENDPOINT, openai_embeddings
from app.settings import get_settings

logger = get_logger("semantic_index")
_BATCH_SIZE = 64
_RETRY_DELAY = timedelta(minutes=5)
_SWEEP_BUDGET_SECONDS = 20


async def openai_key(db: AsyncSession, user_id: UUID, vault_id: UUID) -> str | None:
    # AI chat itself uses the shared search service.
    from app.services import ai_service

    enabled = await db.scalar(
        select(Vault.semantic_search_enabled).where(Vault.id == vault_id, Vault.user_id == user_id)
    )
    if not enabled:
        return None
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
    if not get_settings().OPENAI_SEMANTIC_SEARCH:
        return 0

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
            select(Note.id, Note.vault_id, Vault.user_id)
            .join(Vault, Vault.id == Note.vault_id)
            .where(
                pending_notes(),
                has_credential,
                Vault.semantic_search_enabled.is_(True),
                or_(Vault.semantic_index_retry_at.is_(None), Vault.semantic_index_retry_at <= func.now()),
            )
            .order_by(Note.updated_at.desc(), Note.id)
            .limit(limit)
        )
    ).all()
    await db.rollback()

    indexed = 0
    paused_vaults = set()
    deadline = monotonic() + _SWEEP_BUDGET_SECONDS
    async with httpx.AsyncClient(timeout=20) as client:
        for note_id, vault_id, user_id in rows:
            if monotonic() >= deadline:
                break
            if vault_id in paused_vaults:
                continue
            key = await openai_key(db, user_id, vault_id)
            if key is None:
                paused_vaults.add(vault_id)
                await _defer_vault(db, vault_id)
                continue

            source = (
                await db.execute(select(Note.title, Note.content).where(Note.id == note_id, Note.vault_id == vault_id))
            ).one_or_none()
            await db.rollback()
            if source is None:
                continue

            title, content = source
            passages = wrap(content, width=900) or [title]
            vectors = []
            try:
                for start in range(0, len(passages), _BATCH_SIZE):
                    if start:
                        key = await openai_key(db, user_id, vault_id)
                        await db.rollback()
                        if key is None:
                            break
                    inputs = [f"{title}\n{part}" for part in passages[start : start + _BATCH_SIZE]]
                    vectors.extend(await openai_embeddings(client, key, inputs))
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                logger.warning("openai_index_request_failed", vault_id=str(vault_id), status=status)
                paused_vaults.add(vault_id)
                await _defer_vault(db, vault_id)
                continue

            if len(vectors) != len(passages):
                continue

            # Recheck under the row lock after inference in case an edit,
            # deletion or another worker won the race in the meantime.
            current = (
                await db.execute(
                    select(Note.title, Note.content)
                    .join(Vault, Vault.id == Note.vault_id)
                    .where(Note.id == note_id, Note.vault_id == vault_id, Vault.semantic_search_enabled.is_(True))
                    .with_for_update(of=Note)
                )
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


async def _defer_vault(db: AsyncSession, vault_id: UUID) -> None:
    await db.execute(
        update(Vault)
        .where(Vault.id == vault_id, Vault.semantic_search_enabled.is_(True))
        .values(semantic_index_retry_at=datetime.now(UTC) + _RETRY_DELAY, updated_at=Vault.updated_at)
    )
    await db.commit()
