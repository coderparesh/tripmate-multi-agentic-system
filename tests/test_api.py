"""FastAPI endpoint tests with mocked database and graph execution."""

from unittest.mock import patch

from fastapi.testclient import TestClient

import app


def _client_ctx():
    return (
        patch("app.init_backend"),
        patch("app.shutdown_backend"),
        patch("app.check_database_health", return_value={"connected": True, "status": "ok"}),
    )


def test_health_endpoint():
    p1, p2, p3 = _client_ctx()
    with p1, p2, p3:
        with TestClient(app.app) as client:
            res = client.get("/health")
            assert res.status_code == 200
            data = res.json()
            assert data["status"] == "ok"
            assert data["database"]["connected"] is True
            assert "observability" in data


def test_empty_message_returns_400():
    p1, p2, p3 = _client_ctx()
    with p1, p2, p3:
        with TestClient(app.app) as client:
            res = client.post("/api/travel", json={"message": "   "})
            assert res.status_code == 400
            assert res.json()["success"] is False


def test_valid_travel_and_approve_endpoints():
    p1, p2, p3 = _client_ctx()
    draft_payload = {
        "thread_id": "user_test123",
        "answer": "Draft itinerary",
        "itinerary": "Draft itinerary",
        "requires_approval": True,
        "selected_agents": ["itinerary_agent"],
        "revision_count": 0,
    }
    final_payload = {
        "thread_id": "user_test123",
        "answer": "Final itinerary",
        "itinerary": "Draft itinerary",
        "requires_approval": False,
        "approved": True,
        "revision_count": 0,
    }

    with (
        p1,
        p2,
        p3,
        patch("app.run_travel_agent", return_value=draft_payload),
        patch("app.resume_travel_agent", return_value=final_payload),
    ):
        with TestClient(app.app) as client:
            r1 = client.post("/api/travel", json={"message": "Plan a trip to Japan"})
            assert r1.status_code == 200
            assert r1.json()["requires_approval"] is True

            # Rejection without feedback must return 400
            r_bad = client.post(
                "/api/travel/approve",
                json={"thread_id": "user_test123", "approved": False, "feedback": ""},
            )
            assert r_bad.status_code == 400

            r2 = client.post(
                "/api/travel/approve",
                json={"thread_id": "user_test123", "approved": True, "feedback": ""},
            )
            assert r2.status_code == 200
            assert r2.json()["approved"] is True


def test_invalid_thread_id_returns_404_and_409():
    p1, p2, p3 = _client_ctx()
    with (
        p1,
        p2,
        p3,
        patch("app.get_thread_state", return_value=None),
        patch("app.resume_travel_agent", side_effect=ValueError("Thread 'missing' was not found.")),
    ):
        with TestClient(app.app) as client:
            r_get = client.get("/api/travel/missing")
            assert r_get.status_code == 404

            r_app = client.post(
                "/api/travel/approve",
                json={"thread_id": "missing", "approved": True, "feedback": ""},
            )
            assert r_app.status_code == 409


def test_agents_status_and_history_endpoints():
    p1, p2, p3 = _client_ctx()
    with (
        p1,
        p2,
        p3,
        patch("app.list_thread_history", return_value=[{"thread_id": "t1", "user_query": "Japan"}]),
    ):
        with TestClient(app.app) as client:
            r_status = client.get("/api/agents/status")
            assert r_status.status_code == 200
            assert "supervisor" in r_status.json()["agents"]

            r_hist = client.get("/api/history")
            assert r_hist.status_code == 200
            assert len(r_hist.json()["history"]) == 1
