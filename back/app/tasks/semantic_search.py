"""Refresh note-search vectors after writes and imports."""

import asyncio

from sqlalchemy import func, select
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
        # Keep the advisory lock on one physical PostgreSQL connection.
        # NullPool closes that connection and releases the lock on exit.
        engine = create_async_engine(settings.SQLALCHEMY_ASYNC_DATABASE_URI, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                if not await connection.scalar(select(func.pg_try_advisory_lock(func.hashtext("nodum:note-search")))):
                    return 0
                await connection.commit()
                async with AsyncSession(connection) as db:
                    return await index_pending(db)
        finally:
            await engine.dispose()

    return asyncio.run(run())
