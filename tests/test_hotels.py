"""Phase 4 hotel search tests. Web search and StayingAPI are mocked; no credits are used."""

from datetime import date, timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import ValidationError

import app as app_module
import backend
from services.hotel_search import (
    HotelSearchRequest,
    build_query,
    format_hotels,
    google_hotels_url,
    request_from_trip,
    search_hotels,
)

IN = date.today() + timedelta(days=30)
OUT = IN + timedelta(days=4)
SECRET = "stay_live_secret123"

ITEMS = [
    {
        "title": "10 Best Hotels in Tokyo",
        "url": "https://guide.example/best",
        "content": "Stay at Park Hyatt Tokyo from USD 602 a night. Andaz Tokyo is calm.",
    },
    {
        "title": "Park Hyatt Tokyo - Reviews",
        "url": "https://www.booking.com/hotel/jp/park-hyatt.html",
        "content": "A hotel in Shinjuku, Tokyo.",
    },
    {"title": "Ramen shops", "url": "https://food.example/ramen", "content": "Noodles in Tokyo."},
    {"title": "Paris hotels", "url": "https://guide.example/paris", "content": "Hotels of Paris."},
    {
        "title": "Same guide again",
        "url": "https://www.guide.example/best/?utm=1",
        "content": "Hotels in Tokyo.",
    },
]


def _request(**changes):
    return HotelSearchRequest(
        **{"destination": "Tokyo", "check_in": IN, "check_out": OUT, "guests": 2, **changes}
    )


def _extract(_items):
    return [
        {"name": "Park Hyatt Tokyo", "source": 0},
        {"name": "Andaz Tokyo", "source": 0},
        {"name": "Invented Grand Hotel", "source": 0},
        {"name": "10 Best Hotels in Tokyo", "source": 0},
        {"name": "Andaz Tokyo", "source": 99},
    ]


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    monkeypatch.delenv("STAY_API_KEY", raising=False)


def _search(items=ITEMS, **kwargs):
    return search_hotels(_request(), web_search=lambda _q: items, **kwargs)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"destination": ""}, "city or area"),
        ({"check_in": date.today() - timedelta(days=1)}, "in the past"),
        ({"check_out": IN}, "after check-in"),
        ({"check_out": None}, "both check-in and check-out"),
        ({"check_out": IN + timedelta(days=40)}, "at most 30"),
        ({"check_in": "2027-02-30"}, "valid date"),
        ({"guests": 0}, "greater than or equal to 1"),
        ({"guests": 31}, "less than or equal to 30"),
        ({"rooms": 3}, "more rooms than guests"),
        ({"max_price_per_night": 100}, "needs a currency"),
        ({"children": 2}, "Extra inputs"),
    ],
)
def test_invalid_searches_are_rejected(changes, message):
    with pytest.raises(ValidationError, match=message):
        _request(**changes)


def test_missing_destination_is_rejected():
    with pytest.raises(ValidationError, match="destination"):
        HotelSearchRequest(check_in=IN, check_out=OUT)


def test_query_and_link_carry_the_search_details():
    search = _request(rooms=1, preferences="quiet, near a station", budget="150000 INR")
    query = build_query(search)
    for part in ("Tokyo", str(IN), str(OUT), "2 guest(s)", "1 room(s)", "quiet", "150000 INR"):
        assert part in query
    url = google_hotels_url(search)
    assert parse_qs(urlparse(url).query)["q"] == [f"hotels in Tokyo from {IN} to {OUT}"]
    undated = google_hotels_url(HotelSearchRequest(destination="Tokyo"))
    assert parse_qs(urlparse(undated).query)["q"] == ["hotels in Tokyo"]


def test_trip_details_become_a_search():
    search = request_from_trip(
        {"departure_date": IN.isoformat(), "duration": "5 days", "number_of_travelers": 3},
        "Tokyo",
        "Tokyo with 2 rooms",
    )
    assert (search.check_out, search.guests, search.rooms) == (OUT, 3, 2)
    past = request_from_trip({"departure_date": "2020-01-01", "duration": "5 days"}, "Tokyo", "")
    assert past.check_in is None and past.check_out is None


