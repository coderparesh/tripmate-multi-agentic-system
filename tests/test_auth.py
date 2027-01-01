"""Phase 5: registration, sessions, CSRF, limits and thread ownership. Offline."""

from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

import app as app_module
import backend
from agents.supervisor import build_clarification_questions
from fake_store import FakeStore
from services import auth

pytestmark = pytest.mark.real_auth

PASSWORD = "correct-horse-battery"


@pytest.fixture
def store():
    fake = FakeStore()
    app_module.app.dependency_overrides[auth.get_store] = lambda: fake
    yield fake
    app_module.app.dependency_overrides.clear()


def _client():
    return TestClient(app_module.app, base_url="https://testserver")


def _signed_up(email="a@example.com"):
    client = _client()
    response = client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client


def test_password_is_stored_only_as_a_salted_hash(store):
    _signed_up("a@example.com")
    _signed_up("b@example.com")
    first, second = (u["password_hash"] for u in store.users.values())
    assert PASSWORD not in first and first.startswith("scrypt$") and first != second
    assert auth.verify_password(PASSWORD, first) and not auth.verify_password("wrong-password", first)
    assert not auth.verify_password(PASSWORD, "garbage")


def test_registration_rejects_duplicates_and_weak_input(store):
    _signed_up()
    client = _client()
    duplicate = client.post("/api/auth/register", json={"email": " A@Example.com ", "password": PASSWORD})
    assert duplicate.status_code == 409 and len(store.users) == 1
    for body in (
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "c@example.com", "password": "short"},
        {"email": "c@example.com", "password": "aaaaaaaaaaaaaaaa"},
        {"email": "c@example.com", "password": PASSWORD, "id": 1},
    ):
        response = client.post("/api/auth/register", json=body)
        assert response.status_code == 400, body
        assert body["password"] not in response.text


def test_session_cookie_is_protected_and_hashed_in_the_database(store):
    response = _client().post("/api/auth/register", json={"email": "a@example.com", "password": PASSWORD})
    cookie = response.headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=lax", "max-age="):
        assert flag in cookie
    token = response.cookies[auth.COOKIE_NAME]
    assert token not in store.sessions and len(store.sessions) == 1


