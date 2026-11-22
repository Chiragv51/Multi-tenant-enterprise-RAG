"""Async SQLAlchemy database engine and session dependency with tenant context."""

import uuid
from collections.abc import AsyncGenerator

from fastapi import HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.core.tenant import TenantContext

settings = get_settings()

engine = create_async_engine(
    settings.APP_DATABASE_URL,
    echo=settings.DEBUG,
    pool_pre_ping=True,
    pool_size=30,
    max_overflow=30,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

platform_engine = create_async_engine(
    settings.PLATFORM_DATABASE_URL,
    echo=settings.DEBUG,
    pool_pre_ping=True,
)

AsyncPlatformSessionLocal = async_sessionmaker(
    bind=platform_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def set_tenant_context(
    session: AsyncSession,
    tenant_id: uuid.UUID | str,
) -> None:
    """Set transaction-local tenant context for PostgreSQL Row-Level Security (RLS).

    Uses `SELECT set_config('app.tenant_id', :tenant_id, true)` where is_local=true
    ensures the setting is scoped strictly to the current transaction.

    Validates tenant_id format before setting to prevent SQL injection or malformed UUID errors.
    Never pass an unverified client-supplied tenant ID to this function.
    """
    if isinstance(tenant_id, str):
        try:
            parsed_id = uuid.UUID(tenant_id)
        except ValueError as err:
            raise ValueError(
                f"Invalid tenant_id format: '{tenant_id}' is not a valid UUID."
            ) from err
    elif isinstance(tenant_id, uuid.UUID):
        parsed_id = tenant_id
    else:
        raise TypeError(
            f"tenant_id must be a UUID or string, got {type(tenant_id).__name__}"
        )

    await session.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(parsed_id)},
    )


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Provide an async database session for a request without tenant context.

    Opens an explicit transaction that commits upon completion or rolls back on exception,
    ensuring that any tenant context set during pre-authentication checks is cleanly discarded.
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            yield session


async def get_current_tenant_db(
    request: Request,
) -> AsyncGenerator[AsyncSession, None]:
    """Provide a request-scoped async DB session with verified PostgreSQL RLS tenant context.

    Obtains TenantContext strictly from verified authentication (request.state.tenant_context).
    Opens an async session, begins a transaction, sets transaction-local app.tenant_id,
    and commits on successful completion or rolls back on exception.
    """
    tenant_context: TenantContext | None = getattr(
        request.state, "tenant_context", None
    )
    if not tenant_context:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authenticated tenant context is missing from request.",
        )

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_context.tenant_id)
            yield session


async def get_platform_admin_db(
    request: Request,
) -> AsyncGenerator[AsyncSession, None]:
    """Provide a database session for platform administration operations.

    Restricted strictly to authenticated platform administrators.
    Connects as `rag_platform_admin` (NOSUPERUSER, NOBYPASSRLS), which has least-privilege
    access strictly to reading and modifying the `tenants` table. It has zero access
    to documents, chunks, document_acl, or ingestion jobs.
    """
    tenant_context: TenantContext | None = getattr(
        request.state, "tenant_context", None
    )
    if not tenant_context or tenant_context.role != "platform_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform admin privileges required.",
        )

    async with AsyncPlatformSessionLocal() as session:
        async with session.begin():
            yield session


async def close_db() -> None:
    """Dispose the database connection pool during application shutdown."""
    await engine.dispose()
    await platform_engine.dispose()