def test_web_results_are_filtered_deduplicated_and_never_priced():
    result = _search(extract=_extract)
    assert result.data_label == "WEB_SEARCH"
    assert [h.hotel_name for h in result.hotels] == ["Park Hyatt Tokyo", "Andaz Tokyo"]
    park = result.hotels[0]
    assert park.source_urls == [ITEMS[0]["url"], ITEMS[1]["url"]]
    assert park.nightly_price is None and park.rating is None and park.address is None
    assert park.availability_status == "unverified"
    assert [g.url for g in result.guides] == [ITEMS[0]["url"], ITEMS[1]["url"]]
    assert "602" not in format_hotels(result) and "Andaz Tokyo is calm." in format_hotels(result)


def test_without_the_model_only_property_pages_name_hotels():
    def broken(_items):
        raise RuntimeError("LLM down")

    hotels = _search(extract=broken).hotels
    assert [h.hotel_name for h in hotels] == ["Park Hyatt Tokyo"]


def test_names_beginning_with_hotel_are_kept():
    items = [{"title": "T", "url": "https://g.example/a", "content": "Hotel New Otani is in Tokyo."}]
    names = [{"name": "Hotel New Otani", "source": 0}, {"name": "Hotels", "source": 0}]
    assert [h.hotel_name for h in _search(items, extract=lambda _i: names).hotels] == ["Hotel New Otani"]


def test_booking_sites_are_not_listed_as_hotels():
    items = [{"title": "T", "url": "https://g.example/a", "content": "Hostelworld Tokyo Shinjuku, a hotel list."}]
    names = [{"name": "Hostelworld Tokyo Shinjuku", "source": 0}]
    assert _search(items, extract=lambda _i: names).hotels == []


def test_web_failure_and_empty_results_fall_back_to_the_link():
    def down(_query):
        raise RuntimeError(f"401 for key {SECRET}")

    failed = search_hotels(_request(), web_search=down)
    assert failed.failed and failed.data_label == "UNAVAILABLE" and not failed.hotels
    assert SECRET not in failed.model_dump_json()
    empty = _search(items=[])
    assert empty.data_label == "UNAVAILABLE" and not empty.failed
    assert empty.google_hotels_url.startswith("https://www.google.com/travel/search?")


ROW = {
    "name": "Live Hotel",
    "url": "https://www.booking.com/hotel/jp/live.html",
    "location": {"city": "Tokyo", "country": "JP", "address": "1 Chome, Tokyo"},
    "guestRating": 8.8,
    "ratingScale": 10,
    "images": ["https://img.example/1.jpg"],
    "maxOccupancy": 2,
    "price": {"currency": "USD", "nightlyPrice": 120, "totalPrice": 480},
}


def _reply(body, status=200, headers=None):
    response = MagicMock(status_code=status, headers=headers or {})
    response.json.return_value = body
    return response


@pytest.fixture
def stay(monkeypatch):
    monkeypatch.setenv("STAY_API_KEY", SECRET)
    with patch("services.hotel_search.requests.get") as get, patch("services.hotel_search.time.sleep"):
        get.return_value = _reply({"data": [ROW]})
        yield get


def test_live_results_are_normalized(stay):
    web = MagicMock()
    result = search_hotels(_request(rooms=1), web_search=web)
    hotel = result.hotels[0]
    assert result.data_label == hotel.data_label == "LIVE_API"
    assert (hotel.nightly_price, hotel.total_price, hotel.currency) == (120, 480, "USD")
    assert (hotel.rating, hotel.address, hotel.room_details) == ("8.8/10", "1 Chome, Tokyo", "sleeps: 2")
    assert hotel.availability_status == "unverified" and hotel.retrieved_at
    web.assert_not_called()
    params = stay.call_args.kwargs["params"]
    assert (params["location"], params["adults"], params["rooms"], params["limit"]) == ("Tokyo", 2, 1, 5)
    assert stay.call_args.kwargs["headers"] == {"Authorization": f"Bearer {SECRET}"}
    assert SECRET not in result.model_dump_json()


def test_missing_values_stay_missing(stay):
    stay.return_value = _reply(
        {"data": [{"name": "Bare", "url": "https://x.example/h", "price": {"nightlyPrice": 50}}]}
    )
    hotel = search_hotels(_request(), web_search=MagicMock()).hotels[0]
    assert hotel.nightly_price is None and hotel.currency is None and hotel.rating is None
    assert hotel.price_information == "No price returned"