def test_login_logout_and_invalid_credentials(store):
    _signed_up()
    client = _client()
    wrong = client.post("/api/auth/login", json={"email": "a@example.com", "password": "wrong-password!"})
    unknown = client.post("/api/auth/login", json={"email": "z@example.com", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()

    ok = client.post("/api/auth/login", json={"email": "a@example.com", "password": PASSWORD})
    token = ok.cookies[auth.COOKIE_NAME]
    assert client.get("/api/auth/me").json()["email"] == "a@example.com"
    client.headers["X-CSRF-Token"] = ok.json()["csrf_token"]
    assert client.post("/api/auth/logout").status_code == 200
    # The old token no longer works even if someone kept a copy.
    replay = _client()
    replay.cookies.set(auth.COOKIE_NAME, token)
    assert replay.get("/api/history").status_code == 401


def test_expired_sessions_are_refused(store):
    client = _signed_up()
    store.sessions = {k: (u, c, 0) for k, (u, c, _) in store.sessions.items()}
    assert client.get("/api/auth/me").status_code == 401


def test_login_attempts_are_limited(store):
    _signed_up()
    client = _client()
    body = {"email": "a@example.com", "password": "wrong-password!"}
    codes = [client.post("/api/auth/login", json=body).status_code for _ in range(7)]
    assert codes == [401] * 5 + [429] * 2
    assert client.post("/api/auth/login", json={**body, "password": PASSWORD}).status_code == 429


def test_quota_spending_requests_are_limited_per_user(store):
    client = _signed_up()
    with patch.object(auth, "HOURLY_REQUEST_LIMIT", 2), patch("services.flight_status.requests.get"):
        codes = [client.post("/api/flights/status", json={"flight_number": "x"}).status_code for _ in range(3)]
    assert codes == [400, 400, 429]


PUBLIC = {"/api/auth/register", "/api/auth/login"}


def test_every_api_route_requires_a_session(store):
    client = _client()
    routes = [r for r in app_module.app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")]
    assert len(routes) >= 13
    for route in routes:
        if route.path in PUBLIC:
            continue
        for method in route.methods:
            response = client.request(method, route.path.replace("{thread_id}", "t1"), json={})
            assert response.status_code in (401, 422), (method, route.path)
            if response.status_code == 422:  # body validation may run first
                valid = {"thread_id": "t1", "approved": True, "message": "hi"}
                assert client.request(method, route.path, json=valid).status_code == 401


def test_changes_need_the_csrf_token_and_the_same_origin(store):
    client = _signed_up()
    del client.headers["X-CSRF-Token"]
    assert client.post("/api/travel", json={"message": "hi"}).status_code == 403
    assert client.post("/api/auth/logout").status_code == 403
    client.headers["X-CSRF-Token"] = "wrong"
    assert client.post("/api/travel", json={"message": "hi"}).status_code == 403

    other = _client().post(
        "/api/auth/login",
        json={"email": "a@example.com", "password": PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert other.status_code == 403


@contextmanager
def _workflow():
    """The real graph with mocked providers, pausing first for clarification."""
    backend.set_travel_graph(backend.graph.compile(checkpointer=MemorySaver()))
    selected = ["flight_agent", "itinerary_agent"]
    supervisor = {
        "selected_agents": selected,
        "trip_constraints": {"destination": "Tokyo"},
        "clarification_required": True,
        "clarification_questions": build_clarification_questions({"destination": "Tokyo"}, selected),
        "agent_execution_status": {"supervisor": "completed"},
    }
    with (
        patch("backend.input_guardrail_node", return_value={"guardrail_allowed": True}),
        patch("backend.supervisor_node", return_value=supervisor),
        patch("backend.llm") as llm,
    ):
        llm.with_structured_output.side_effect = RuntimeError("offline")
        llm.invoke.return_value = AIMessage(content="Private plan for user A")
        try:
            yield
        finally:
            backend.set_travel_graph(None)


ANSWERS = {"dates": "tomorrow for 5 days", "origin": "Delhi"}


def test_one_user_cannot_reach_anothers_thread_at_any_stage(store):
    with _workflow():
        alice, bob = _signed_up("alice@example.com"), _signed_up("bob@example.com")
        thread = alice.post("/api/travel", json={"message": "Alice secret trip"}).json()["thread_id"]

        def bob_is_refused():
            attempts = [
                bob.get(f"/api/travel/{thread}"),
                bob.get("/api/agents/status", params={"thread_id": thread}),
                bob.post("/api/travel/clarify", json={"thread_id": thread, "answers": ANSWERS}),
                bob.post("/api/travel/approve", json={"thread_id": thread, "approved": True}),
                bob.post("/api/travel/approve",
                         json={"thread_id": thread, "approved": False, "feedback": "change"}),
                bob.post("/api/travel", json={"message": "continue", "thread_id": thread}),
            ]
            assert [r.status_code for r in attempts] == [404] * 6
            assert all("Alice" not in r.text and "Private plan" not in r.text for r in attempts)
            assert bob.get("/api/history").json()["history"] == []

        bob_is_refused()  # while waiting for clarification
        draft = alice.post("/api/travel/clarify", json={"thread_id": thread, "answers": ANSWERS}).json()
        assert draft["requires_approval"] is True
        bob_is_refused()  # while waiting for approval
        final = alice.post("/api/travel/approve", json={"thread_id": thread, "approved": True}).json()
        assert final["approved"] is True
        bob_is_refused()  # once completed, which is what PDF export reads

        history = alice.get("/api/history").json()["history"]
        assert [(h["thread_id"], h["user_query"]) for h in history] == [(thread, "Alice secret trip")]
        assert history[0]["pending_action"] is None and history[0]["approved"] is True
        assert alice.get(f"/api/travel/{thread}").json()["answer"] == "Private plan for user A"


def test_threads_without_an_owner_are_inaccessible(store):
    with _workflow():
        backend.run_travel_agent("Historical trip", thread_id="user_old")
        client = _signed_up()
        assert client.get("/api/travel/user_old").status_code == 404
        response = client.post("/api/travel/clarify", json={"thread_id": "user_old", "skip": True})
        assert response.status_code == 404
