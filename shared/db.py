"""
Database connection and session management.

This module provides PostgreSQL connectivity for the transcription system.
It uses SQLAlchemy for ORM operations and raw SQL for queue operations
that require FOR UPDATE SKIP LOCKED.

Environment variables:
    DATABASE_URL: Full PostgreSQL connection URL
    
    Or individual components:
    POSTGRES_HOST: Database host (default: postgres.grid.local)
    POSTGRES_PORT: Database port (default: 5432)
    POSTGRES_DB: Database name (default: transcription)
    POSTGRES_USER: Database user (default: transcription)
    POSTGRES_PASSWORD: Database password (required if not using DATABASE_URL)
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _get_database_url() -> str:
    """Build database URL from environment variables."""
    # Check for full URL first
    if url := os.environ.get("DATABASE_URL"):
        return url

    # Build from components
    host = os.environ.get("POSTGRES_HOST", "postgres.grid.local")
    port = os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ.get("POSTGRES_DB", "transcription")
    user = os.environ.get("POSTGRES_USER", "transcription")
    password = os.environ.get("POSTGRES_PASSWORD", "")

    if not password:
        # Try to read from credentials file
        creds_file = Path.home() / ".config" / "grid" / "credentials.env"
        if creds_file.exists():
            for line in creds_file.read_text().splitlines():
                if line.startswith("TRANSCRIPTION_DB_PASSWORD="):
                    password = line.split("=", 1)[1].strip().strip('"\'')
                    break

    if not password:
        logger.warning("No database password configured")

    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


# ---------------------------------------------------------------------------
# Engine and Session Factory
# ---------------------------------------------------------------------------

_engine: Optional[Engine] = None
_session_factory: Optional[sessionmaker] = None


def get_engine() -> Engine:
    """Get or create the SQLAlchemy engine."""
    global _engine
    if _engine is None:
        database_url = _get_database_url()
        # Mask password in logs
        safe_url = database_url
        if "@" in safe_url:
            pre, post = safe_url.split("@", 1)
            if ":" in pre:
                proto_user = pre.rsplit(":", 1)[0]
                safe_url = f"{proto_user}:***@{post}"
        logger.info("Connecting to database: %s", safe_url)

        _engine = create_engine(
            database_url,
            poolclass=QueuePool,
            pool_size=5,
            max_overflow=10,
            pool_timeout=30,
            pool_pre_ping=True,  # Verify connections before use
            echo=os.environ.get("SQL_DEBUG", "").lower() == "true",
        )

        # Log connection events for debugging
        @event.listens_for(_engine, "connect")
        def on_connect(dbapi_conn, connection_record):
            logger.debug("Database connection established")

        @event.listens_for(_engine, "checkout")
        def on_checkout(dbapi_conn, connection_record, connection_proxy):
            logger.debug("Database connection checked out from pool")

    return _engine


def get_session_factory() -> sessionmaker:
    """Get or create the session factory."""
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(),
            expire_on_commit=False,
        )
    return _session_factory


def get_session() -> Session:
    """Create a new database session."""
    return get_session_factory()()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """
    Provide a transactional scope around a series of operations.
    
    Usage:
        with session_scope() as session:
            session.add(job)
            # Automatically commits on success, rolls back on exception
    """
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Database Initialization
# ---------------------------------------------------------------------------


def _split_sql_statements(sql: str) -> list[str]:
    """
    Split SQL into statements, respecting dollar-quoted blocks ($$..$$).
    
    PostgreSQL uses $$ for quoting function bodies which can contain semicolons.
    Naive split on ";" breaks these. This parser tracks $$ pairs and only splits
    on semicolons outside of dollar-quoted blocks.
    """
    statements = []
    current = []
    in_dollar_quote = False
    i = 0
    
    while i < len(sql):
        # Check for $$ delimiter
        if sql[i:i+2] == '$$':
            in_dollar_quote = not in_dollar_quote
            current.append('$$')
            i += 2
            continue
        
        # Check for statement terminator (only outside $$ blocks)
        if sql[i] == ';' and not in_dollar_quote:
            stmt = ''.join(current).strip()
            if stmt:
                statements.append(stmt)
            current = []
            i += 1
            continue
        
        current.append(sql[i])
        i += 1
    
    # Don't forget the last statement (may not have trailing semicolon)
    stmt = ''.join(current).strip()
    if stmt:
        statements.append(stmt)
    
    return statements


def init_db(drop_existing: bool = False) -> None:
    """
    Initialize the database schema.
    
    Args:
        drop_existing: If True, drop existing tables first (DANGEROUS!)
    """
    from shared.models import Base

    engine = get_engine()

    if drop_existing:
        logger.warning("Dropping all existing tables!")
        Base.metadata.drop_all(engine)

    logger.info("Creating database tables...")
    Base.metadata.create_all(engine)

    # Run the schema SQL for views, functions, and default data
    schema_path = Path(__file__).parent / "schema.sql"
    if schema_path.exists():
        logger.info("Running schema.sql for views and defaults...")
        schema_sql = schema_path.read_text()

        # Split SQL into statements, respecting $$ dollar-quoted blocks
        # (naive split on ";" breaks PL/pgSQL functions)
        statements = _split_sql_statements(schema_sql)

        with engine.begin() as conn:
            for statement in statements:
                statement = statement.strip()
                if not statement:
                    continue
                
                # Strip leading comment lines to find the actual SQL command
                lines = statement.split('\n')
                sql_start = None
                for line in lines:
                    stripped = line.strip()
                    if stripped and not stripped.startswith('--'):
                        sql_start = stripped.upper()
                        break
                
                # Skip if entire statement is comments
                if sql_start is None:
                    continue
                
                # Skip CREATE TABLE and CREATE INDEX (SQLAlchemy handles these)
                if sql_start.startswith("CREATE TABLE"):
                    continue
                if sql_start.startswith("CREATE INDEX"):
                    continue
                
                try:
                    conn.execute(text(statement))
                except Exception as e:
                    # Log but don't fail on duplicate objects
                    if "already exists" in str(e).lower():
                        logger.debug("Object already exists: %s", str(e)[:100])
                    else:
                        logger.warning("Schema statement failed: %s", str(e)[:200])

    logger.info("Database initialization complete")


def check_connection() -> bool:
    """Check if database is reachable."""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as e:
        logger.error("Database connection check failed: %s", e)
        return False


def close_connections() -> None:
    """Close all database connections (for shutdown)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
        _engine = None
        _session_factory = None
        logger.info("Database connections closed")
