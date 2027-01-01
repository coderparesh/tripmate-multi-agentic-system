"""Persistent weather cache in the existing PostgreSQL database.

The cache is an optimisation only: without a pool, or on any database error,
lookups miss and writes are skipped, so weather still works.
"""

import logging
from typing import Any

from psycopg.types.json import Jsonb

from database import checkpoint

logger = logging.getLogger(__name__)

_POOL_TIMEOUT_SECONDS = 5

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS weather_cache (
    cache_key    TEXT PRIMARY KEY,
    provider     TEXT NOT NULL,
    payload      JSONB NOT NULL,
    retrieved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL
)
"""


def ensure_schema(pool: Any) -> None:
    """Create the cache table if it does not exist."""
    try:
        with pool.connection(timeout=_POOL_TIMEOUT_SECONDS) as conn:
            conn.execute(_CREATE_TABLE)
    except Exception as exc:
        logger.warning("Weather cache table unavailable: %s", type(exc).__name__)


def get(key: str) -> dict[str, Any] | None:
    """Return the unexpired payload stored under ``key``, or None."""
    pool = checkpoint.get_pool()
    if pool is None:
        return None
    try:
        with pool.connection(timeout=_POOL_TIMEOUT_SECONDS) as conn:
            row = conn.execute(
                "SELECT payload FROM weather_cache WHERE cache_key = %s AND expires_at > now()",
                (key,),
            ).fetchone()
        return row["payload"] if row else None
    except Exception as exc:
        logger.warning("Weather cache read failed: %s", type(exc).__name__)
        return None


def put(key: str, provider: str, payload: dict[str, Any], ttl_seconds: int) -> None:
    """Store a provider response and drop records that have expired."""
    pool = checkpoint.get_pool()
    if pool is None or ttl_seconds <= 0:
        return
    try:
        with pool.connection(timeout=_POOL_TIMEOUT_SECONDS) as conn:
            conn.execute(
                """
                INSERT INTO weather_cache (cache_key, provider, payload, retrieved_at, expires_at)
                VALUES (%s, %s, %s, now(), now() + make_interval(secs => %s))
                ON CONFLICT (cache_key) DO UPDATE SET
                    provider = EXCLUDED.provider,
                    payload = EXCLUDED.payload,
                    retrieved_at = EXCLUDED.retrieved_at,
                    expires_at = EXCLUDED.expires_at
                """,
                (key, provider, Jsonb(payload), ttl_seconds),
            )
            conn.execute("DELETE FROM weather_cache WHERE expires_at <= now()")
    except Exception as exc:
        logger.warning("Weather cache write failed: %s", type(exc).__name__)
