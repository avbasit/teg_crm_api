"""Async database access for Neon Postgres (SQLAlchemy 2 + asyncpg).

Local databases (localhost) get a small connection pool and no TLS; see get_engine.

Serverless notes:
    * Vercel functions are short-lived, so the app does not keep its own
      connection pool (``NullPool``). Neon's PgBouncer pooler, reached through the
      ``-pooler`` host in ``DATABASE_URL``, does the pooling instead.
    * PgBouncer in transaction mode breaks asyncpg's prepared-statement cache,
      so both caches are switched off.
    * asyncpg doesn't understand libpq URL options such as ``sslmode`` or
      ``channel_binding``. They are removed from the URL, and TLS is required
      through ``connect_args``.
"""

from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import Depends
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

_LIBPQ_ONLY_PARAMS = {"sslmode", "channel_binding", "options", "connect_timeout"}


def to_asyncpg_url(url: str) -> str:
    """Convert a libpq-style Postgres URL into one SQLAlchemy+asyncpg accepts.

    Args:
        url: URL as provided by Neon/Vercel, e.g. ``postgresql://u:p@host/db?sslmode=require``.

    Returns:
        The same URL with the ``postgresql+asyncpg`` scheme and libpq-only query
        parameters removed.
    """
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in _LIBPQ_ONLY_PARAMS]
    return urlunsplit(("postgresql+asyncpg", parts.netloc, parts.path, urlencode(query), ""))


class DatabaseNotConfiguredError(RuntimeError):
    """``DATABASE_URL`` is missing, e.g. Neon is not connected to the Vercel project."""

    def __init__(self) -> None:
        """Build the error with a message that tells the operator what to fix."""
        super().__init__(
            "DATABASE_URL is not set. Connect the Neon database to this Vercel project "
            "(Storage tab) or add DATABASE_URL to .env."
        )


@lru_cache
def get_engine() -> AsyncEngine:
    """Return the process-wide async engine (created lazily on first use).

    Raises:
        DatabaseNotConfiguredError: If no database URL is configured.
    """
    database_url = get_settings().database_url
    if database_url is None:
        raise DatabaseNotConfiguredError
    # A database on this machine (local dev / browser E2E) has no TLS and no
    # PgBouncer, so keep a small reusable pool there. In the cloud, Neon's pooler
    # does the pooling and serverless functions shouldn't hold connections.
    local = urlsplit(database_url).hostname in {"localhost", "127.0.0.1", "::1"}
    pool_options: dict[str, Any] = (
        {"pool_size": 5, "max_overflow": 5, "pool_pre_ping": False}
        if local
        else {"poolclass": NullPool}
    )
    return create_async_engine(
        to_asyncpg_url(database_url),
        **pool_options,
        connect_args={
            "ssl": False if local else "require",
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "server_settings": {"application_name": "teg-crm-api"},
        },
    )


@lru_cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the session factory bound to :func:`get_engine`."""
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency that yields one session per request.

    Commits only when the route itself calls ``commit()``; anything else is
    rolled back when the session closes. When the route gave someone a lead, their
    phones are notified once it has finished (``bell_push.push_pending``).
    """
    from app.services import bell_push  # noqa: PLC0415 - services import this module

    async with get_session_factory()() as session:
        yield session  # a route that raises doesn't come back here
        await bell_push.push_pending(session)


DbSession = Annotated[AsyncSession, Depends(get_db_session)]
"""Route parameter type for a per-request database session: ``session: DbSession``."""
