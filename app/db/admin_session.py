"""app/db/admin_session.py — Dedicated elevated administrative database session.

SECURITY NOTICE:
This module connects using `settings.DATABASE_URL` as `rag_user` (superuser/table owner
with BYPASSRLS). It is strictly intended for schema migrations, database seeding,
and administrative maintenance tasks.

Under no circumstances should this module or `AsyncAdminSessionLocal` be imported or
used by tenant-facing runtime request handlers or normal API routes.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings

settings = get_settings()

admin_engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    pool_pre_ping=True,
)

AsyncAdminSessionLocal = async_sessionmaker(
    bind=admin_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def close_admin_db() -> None:
    """Dispose the admin engine connection pool."""
    await admin_engine.dispose()
