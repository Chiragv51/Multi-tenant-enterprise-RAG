"""Sanitized async database connectivity diagnostic (`python -m app.db.check_connection`)."""

from __future__ import annotations

import asyncio
import re
import sys

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.db.session import _asyncpg_engine_config

_URL_SECRET_RE = re.compile(r"://([^:@/\s]+):([^@/\s]+)@")


def _sanitize_error_message(msg: str) -> str:
    return _URL_SECRET_RE.sub(r"://\1:***@", str(msg))


async def check_app_db_connection(timeout_seconds: float = 5.0) -> int:
    """Connect using APP_DATABASE_URL, run SELECT 1, and print sanitized status."""
    settings = get_settings()
    raw_url = settings.APP_DATABASE_URL
    parsed = make_url(raw_url)
    clean_url, connect_args = _asyncpg_engine_config(raw_url)

    engine = create_async_engine(
        clean_url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    try:
        async with engine.connect() as conn:
            await asyncio.wait_for(
                conn.execute(text("SELECT 1")), timeout=timeout_seconds
            )
        print(
            f"selected_var=APP_DATABASE_URL username={parsed.username} "
            f"host={parsed.host} port={parsed.port} database={parsed.database} "
            "status=ok"
        )
        return 0
    except Exception as exc:
        print(
            f"selected_var=APP_DATABASE_URL username={parsed.username} "
            f"host={parsed.host} port={parsed.port} database={parsed.database} "
            f"status=error exception_class={type(exc).__name__} "
            f"message={_sanitize_error_message(str(exc))}"
        )
        return 1
    finally:
        await engine.dispose()


def main() -> int:
    return asyncio.run(check_app_db_connection())


if __name__ == "__main__":
    sys.exit(main())
