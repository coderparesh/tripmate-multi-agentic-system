"""The real SQL, in a temporary schema that is dropped afterwards.

Skipped unless AUTH_TEST_DATABASE_URL names a PostgreSQL database.
"""

import os
import secrets

import pytest
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from database import users

URL = os.getenv("AUTH_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="AUTH_TEST_DATABASE_URL is not set")


@pytest.fixture(scope="module")
def store():
    schema = f"auth_test_{secrets.token_hex(6)}"

    def use_schema(conn):
        conn.execute(f"SET search_path TO {schema}")

    with ConnectionPool(URL, min_size=1, max_size=2, open=True,
                        kwargs={"autocommit": True, "row_factory": dict_row},
                        configure=use_schema) as pool:
        with pool.connection() as conn:
            conn.execute(f"CREATE SCHEMA {schema}")
        try:
            users.ensure_schema(pool)
            users.ensure_schema(pool)  # safe to repeat on every start
            yield users.UserStore(pool)
        finally:
            with pool.connection() as conn:
                conn.execute(f"DROP SCHEMA {schema} CASCADE")


def test_users_and_sessions(store):
    user_id = store.create_user("a@example.com", "hash")
    assert user_id and store.create_user("a@example.com", "other") is None
    assert store.find_user("a@example.com")["password_hash"] == "hash"
    store.create_session("live", user_id, "csrf", 60)
    store.create_session("old", user_id, "csrf", -1)
    assert store.get_session("live")["user_id"] == user_id
    assert store.get_session("old") is None
    store.delete_session("live")
    assert store.get_session("live") is None


def test_threads_belong_to_one_user(store):
    alice = store.create_user("alice@example.com", "hash")
    bob = store.create_user("bob@example.com", "hash")
    store.save_thread("t1", alice, {"user_query": "secret", "pending_action": "clarification"})
    store.save_thread("t1", bob, {"user_query": "stolen"})
    store.save_thread("t1", alice, {"pending_action": None})
    assert store.owns_thread("t1", alice) and not store.owns_thread("t1", bob)
    assert store.list_threads(bob, 10) == []
    assert store.list_threads(alice, 10) == [
        {"thread_id": "t1", "user_query": "secret", "pending_action": None}
    ]


def test_rate_events(store):
    assert [store.count_event("k", 60) for _ in range(3)] == [1, 2, 3]
    store.clear_events("k")
    assert store.count_event("k", 60) == 1


def test_hostile_text_is_only_data(store):
    hostile = "x'; DROP TABLE app_users; --"
    assert store.find_user(hostile) is None
    assert not store.owns_thread(hostile, 1)
    assert store.find_user("a@example.com")
