"""Phase 3B flight status tests. All HTTP is mocked; no quota is used."""

import logging
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from pydantic import ValidationError

import app as app_module
import backend
import mcp_client
from services.flight_status import (
    FlightStatusRequest,
    detect_status_query,
    format_status,
    get_flight_status,
)

SECRET = "test-secret-key-123"


def _row(number="AI306", day="2027-01-01", **changes):
    return {
        "flight_date": day,
        "flight_status": "active",
        "airline": {"name": "Air India"},
        "flight": {"iata": number},
        "departure": {
            "airport": "Indira Gandhi",
            "iata": "DEL",
            "timezone": "Asia/Kolkata",
            "scheduled": f"{day}T21:10:00+00:00",
            "estimated": f"{day}T21:30:00+00:00",
            "actual": None,
        },
        "arrival": {"airport": "empty", "iata": "NRT", "scheduled": f"{day}T08:00:00+00:00"},
        **changes,
    }


def _response(payload, status=200):
    response = MagicMock(status_code=status)
    if isinstance(payload, Exception):
        response.json.side_effect = payload
    else:
        response.json.return_value = payload
    return response


@pytest.fixture
def api():
    with (
        patch.object(mcp_client, "AVIATION_STACK_API_KEY", SECRET),
        patch("services.flight_status.requests.get") as get,
    ):
        get.return_value = _response({"data": [_row()]})
        yield get


def _status(number="AI306", day=None):
    return get_flight_status(FlightStatusRequest(flight_number=number, flight_date=day))


def test_valid_flight_returns_only_supplied_fields(api):
    result = _status("ai 306")
    assert (result.data_label, result.outcome) == ("LIVE_API", "found")
    record = result.records[0]
    assert record.airline == "Air India" and record.status == "active"
    assert record.scheduled_departure == "2027-01-01 21:10"
    assert record.estimated_departure == "2027-01-01 21:30"
    assert record.actual_departure is None and record.actual_arrival is None
    assert record.arrival_airport is None  # "empty" is a provider placeholder
    api.assert_called_once()
    assert api.call_args.kwargs["params"]["flight_iata"] == "AI306"
    assert "flight_date" not in api.call_args.kwargs["params"]
    assert api.call_args.kwargs["timeout"] == 10
    text = format_status(result)
    assert "actual" not in text and "time zone not verified" in text
    assert "local time" not in text


@pytest.mark.parametrize("number", ["", "AI", "306", "12345", "AIR INDIA", "AI30600"])
def test_invalid_flight_numbers_are_rejected_without_a_request(api, number):
    with pytest.raises(ValidationError):
        FlightStatusRequest(flight_number=number)
    api.assert_not_called()


def test_date_is_matched_locally(api):
    api.return_value = _response({"data": [_row(day="2026-12-31"), _row(day="2027-01-01")]})
    assert [r.flight_date for r in _status(day=date(2026, 12, 31)).records] == ["2026-12-31"]
    missed = _status(day=date(2027, 1, 5))
    assert missed.outcome == "no_match" and "2026-12-31, 2027-01-01" in missed.message


def test_missing_key_makes_no_request(api):
    with patch.object(mcp_client, "AVIATION_STACK_API_KEY", None):
        result = _status()
    assert (result.data_label, result.outcome) == ("UNAVAILABLE", "missing_credentials")
    api.assert_not_called()


def _error(code, status):
    return _response({"error": {"code": code, "message": "no"}}, status)


@pytest.mark.parametrize(
    ("reply", "label", "outcome"),
    [
        (_error("usage_limit_reached", 429), "UNAVAILABLE", "quota_exhausted"),
        (_error("rate_limit_reached", 429), "UNAVAILABLE", "quota_exhausted"),
        (_response({}, 429), "UNAVAILABLE", "quota_exhausted"),
        (_error("function_access_restricted", 403), "UNAVAILABLE", "restricted"),
        (_error("invalid_access_key", 401), "UNAVAILABLE", "missing_credentials"),
        (_error("something_new", 500), "ERROR", "api_error"),
        (_response(ValueError("not json"), 502), "ERROR", "api_error"),
        (_response({"data": []}), "UNAVAILABLE", "no_match"),
        (_response({"data": [_row("XY1")]}), "UNAVAILABLE", "no_match"),
        (_response(ValueError("not json")), "ERROR", "malformed_response"),
        (_response({"data": "nope"}), "ERROR", "malformed_response"),
        (_response([1, 2]), "ERROR", "malformed_response"),
        (_response({"data": [{}, "junk"]}), "ERROR", "malformed_response"),
    ],
)
def test_failures_are_distinguished_and_never_retried(api, reply, label, outcome):
    api.return_value = reply
    result = _status()
    assert (result.data_label, result.outcome, result.records) == (label, outcome, [])
    api.assert_called_once()


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (requests.Timeout(), "timeout"),
        (requests.ConnectionError(f"url?access_key={SECRET}"), "api_error"),
    ],
)
def test_network_failures_do_not_leak_the_key(api, caplog, error, outcome):
    api.side_effect = error
    result = _status()
    assert (result.data_label, result.outcome) == ("ERROR", outcome)
    assert SECRET not in caplog.text + result.model_dump_json()
    api.assert_called_once()


def test_debug_logging_of_urls_is_redacted(caplog):
    with caplog.at_level(logging.DEBUG, logger="urllib3.connectionpool"):
        logging.getLogger("urllib3.connectionpool").debug(
            '"GET %s"', f"/v1/flights?access_key={SECRET}&limit=10"
        )
    assert SECRET not in caplog.text and "[REDACTED]" in caplog.text


@pytest.mark.parametrize(
    ("text", "number", "status_only"),
    [
        ("What is the status of AI306?", "AI306", True),
        ("Is 6E 2341 delayed today?", "6E2341", True),
        ("track flight ai306", "AI306", True),
        ("Plan a trip to Tokyo and check whether AI306 is on time", "AI306", False),
    ],
)
def test_status_questions_are_detected(text, number, status_only):
    query = detect_status_query(text)
    assert (query.request.flight_number, query.status_only) == (number, status_only)


@pytest.mark.parametrize(
    "text",
    ["Plan a trip in 5 days", "Flights from Delhi to Tokyo", "Is my flight delayed?",
     "What is my visa status in 2027?"],
)
def test_other_questions_are_not_status_lookups(text):
    assert detect_status_query(text) is None


def test_status_question_ends_at_the_flight_agent_without_llm_or_approval(api):
    backend.set_travel_graph(backend.graph.compile(checkpointer=MemorySaver()))
    allowed = {"guardrail_allowed": True, "agent_execution_status": {"input_guardrail": "completed"}}
    try:
        with (
            patch("backend.input_guardrail_node", return_value=allowed),
            patch("backend.llm") as llm,
        ):
            result = backend.run_travel_agent("Status of AI306")
    finally:
        backend.set_travel_graph(None)
    assert llm.mock_calls == []
    assert result["requires_approval"] is False and result["pending_action"] is None
    assert result["selected_agents"] == ["flight_agent"]
    assert "LIVE_API" in result["answer"] and "21:10" in result["answer"]
    assert result["agent_execution_status"]["final_agent"] == "skipped"
    api.assert_called_once()


def test_status_endpoint(api):
    client = TestClient(app_module.app)
    ok = client.post("/api/flights/status", json={"flight_number": "AI306"}).json()
    assert ok["success"] and ok["data_label"] == "LIVE_API" and SECRET not in str(ok)
    bad = client.post("/api/flights/status", json={"flight_number": "nope"})
    assert bad.status_code == 400 and "IATA flight number" in bad.json()["error"]
