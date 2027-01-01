from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import functools
import math
import os
import queue
from pathlib import Path
import time
from typing import Any

import anyio
import requests
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

mcp = FastMCP("Weather MCP Server")

OPENWEATHER_API_KEY = os.getenv(
    "OPENWEATHER_API_KEY"
)

REQUEST_TIMEOUT_SECONDS = 20
CACHE_TTL_SECONDS = int(os.getenv("WEATHER_CACHE_TTL_SECONDS", "300"))
_WEATHER_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


# Idle HTTP sessions, so later requests reuse open TLS connections. Each session
# is used by one thread at a time.
_HTTP_SESSIONS: "queue.LifoQueue[requests.Session]" = queue.LifoQueue()


def _http_get(url: str, **kwargs: Any) -> requests.Response:
    try:
        session = _HTTP_SESSIONS.get_nowait()
    except queue.Empty:
        session = requests.Session()
    try:
        return session.get(url, **kwargs)
    finally:
        _HTTP_SESSIONS.put(session)


def _tool(function: Any) -> Any:
    """Register a blocking tool so it runs in a worker thread.

    FastMCP runs plain functions on its event loop, which would make concurrent
    requests to this long-running server wait for each other.
    """

    @functools.wraps(function)
    async def run(**kwargs: Any) -> Any:
        return await anyio.to_thread.run_sync(functools.partial(function, **kwargs))

    mcp.tool()(run)
    return function


def _get_api_key() -> str:
    if not OPENWEATHER_API_KEY:
        raise RuntimeError(
            "OPENWEATHER_API_KEY is missing "
            "from the project .env file."
        )

    return OPENWEATHER_API_KEY


def _request_json(
    url: str,
    params: dict[str, Any],
    provider: str = "OpenWeather",
) -> dict[str, Any]:
    try:
        response = _http_get(
            url,
            params=params,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )

        response.raise_for_status()

        return response.json()

    except requests.RequestException as exc:
        details = ""

        failed_response = getattr(
            exc,
            "response",
            None,
        )

        if failed_response is not None:
            details = (
                f" Response: "
                f"{failed_response.text[:500]}"
            )

        # requests includes the full URL (with appid) in its error text.
        message = f"{provider} request failed: {exc}.{details}"
        if OPENWEATHER_API_KEY:
            message = message.replace(OPENWEATHER_API_KEY, "[REDACTED]")
        raise RuntimeError(message) from None


def _validate_city(city: str) -> str:
    cleaned = (city or "").strip()
    if not cleaned:
        raise ValueError("city cannot be empty")
    if len(cleaned) > 100:
        raise ValueError("city name is too long (max 100 characters)")
    return cleaned


def _get_cached(kind: str, city: str) -> dict[str, Any] | None:
    key = (kind, city.lower())
    entry = _WEATHER_CACHE.get(key)
    if entry and (time.monotonic() - entry[0]) < CACHE_TTL_SECONDS:
        return entry[1]
    return None


def _set_cached(kind: str, city: str, payload: dict[str, Any]) -> None:
    if CACHE_TTL_SECONDS > 0:
        _WEATHER_CACHE[(kind, city.lower())] = (time.monotonic(), payload)


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@_tool
def get_current_weather(
    city: str,
) -> dict[str, Any]:
    """Return the current weather for a city."""

    cleaned_city = _validate_city(city)
    cached = _get_cached("current", cleaned_city)
    if cached is not None:
        return cached

    data = _request_json(
        "https://api.openweathermap.org/data/2.5/weather",
        {
            "q": cleaned_city,
            "appid": _get_api_key(),
            "units": "metric",
        },
    )

    if "main" not in data or not data.get("weather"):
        raise RuntimeError("OpenWeather returned an incomplete current weather response.")

    result = {
        "city": data.get("name", cleaned_city),
        "country": data.get("sys", {}).get("country", ""),
        "latitude": data.get("coord", {}).get("lat"),
        "longitude": data.get("coord", {}).get("lon"),
        "temperature_c": data["main"]["temp"],
        "feels_like_c": data["main"]["feels_like"],
        "humidity": data["main"]["humidity"],
        "condition": data["weather"][0]["description"],
        "wind_speed_mps": data.get("wind", {}).get("speed"),
        "wind_speed": data.get("wind", {}).get("speed"),
        "units": "metric",
        "timestamp": _utc_timestamp(),
    }
    _set_cached("current", cleaned_city, result)
    return result


@_tool
def get_forecast(
    city: str,
) -> dict[str, Any]:
    """
    Return all three-hour forecast
    entries (about five days) for a city.
    """

    cleaned_city = _validate_city(city)
    cached = _get_cached("forecast", cleaned_city)
    if cached is not None:
        return cached

    data = _request_json(
        "https://api.openweathermap.org/data/2.5/forecast",
        {
            "q": cleaned_city,
            "appid": _get_api_key(),
            "units": "metric",
        },
    )

    entries = data.get("list")
    if not isinstance(entries, list):
        raise RuntimeError("OpenWeather returned an incomplete forecast response.")

    forecast = [
        {
            "datetime": item["dt_txt"],
            "temperature_c": item["main"]["temp"],
            "condition": item["weather"][0]["description"],
        }
        for item in entries
        if "main" in item and item.get("weather")
    ]

    result = {
        "city": data.get(
            "city",
            {},
        ).get(
            "name",
            cleaned_city,
        ),
        "forecast": forecast,
        "units": "metric",
        "timestamp": _utc_timestamp(),
    }
    _set_cached("forecast", cleaned_city, result)
    return result


# =========================================================
# Open-Meteo (no API key; non-commercial use, CC BY 4.0)
# =========================================================

