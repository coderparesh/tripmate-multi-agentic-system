"""Phase 3A flight search tests. Providers are fakes; no network or live fares."""

from datetime import date, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import ValidationError

import app as app_module
import backend
import mcp_client
from services.flight_search import (
    FlightSearchRequest,
    MissingCredentialsError,
    QuotaExceededError,
    remove_price_lines,
    search_flights,
    search_link_for_trip,
)

DEPART = date.today() + timedelta(days=30)
BACK = DEPART + timedelta(days=5)


def _payload(**changes):
    return {
        "origin": "DEL",
        "destination": "NRT",
        "departure_date": DEPART.isoformat(),
        "return_date": BACK.isoformat(),
        "trip_type": "round_trip",
        **changes,
    }


def _query(url):
    return parse_qs(urlparse(url).query)["q"][0]


class FakeProvider:
    name = "Fake provider"
    data_label = "TEST_DATA"

    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, 0

    def search(self, request):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"origin": "Delhi", "destination": "São Paulo"},
        {"departure_date": date.today().isoformat()},
        {"return_date": DEPART.isoformat()},
        {"trip_type": "one_way", "return_date": None},
    ],
)
def test_valid_inputs_are_accepted(changes):
    assert FlightSearchRequest.model_validate(_payload(**changes))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"origin": ""}, "city name"),
        ({"destination": "12345"}, "city name"),
        ({"origin": "ZZQ"}, "not a known IATA"),
        ({"destination": "DEL"}, "must be different"),
        ({"departure_date": "2027-02-30"}, "valid date"),
        ({"departure_date": "next friday"}, "valid date"),
        ({"departure_date": (date.today() - timedelta(days=1)).isoformat()}, "in the past"),
        ({"return_date": (DEPART - timedelta(days=1)).isoformat()}, "earlier than"),
        ({"return_date": None}, "needs a return date"),
        ({"trip_type": "one_way"}, "cannot have a return date"),
        ({"trip_type": "multi_city"}, "round_trip"),
        ({"cabin_class": "business"}, "Extra inputs"),
    ],
)
def test_invalid_inputs_are_rejected(changes, message):
    with pytest.raises(ValidationError, match=message):
        FlightSearchRequest.model_validate(_payload(**changes))


@pytest.mark.parametrize("field", ["origin", "destination", "departure_date", "trip_type"])
def test_missing_fields_are_rejected(field):
    payload = _payload()
    del payload[field]
    with pytest.raises(ValidationError, match=field):
        FlightSearchRequest.model_validate(payload)


def _search(provider=None):
    return search_flights(FlightSearchRequest.model_validate(_payload()), provider)


def test_without_a_provider_nothing_is_invented():
    result = _search()
    assert result.data_label == "UNAVAILABLE"
    assert result.offers == [] and result.provider is None
    assert _query(result.google_flights_url) == f"Flights to NRT from DEL on {DEPART} through {BACK}"


def test_provider_offers_are_normalized_and_labelled():
    provider = FakeProvider(
        [
            {"airline": "Test Air", "flight_number": "TA1", "stops": 0, "price": 100, "currency": "USD"},
            {"airline": "No Currency Air", "price": 100},
            {"airline": "Bad Air", "stops": -1},
            {"price": 5, "currency": "USD"},
            "not an offer",
        ]
    )
    result = _search(provider)
    assert result.data_label == "TEST_DATA"
    assert [offer.airline for offer in result.offers] == ["Test Air", "No Currency Air"]
    assert result.offers[0].price == 100 and result.offers[0].provider == "Fake provider"
    assert result.offers[0].retrieved_at == result.retrieved_at
    assert result.offers[1].price is None and result.offers[0].departure_time is None


@pytest.mark.parametrize(
    ("provider", "message"),
    [
        (FakeProvider(error=MissingCredentialsError()), "no API credentials"),
        (FakeProvider(error=QuotaExceededError()), "quota is used up"),
        (FakeProvider(error=requests.Timeout()), "did not answer in time"),
        (FakeProvider(error=TimeoutError()), "did not answer in time"),
        (FakeProvider(error=RuntimeError("https://x.test?key=SECRET")), "request failed"),
        (FakeProvider(result={"error": "nope"}), "unreadable"),
        (FakeProvider(result=[]), "no flights"),
        (FakeProvider(result=[{"price": "free"}]), "no readable flights"),
    ],
)
def test_provider_failures_fall_back_without_retrying(provider, message):
    result = _search(provider)
    assert provider.calls == 1
    assert result.data_label == "UNAVAILABLE" and result.offers == []
    assert message in result.message and "SECRET" not in result.model_dump_json()
    assert result.google_flights_url.startswith("https://www.google.com/travel/flights?q=")


def test_aviationstack_quota_errors_are_not_retried():
    for text in ("usage_limit_reached: monthly quota", "function_access_restricted"):
        assert mcp_client._PERMANENT_ERROR_PATTERN.search(text)


TRIP = {"origin": "Delhi", "destination": "Tokyo", "departure_date": DEPART.isoformat()}


def test_trip_link_uses_dates_or_says_what_it_assumed():
    url, notes = search_link_for_trip({**TRIP, "duration": "6 days"}, "Plan a trip")
    assert _query(url).endswith(f"on {DEPART} through {BACK}")
    assert any("assumed from the trip length" in note for note in notes)

    url, _ = search_link_for_trip({**TRIP, "duration": "6 days"}, "One-way flight please")
    assert _query(url).endswith(f"on {DEPART} oneway")

    url, notes = search_link_for_trip({"origin": "Delhi", "destination": "Tokyo"}, "Fly")
    assert _query(url) == "Flights to Tokyo from Delhi" and "route only" in notes[0]

    assert search_link_for_trip({"destination": "Tokyo"}, "Fly")[0] is None


def test_price_lines_are_removed():
    text = "Airlines: ANA\nFare: ₹45,000\nAround 300-500 USD\nCosts $700\nDuration: 8 hours"
    assert remove_price_lines(text) == "Airlines: ANA\nDuration: 8 hours"


def test_flight_agent_shows_link_and_no_fares():
    with patch("backend.llm") as llm:
        llm.invoke.return_value = AIMessage(content="ANA flies this route.\nReturn fare INR 52,000")
        out = backend.flight_agent({"user_query": "Fly", "trip_constraints": TRIP})
    result = out["agent_outputs"]["flight_agent"]
    assert "52,000" not in result["summary"]
    assert result["google_flights_url"] in out["flight_results"]
    assert result["data_label"] == "UNAVAILABLE"


def test_search_endpoint():
    client = TestClient(app_module.app)
    ok = client.post("/api/flights/search", json=_payload()).json()
    assert ok["success"] and ok["data_label"] == "UNAVAILABLE" and ok["offers"] == []

    bad = client.post("/api/flights/search", json=_payload(return_date=None))
    assert bad.status_code == 400 and "needs a return date" in bad.json()["error"]
