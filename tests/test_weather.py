"""Tests for travel-date weather, provider fallbacks, caching and labelling (all offline)."""

import asyncio
from contextlib import contextmanager
from datetime import date, timedelta
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests

import backend
import custom_weather_mcp_server as ws
from database import checkpoint, weather_cache
from services.weather import (
    WeatherProviders,
    build_trip_weather,
    summarize_weather,
    trip_window,
)

TODAY = date(2026, 12, 31)


def _iso(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


CURRENT = {
    "city": "Tokyo", "country": "JP", "latitude": 35.69, "longitude": 139.69,
    "temperature_c": 5, "condition": "clear sky", "timestamp": "2026-12-31T00:00:00+00:00",
}
DAILY = {
    "days": [
        {"date": _iso(n), "temp_max_c": 10, "temp_min_c": 2, "condition": "overcast",
         "precipitation_probability": 20}
        for n in range(16)
    ],
    "current": {"temperature_c": 6, "condition": "overcast"},
}
OWM = {"forecast": [{"datetime": f"{_iso(1)} 09:00:00", "temperature_c": t, "condition": "rain"} for t in (4, 9)]}
CLIMATE = {"years": [2022, 2023, 2024], "mean_max_c": 14.2, "mean_min_c": 5.1, "rainy_day_share": 0.35}


def _providers(**overrides):
    values = {
        "current": CURRENT, "forecast": OWM, "daily": DAILY, "climate": CLIMATE,
        "geocode": {"name": "Tokyo", "country": "JP", "latitude": 35.69, "longitude": 139.69},
        **overrides,
    }
    return WeatherProviders(
        **{
            name: AsyncMock(side_effect=value) if isinstance(value, Exception) else AsyncMock(return_value=value)
            for name, value in values.items()
        }
    )


@pytest.fixture(autouse=True)
def cache():
    """An in-memory stand-in for the PostgreSQL cache that honours expiry."""
    store = {}

    def get(key):
        entry = store.get(key)
        return entry[0] if entry and entry[1] > time.monotonic() else None

    def put(key, provider, payload, ttl):
        store[key] = (payload, time.monotonic() + ttl, provider)

    with patch.object(weather_cache, "get", get), patch.object(weather_cache, "put", put):
        yield store


def _report(providers, **constraints):
    return asyncio.run(build_trip_weather("Tokyo", constraints, providers, TODAY))


# --- Travel dates ----------------------------------------------------------------


@pytest.mark.parametrize(
    "constraints,expected",
    [
        ({"departure_date": _iso(3), "return_date": _iso(5)}, (_iso(3), _iso(5))),
        ({"departure_date": _iso(3), "duration": "5 days"}, (_iso(3), _iso(7))),
        ({"departure_date": _iso(3), "duration": "3 nights"}, (_iso(3), _iso(6))),
        ({"departure_date": _iso(3)}, (_iso(3), _iso(3))),
        ({"travel_period": "March 2027"}, ("2027-03-01", "2027-03-31")),
        ({"travel_period": "early March 2027"}, ("2027-03-01", "2027-03-10")),
        ({"travel_period": "week of 2027-01-04"}, ("2027-01-04", "2027-01-10")),
        ({}, (_iso(0), _iso(6))),
    ],
)
def test_trip_window(constraints, expected):
    window = trip_window(constraints, TODAY)
    assert (window.start.isoformat(), window.end.isoformat()) == expected


def test_timing_that_cannot_be_dated_has_no_window():
    assert trip_window({"travel_period": "summer"}, TODAY) is None
    report = _report(_providers(), travel_period="summer")
    assert report["search_status"] == "current_only"
    assert "forecast unavailable" in summarize_weather(report)


def test_near_dates_use_only_the_forecast_and_all_of_it():
    providers = _providers()
    report = _report(providers, departure_date=_iso(1), duration="10 days")
    assert report["search_status"] == "live"
    assert [d["date"] for d in report["forecast"]] == [_iso(n) for n in range(1, 11)]
    assert report["climate"] is None
    providers.climate.assert_not_awaited()


def test_dates_beyond_the_horizon_are_labelled_historical():
    providers = _providers()
    report = _report(providers, departure_date=_iso(60), duration="3 days")
    text = summarize_weather(report)
    assert report["search_status"] == "historical_average"
    assert report["forecast"] == []
    assert report["climate"]["data_type"] == "historical_average"
    assert "HISTORICAL AVERAGE, NOT A FORECAST" in text and "\nFORECAST (" not in text
    providers.daily.assert_not_awaited()


def test_trip_across_the_horizon_keeps_the_two_apart():
    providers = _providers()
    report = _report(providers, departure_date=_iso(14), duration="4 days")
    assert report["search_status"] == "forecast_and_historical"
    assert [d["date"] for d in report["forecast"]] == [_iso(14), _iso(15)]
    providers.climate.assert_awaited_once_with(35.69, 139.69, _iso(16), _iso(17))


# --- Provider failures and attribution -----------------------------------------


def test_open_meteo_failure_falls_back_to_openweather():
    report = _report(_providers(daily=RuntimeError("timeout")), departure_date=_iso(1))
    assert report["forecast_provider"] == "OpenWeather"
    assert (report["forecast"][0]["temp_min_c"], report["forecast"][0]["temp_max_c"]) == (4, 9)
    assert [a["provider"] for a in report["attribution"]] == ["OpenWeather"]


def test_openweather_failure_falls_back_to_open_meteo():
    providers = _providers(current=RuntimeError("401"), forecast=RuntimeError("401"))
    report = _report(providers, departure_date=_iso(1))
    providers.geocode.assert_awaited_once()
    assert report["search_status"] == "live"
    assert report["current"] == DAILY["current"]
    assert [a["provider"] for a in report["attribution"]] == ["Open-Meteo"]
    assert "CC BY 4.0" in summarize_weather(report)


def test_both_providers_attributed_when_both_supply_data():
    report = _report(_providers(), departure_date=_iso(1))
    assert [a["provider"] for a in report["attribution"]] == ["OpenWeather", "Open-Meteo"]


def test_nothing_is_invented_when_every_provider_fails():
    error = RuntimeError("down")
    report = _report(_providers(current=error, forecast=error, daily=error, climate=error, geocode=error))
    assert report["search_status"] == "unavailable"
    assert report["forecast"] == [] and report["climate"] is None


def test_climate_failure_reports_dates_as_unavailable():
    report = _report(_providers(climate=RuntimeError("down")), departure_date=_iso(40))
    assert report["search_status"] == "current_only"
    assert report["missing_dates"] == [_iso(40)]
    assert "FORECAST UNAVAILABLE" in summarize_weather(report)


# --- Caching --------------------------------------------------------------------


def test_cache_miss_then_hit_keyed_by_coordinates(cache):
    providers = _providers()
    first = _report(providers, departure_date=_iso(1))
    second = _report(providers, departure_date=_iso(2))
    assert providers.current.await_count == providers.daily.await_count == 1
    assert first["current"] == second["current"]
    assert {"current:35.69,139.69:metric", "daily:35.69,139.69:days=16:metric"} <= set(cache)
    assert cache["daily:35.69,139.69:days=16:metric"][2] == "Open-Meteo"


def test_expired_records_are_fetched_again(cache):
    providers = _providers()
    _report(providers, departure_date=_iso(1))
    for key, (payload, _, provider) in list(cache.items()):
        if key.startswith("daily:"):
            cache[key] = (payload, time.monotonic() - 1, provider)
    _report(providers, departure_date=_iso(1))
    assert providers.daily.await_count == 2
    assert providers.current.await_count == 1


def test_failures_are_not_cached(cache):
    _report(_providers(daily=RuntimeError("down"), forecast=RuntimeError("down")), departure_date=_iso(1))
    assert not any(key.startswith(("daily:", "owm-")) for key in cache)


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    @contextmanager
    def connection(self, timeout=None):
        yield self.conn


def test_database_errors_never_break_weather():
    conn = MagicMock()
    conn.execute.side_effect = RuntimeError("database down")
    # Undo the in-memory fixture to exercise the real module.
    patch.stopall()
    import importlib

    module = importlib.reload(weather_cache)
    with patch.object(checkpoint, "get_pool", return_value=_Pool(conn)):
        assert module.get("k") is None
        module.put("k", "Open-Meteo", {}, 60)
        module.ensure_schema(_Pool(conn))
    with patch.object(checkpoint, "get_pool", return_value=None):
        assert module.get("k") is None


# --- Weather server -------------------------------------------------------------


@pytest.mark.parametrize("latitude,longitude", [(91, 0), (0, 181), (float("nan"), 0), (0, float("inf"))])
def test_invalid_coordinates_are_rejected_before_any_request(latitude, longitude):
    with patch.object(ws, "_request_json") as request:
        with pytest.raises(ValueError):
            ws.get_daily_forecast(latitude, longitude)
        with pytest.raises(ValueError):
            ws.get_climate_estimate(latitude, longitude, "2027-03-01", "2027-03-02")
    request.assert_not_called()


def test_daily_forecast_asks_for_sixteen_days_and_normalizes():
    payload = {
        "daily": {
            "time": [_iso(0), _iso(1)], "temperature_2m_max": [10, None], "temperature_2m_min": [2, 1],
            "weather_code": [61, 0], "precipitation_probability_max": [80, 0],
        },
        "current": {"temperature_2m": 6, "weather_code": 3},
    }
    with patch.object(ws, "_request_json", return_value=payload) as request:
        result = ws.get_daily_forecast(35.69, 139.69)
    assert request.call_args.args[1]["forecast_days"] == 16
    assert [(d["date"], d["condition"]) for d in result["days"]] == [(_iso(0), "light rain")]
    assert result["current"]["condition"] == "overcast"


@pytest.mark.parametrize("failure", [requests.Timeout("slow"), requests.ConnectionError("dns")])
def test_open_meteo_network_errors_are_reported_by_name(failure):
    with patch.object(ws.requests.Session, "get", side_effect=failure):
        with pytest.raises(RuntimeError, match="Open-Meteo request failed"):
            ws.get_daily_forecast(1, 1)


def test_climate_estimate_averages_past_years_only():
    def reply(url, params, provider):
        assert params["start_date"] < date.today().isoformat()
        return {"daily": {"temperature_2m_max": [10, 20], "temperature_2m_min": [0, 4], "precipitation_sum": [0, 5]}}

    with patch.object(ws, "_request_json", side_effect=reply):
        result = ws.get_climate_estimate(1, 1, "2027-03-01", "2027-03-02")
    assert len(result["years"]) == 5
    assert (result["mean_max_c"], result["mean_min_c"], result["rainy_day_share"]) == (15, 2, 0.5)


def test_too_little_history_is_not_presented_as_an_estimate():
    with patch.object(ws, "_request_json", side_effect=RuntimeError("Open-Meteo request failed")):
        with pytest.raises(RuntimeError):
            ws.get_climate_estimate(1, 1, "2027-03-01", "2027-03-02")


def test_climate_windows_handle_leap_day_and_new_year():
    windows = ws._past_windows(date(2028, 2, 29), date(2028, 3, 2), date(2028, 1, 1))
    assert windows[0] == (date(2027, 2, 28), date(2027, 3, 2))
    first, last = ws._past_windows(date(2027, 12, 28), date(2028, 1, 3), date(2027, 1, 20))[0]
    assert (first.year, last.year) == (2026, 2027)


def test_openweather_forecast_is_no_longer_cut_to_fifteen_hours():
    entries = [{"dt_txt": f"t{n}", "main": {"temp": n}, "weather": [{"description": "x"}]} for n in range(40)]
    ws._WEATHER_CACHE.clear()
    with patch.object(ws, "_get_api_key", return_value="k"), patch.object(ws, "_request_json", return_value={"list": entries}):
        assert len(ws.get_forecast("Oslo")["forecast"]) == 40


def test_geocoding_respects_the_region_and_reports_unknown_places():
    results = {"results": [
        {"name": "Paris", "country": "United States", "country_code": "US", "latitude": 33, "longitude": -95},
        {"name": "Paris", "country": "France", "country_code": "FR", "latitude": 48, "longitude": 2},
    ]}
    with patch.object(ws, "_request_json", return_value=results):
        assert ws.geocode_city("Paris, France")["latitude"] == 48
    with patch.object(ws, "_request_json", return_value={}):
        with pytest.raises(RuntimeError, match="not found"):
            ws.geocode_city("Nowhere")


# --- Agent ----------------------------------------------------------------------


def test_weather_agent_returns_structured_labelled_output():
    departure = (date.today() + timedelta(days=60)).isoformat()
    with (
        patch("backend.weather_mcp_search", AsyncMock(return_value=CURRENT)),
        patch("backend.climate_mcp_search", AsyncMock(return_value=CLIMATE)),
    ):
        out = backend.weather_agent(
            {"user_query": "Tokyo", "trip_constraints": {"destination": "Tokyo", "departure_date": departure}}
        )
    result = out["agent_outputs"]["weather_agent"]
    assert out["agent_execution_status"]["weather_agent"] == "completed"
    assert result["search_status"] == "historical_average"
    assert result["climate_estimate"]["mean_max_c"] == 14.2
    assert result["attribution"]
    assert "NOT A FORECAST" in out["weather_results"]