def _error(status, code):
    return _reply({"error": {"type": code, "code": code}}, status)


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        (_error(401, "authentication_error"), "missing_credentials"),
        (_error(402, "insufficient_credits"), "quota_exhausted"),
        (_error(403, "free_tier_budget_exhausted"), "quota_exhausted"),
        (_error(429, "rate_limited"), "quota_exhausted"),
        (_error(403, "permission_denied"), "restricted"),
        (_error(503, "upstream_unavailable"), "api_error"),
        (_reply({"data": []}), "no_results"),
        (_reply(None), "malformed_response"),
        (_reply({"data": [{"name": "no url"}]}), "malformed_response"),
        (requests.Timeout(), "timeout"),
        (requests.ConnectionError(), "api_error"),
    ],
)
def test_provider_failures_fall_back_to_web_without_retry(stay, reply, outcome):
    if isinstance(reply, Exception):
        stay.side_effect = reply
    else:
        stay.return_value = reply
    result = _search()
    assert result.provider_status.outcome == outcome
    assert result.data_label == "WEB_SEARCH"
    stay.assert_called_once()


def test_queued_search_is_polled_with_a_limit(stay):
    queued = _reply({"data": {"pollUrl": "/v1/jobs/job_1"}}, 202)
    done = _reply({"data": {"status": "completed", "result": [ROW]}})
    stay.side_effect = [queued, done]
    assert search_hotels(_request(), web_search=MagicMock()).data_label == "LIVE_API"
    stay.side_effect = [queued]
    with patch("services.hotel_search.time.monotonic", side_effect=[0, 100]):
        assert _search().provider_status.outcome == "timeout"


def test_sandbox_data_is_labelled_and_kept_out_of_plans(monkeypatch, stay):
    monkeypatch.setenv("STAY_API_KEY", "stay_test_abc")
    planned = _search()
    stay.assert_not_called()
    assert planned.provider_status.outcome == "sandbox_only" and not planned.sandbox_samples

    checked = _search(include_sandbox=True)
    assert checked.data_label == "WEB_SEARCH"
    assert checked.sandbox_samples[0].data_label == "SANDBOX"
    assert "Live Hotel" not in [h.hotel_name for h in checked.hotels]
    assert "Live Hotel" not in format_hotels(checked)
    assert "not real availability" in checked.provider_status.message


def test_hotel_agent_reports_web_results_with_the_external_link():
    with (
        patch("backend.tavily_mcp_search", return_value={"results": ITEMS}),
        patch("backend.llm") as llm,
    ):
        llm.invoke.return_value = AIMessage(content='{"hotels": [{"name": "Andaz Tokyo", "source": 0}]}')
        out = backend.hotel_agent(
            {"user_query": "Tokyo hotels", "trip_constraints": {"destination": "Tokyo"}}
        )
    result = out["agent_outputs"]["hotel_agent"]
    assert out["agent_execution_status"]["hotel_agent"] == "completed"
    assert result["data_label"] == "WEB_SEARCH" and result["search_status"] == "web_search"
    assert "Andaz Tokyo" in out["hotel_results"] and result["google_hotels_url"] in out["hotel_results"]
    assert out["llm_calls"] == 1


def test_hotel_agent_survives_search_failure():
    with patch("backend.tavily_mcp_search", side_effect=RuntimeError("down")):
        out = backend.hotel_agent(
            {"user_query": "Tokyo hotels", "trip_constraints": {"destination": "Tokyo"}}
        )
    assert out["agent_execution_status"]["hotel_agent"] == "failed"
    assert "google.com/travel" in out["hotel_results"]


def test_search_endpoint():
    client = TestClient(app_module.app)
    body = {"destination": "Tokyo", "check_in": IN.isoformat(), "check_out": OUT.isoformat(), "guests": 2}
    with (
        patch("backend.tavily_mcp_search", return_value={"results": ITEMS}),
        patch("backend.llm") as llm,
    ):
        llm.invoke.side_effect = RuntimeError("offline")
        ok = client.post("/api/hotels/search", json=body).json()
    assert ok["success"] and ok["data_label"] == "WEB_SEARCH"
    assert ok["provider_status"]["outcome"] == "missing_credentials"
    bad = client.post("/api/hotels/search", json={**body, "check_out": body["check_in"]})
    assert bad.status_code == 400 and "after check-in" in bad.json()["error"]
