from datetime import datetime, timezone
import os
from pathlib import Path
import time
from typing import Any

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
) -> dict[str, Any]:
    try:
        response = requests.get(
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
        message = f"OpenWeather request failed: {exc}.{details}"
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
    _WEATHER_CACHE[(kind, city.lower())] = (time.monotonic(), payload)


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@mcp.tool()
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


@mcp.tool()
def get_forecast(
    city: str,
) -> dict[str, Any]:
    """
    Return the first five three-hour
    forecast entries for a city.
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
        for item in entries[:5]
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


if __name__ == "__main__":
    # mcp_client.py launches this as a stdio subprocess.
    mcp.run(
        transport="stdio",
    )