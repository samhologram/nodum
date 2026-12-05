"""Refresh local note-search vectors after writes and imports."""

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.celery import celery_app
from app.services.semantic_search_service import index_pending
from app.settings import get_settings


@celery_app.task(name="tasks.index_note_search", ignore_result=True)
def index_note_search() -> int:
    settings = get_settings()
    if not settings.OPENAI_SEMANTIC_SEARCH:
        return 0

    async def run() -> int:
        # Celery tasks open a fresh event loop for each run.
        engine = create_async_engine(settings.SQLALCHEMY_ASYNC_DATABASE_URI, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as db:
                return await index_pending(db)
        finally:
            await engine.dispose()

    return asyncio.run(run())
