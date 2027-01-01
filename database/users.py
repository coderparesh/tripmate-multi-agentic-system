"""Accounts, login sessions and travel-thread ownership in the existing PostgreSQL database.

These ``app_`` tables are separate from LangGraph's checkpoint tables. A thread
with no row in ``app_travel_threads`` has no owner and nobody can open it.
"""

from typing import Any

from psycopg.types.json import Jsonb

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS app_users (
        id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        email         TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS app_sessions (
        token_hash TEXT PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        csrf_token TEXT NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS app_travel_threads (
        thread_id  TEXT PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        summary    JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS app_travel_threads_user
    ON app_travel_threads (user_id, updated_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS app_rate_events (
        bucket     TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS app_rate_events_bucket ON app_rate_events (bucket, created_at)
    """,
)


def ensure_schema(pool: Any) -> None:
    """Create the tables if missing. Errors propagate: without them nothing is protected."""
    with pool.connection() as conn:
        for statement in _SCHEMA:
            conn.execute(statement)


class UserStore:
    """Every query is parameterised; thread queries are always filtered by user."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def _one(self, sql: str, params: tuple) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            return conn.execute(sql, params).fetchone()

    def _run(self, sql: str, params: tuple = ()) -> None:
        with self._pool.connection() as conn:
            conn.execute(sql, params)

    def create_user(self, email: str, password_hash: str) -> int | None:
        """Return the new id, or None if the email is already registered."""
        row = self._one(
            "INSERT INTO app_users (email, password_hash) VALUES (%s, %s) "
            "ON CONFLICT (email) DO NOTHING RETURNING id",
            (email, password_hash),
        )
        return row["id"] if row else None

    def find_user(self, email: str) -> dict[str, Any] | None:
        return self._one("SELECT id, email, password_hash FROM app_users WHERE email = %s", (email,))

    def create_session(self, token_hash: str, user_id: int, csrf_token: str, ttl_seconds: int) -> None:
        self._run("DELETE FROM app_sessions WHERE expires_at <= now()")
        self._run(
            "INSERT INTO app_sessions (token_hash, user_id, csrf_token, expires_at) "
            "VALUES (%s, %s, %s, now() + make_interval(secs => %s))",
            (token_hash, user_id, csrf_token, ttl_seconds),
        )

    def get_session(self, token_hash: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT u.id AS user_id, u.email, s.csrf_token FROM app_sessions s "
            "JOIN app_users u ON u.id = s.user_id "
            "WHERE s.token_hash = %s AND s.expires_at > now()",
            (token_hash,),
        )

    def delete_session(self, token_hash: str) -> None:
        self._run("DELETE FROM app_sessions WHERE token_hash = %s", (token_hash,))

    def count_event(self, bucket: str, window_seconds: int) -> int:
        """Record an event and return how many this bucket has had in the window."""
        self._run("DELETE FROM app_rate_events WHERE created_at < now() - interval '1 day'")
        self._run("INSERT INTO app_rate_events (bucket) VALUES (%s)", (bucket,))
        row = self._one(
            "SELECT count(*) AS total FROM app_rate_events "
            "WHERE bucket = %s AND created_at > now() - make_interval(secs => %s)",
            (bucket, window_seconds),
        )
        return row["total"]

    def clear_events(self, bucket: str) -> None:
        self._run("DELETE FROM app_rate_events WHERE bucket = %s", (bucket,))

    def save_thread(self, thread_id: str, user_id: int, summary: dict[str, Any]) -> None:
        """Claim a new thread or update the caller's own. Another user's row is never changed."""
        self._run(
            "INSERT INTO app_travel_threads AS t (thread_id, user_id, summary) VALUES (%s, %s, %s) "
            "ON CONFLICT (thread_id) DO UPDATE SET "
            # Merged, so keys a later step omits (the request text) are kept.
            "summary = t.summary || EXCLUDED.summary, updated_at = now() "
            "WHERE t.user_id = EXCLUDED.user_id",
            (thread_id, user_id, Jsonb(summary)),
        )

    def owns_thread(self, thread_id: str, user_id: int) -> bool:
        return self._one(
            "SELECT 1 AS found FROM app_travel_threads WHERE thread_id = %s AND user_id = %s",
            (thread_id, user_id),
        ) is not None

    def list_threads(self, user_id: int, limit: int) -> list[dict[str, Any]]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT thread_id, summary FROM app_travel_threads WHERE user_id = %s "
                "ORDER BY updated_at DESC LIMIT %s",
                (user_id, limit),
            ).fetchall()
        return [{**row["summary"], "thread_id": row["thread_id"]} for row in rows]
