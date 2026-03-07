"""Database connection and query utilities using asyncpg."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from uuid import UUID

import asyncpg

from broker.config import get_settings
from broker.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = get_logger(__name__)

# Global connection pool (type: asyncpg.Pool)
_pool: asyncpg.Pool | None = None  # type: ignore[type-arg]


async def init_pool() -> asyncpg.Pool:  # type: ignore[type-arg]
    """Initialize the database connection pool.

    Call this once at application startup.
    """
    global _pool  # noqa: PLW0603

    if _pool is not None:
        return _pool

    settings = get_settings()
    dsn = str(settings.database_url)

    logger.info(
        "Connecting to database", dsn=dsn.rsplit("@", maxsplit=1)[-1]
    )  # Log without password

    _pool = await asyncpg.create_pool(
        dsn,
        min_size=settings.database_pool_min,
        max_size=settings.database_pool_max,
        command_timeout=60,
        # Register UUID codec
        init=_init_connection,
    )

    logger.info("Database pool initialized", min_size=settings.database_pool_min)
    return _pool


async def _init_connection(conn: asyncpg.Connection) -> None:  # type: ignore[type-arg]
    """Initialize each connection with custom type codecs."""
    # asyncpg handles UUID natively, but we can add custom codecs here if needed
    await conn.set_type_codec(
        "uuid",
        encoder=str,
        decoder=lambda x: UUID(x) if x else None,
        schema="pg_catalog",
    )


async def close_pool() -> None:
    """Close the database connection pool.

    Call this at application shutdown.
    """
    global _pool  # noqa: PLW0603

    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("Database pool closed")


def get_pool() -> asyncpg.Pool:  # type: ignore[type-arg]
    """Get the database connection pool.

    Raises:
        RuntimeError: If pool is not initialized
    """
    if _pool is None:
        raise RuntimeError("Database pool not initialized. Call init_pool() first.")
    return _pool


@asynccontextmanager
async def get_connection() -> AsyncIterator[asyncpg.Connection]:  # type: ignore[type-arg]
    """Get a database connection from the pool.

    Usage:
        async with get_connection() as conn:
            await conn.fetch("SELECT * FROM files")
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        yield conn


@asynccontextmanager
async def get_transaction() -> AsyncIterator[asyncpg.Connection]:  # type: ignore[type-arg]
    """Get a database connection with an active transaction.

    Usage:
        async with get_transaction() as conn:
            await conn.execute("INSERT INTO files ...")
            await conn.execute("INSERT INTO job_metadata ...")
            # Auto-commits on success, rolls back on exception
    """
    async with get_connection() as conn, conn.transaction():
        yield conn


async def check_connection() -> bool:
    """Check if database is reachable.

    Returns:
        True if connection successful, False otherwise
    """
    try:
        async with get_connection() as conn:
            await conn.fetchval("SELECT 1")
        return True
    except Exception as e:
        logger.warning("Database connection check failed", error=str(e))
        return False


async def fetch_one(
    query: str,
    *args: Any,
) -> asyncpg.Record | None:
    """Execute a query and return a single row.

    Args:
        query: SQL query with $1, $2, etc. placeholders
        *args: Query parameters

    Returns:
        Single record or None if not found
    """
    async with get_connection() as conn:
        return await conn.fetchrow(query, *args)


async def fetch_all(
    query: str,
    *args: Any,
) -> list[asyncpg.Record]:
    """Execute a query and return all rows.

    Args:
        query: SQL query with $1, $2, etc. placeholders
        *args: Query parameters

    Returns:
        List of records
    """
    async with get_connection() as conn:
        return await conn.fetch(query, *args)


async def execute(
    query: str,
    *args: Any,
) -> str:
    """Execute a query without returning results.

    Args:
        query: SQL query with $1, $2, etc. placeholders
        *args: Query parameters

    Returns:
        Command status string (e.g., "INSERT 0 1")
    """
    async with get_connection() as conn:
        return await conn.execute(query, *args)


async def fetch_val(
    query: str,
    *args: Any,
    column: int = 0,
) -> Any:
    """Execute a query and return a single value.

    Args:
        query: SQL query with $1, $2, etc. placeholders
        *args: Query parameters
        column: Column index to return (default 0)

    Returns:
        Single value or None
    """
    async with get_connection() as conn:
        return await conn.fetchval(query, *args, column=column)
