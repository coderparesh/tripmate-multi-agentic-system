"""PostgreSQL connection pool and LangGraph PostgresSaver lifecycle."""

import logging
import os
from typing import Any
from urllib.parse import urlsplit

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

logger = logging.getLogger(__name__)

_pool: ConnectionPool | None = None
_checkpointer: PostgresSaver | None = None


def get_database_url() -> str:
    """Return DATABASE_URL, requiring SSL for remote hosts unless sslmode is set."""
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise ValueError(
            "DATABASE_URL is missing. "
            "Please add your PostgreSQL connection URL to .env"
        )

    # A default local PostgreSQL install has no SSL and would reject sslmode=require.
    is_local = urlsplit(database_url).hostname in {"localhost", "127.0.0.1", "::1"}
    if "sslmode=" not in database_url and not is_local:
        separator = "&" if "?" in database_url else "?"
        database_url = f"{database_url}{separator}sslmode=require"

    return database_url


def init_checkpointer() -> PostgresSaver:
    """Initialize the PostgreSQL connection pool and PostgresSaver tables."""
    global _pool, _checkpointer

    if _checkpointer is not None:
        return _checkpointer

    database_url = get_database_url()
    _pool = ConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=int(os.getenv("DB_POOL_MAX_SIZE", "5")),
        open=True,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
        },
    )
    _checkpointer = PostgresSaver(_pool)
    _checkpointer.setup()
    # Imported here because the cache reads this module's pool.
    from database.weather_cache import ensure_schema

    ensure_schema(_pool)
    from database import users

    users.ensure_schema(_pool)
    logger.info("PostgreSQL checkpointer initialized.")
    return _checkpointer


def get_pool() -> ConnectionPool | None:
    """Return the shared connection pool, or None before initialization."""
    return _pool


def get_checkpointer() -> PostgresSaver:
    """Return the active PostgresSaver, initializing lazily if needed."""
    if _checkpointer is None:
        return init_checkpointer()
    return _checkpointer


def close_checkpointer() -> None:
    """Close the PostgreSQL connection pool on application shutdown."""
    global _pool, _checkpointer
    if _pool is not None:
        try:
            _pool.close()
        except Exception as exc:
            logger.warning("Error closing PostgreSQL pool: %s", type(exc).__name__)
        finally:
            _pool = None
            _checkpointer = None


def check_database_health() -> dict[str, Any]:
    """Run a lightweight connectivity check against PostgreSQL."""
    if _pool is None:
        return {"connected": False, "status": "not_initialized"}
    try:
        with _pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"connected": True, "status": "ok"}
    except Exception as exc:
        logger.warning("Database health check failed: %s", type(exc).__name__)
        return {"connected": False, "status": "error"}