FORECAST_DAYS = 16
CLIMATE_YEARS = 5
MIN_CLIMATE_YEARS = 3
# The archive lags a few days behind today.
ARCHIVE_DELAY_DAYS = 7

_WMO_CONDITIONS = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "rain",
    65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow",
    73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
    82: "heavy showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail",
}


def _condition(code: Any) -> str:
    return _WMO_CONDITIONS.get(code, "unknown")


def _validate_coordinates(latitude: float, longitude: float) -> None:
    for name, value, limit in (("latitude", latitude, 90), ("longitude", longitude, 180)):
        if not math.isfinite(value) or abs(value) > limit:
            raise ValueError(f"{name} must be between -{limit} and {limit}")


@_tool
def geocode_city(
    city: str,
) -> dict[str, Any]:
    """Return coordinates for a city name such as "Kyoto, Japan"."""

    name, _, region = _validate_city(city).partition(",")
    data = _request_json(
        "https://geocoding-api.open-meteo.com/v1/search",
        {"name": name.strip(), "count": 10},
        "Open-Meteo",
    )
    results = data.get("results") or []
    region = region.strip().lower()
    if region:
        results = [
            r for r in results
            if region in (str(r.get("country", "")).lower(), str(r.get("country_code", "")).lower())
        ]
    if not results:
        raise RuntimeError("404 city not found by Open-Meteo geocoding.")

    best = results[0]
    return {
        "name": best.get("name", name),
        "country": best.get("country_code", ""),
        "latitude": best["latitude"],
        "longitude": best["longitude"],
    }


@_tool
def get_daily_forecast(
    latitude: float,
    longitude: float,
) -> dict[str, Any]:
    """Return current conditions and a 16-day daily forecast from Open-Meteo."""

    _validate_coordinates(latitude, longitude)
    data = _request_json(
        "https://api.open-meteo.com/v1/forecast",
        {
            "latitude": latitude,
            "longitude": longitude,
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "current": "temperature_2m,weather_code",
            "forecast_days": FORECAST_DAYS,
            "timezone": "auto",
        },
        "Open-Meteo",
    )

    try:
        daily = data["daily"]
        rows = zip(
            daily["time"],
            daily["temperature_2m_max"],
            daily["temperature_2m_min"],
            daily["weather_code"],
            daily["precipitation_probability_max"],
            strict=True,
        )
        days = [
            {
                "date": day,
                "temp_max_c": high,
                "temp_min_c": low,
                "condition": _condition(code),
                "precipitation_probability": rain,
            }
            for day, high, low, code, rain in rows
            if high is not None and low is not None
        ]
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("Open-Meteo returned an incomplete forecast response.") from None

    now = data.get("current") or {}
    current = (
        {
            "temperature_c": now["temperature_2m"],
            "condition": _condition(now.get("weather_code")),
            "timestamp": _utc_timestamp(),
        }
        if now.get("temperature_2m") is not None
        else None
    )
    return {"days": days, "current": current, "units": "metric", "timestamp": _utc_timestamp()}


def _past_windows(start: date, end: date, today: date) -> list[tuple[date, date]]:
    """Return the same calendar dates in the most recent completed years."""
    windows = []
    for years_back in range(1, CLIMATE_YEARS + 5):
        year = start.year - years_back
        day = 28 if (start.month, start.day) == (2, 29) else start.day
        first = start.replace(year=year, day=day)
        last = first + (end - start)
        if last <= today - timedelta(days=ARCHIVE_DELAY_DAYS):
            windows.append((first, last))
        if len(windows) == CLIMATE_YEARS:
            break
    return windows


@_tool
def get_climate_estimate(
    latitude: float,
    longitude: float,
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    """Average past weather for the same calendar dates. This is not a forecast."""

    _validate_coordinates(latitude, longitude)
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if not 0 <= (end - start).days <= 31:
        raise ValueError("date range must be between 1 and 32 days")

    def fetch(window: tuple[date, date]) -> tuple[int, list[tuple[float, float, float]]]:
        data = _request_json(
            "https://archive-api.open-meteo.com/v1/archive",
            {
                "latitude": latitude,
                "longitude": longitude,
                "start_date": window[0].isoformat(),
                "end_date": window[1].isoformat(),
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
                "timezone": "auto",
            },
            "Open-Meteo",
        )
        daily = data.get("daily") or {}
        rows = zip(
            daily.get("temperature_2m_max") or [],
            daily.get("temperature_2m_min") or [],
            daily.get("precipitation_sum") or [],
        )
        return window[0].year, [row for row in rows if None not in row]

    samples: list[tuple[float, float, float]] = []
    years: list[int] = []
    failure: Exception | None = None
    with ThreadPoolExecutor(max_workers=CLIMATE_YEARS) as pool:
        for future in [pool.submit(fetch, w) for w in _past_windows(start, end, date.today())]:
            try:
                year, rows = future.result()
            except RuntimeError as exc:
                failure = exc
                continue
            if rows:
                years.append(year)
                samples.extend(rows)

    if len(years) < MIN_CLIMATE_YEARS:
        raise RuntimeError(str(failure or "Open-Meteo has too little history for these dates."))

    return {
        "years": sorted(years),
        "sample_days": len(samples),
        "mean_max_c": round(sum(r[0] for r in samples) / len(samples), 1),
        "mean_min_c": round(sum(r[1] for r in samples) / len(samples), 1),
        "rainy_day_share": round(sum(r[2] >= 1.0 for r in samples) / len(samples), 2),
        "units": "metric",
        "timestamp": _utc_timestamp(),
    }


if __name__ == "__main__":
    # mcp_client.py launches this as a stdio subprocess.
    mcp.run(
        transport="stdio",
    )