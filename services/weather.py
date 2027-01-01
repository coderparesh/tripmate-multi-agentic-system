"""Travel-date weather: cached provider calls, fallbacks, and honest labelling.

Forecasts and historical averages are kept in separate fields and labelled, so
an average is never presented as a forecast.
"""

import calendar
from datetime import date, timedelta
import logging
import os
import re
from typing import Any, Awaitable, Callable, NamedTuple

from database import weather_cache
from services.trip_dates import extract_duration

logger = logging.getLogger(__name__)

FORECAST_DAYS = 16  # Open-Meteo's horizon, counting today.
MAX_WINDOW_DAYS = 31
UNDATED_WINDOW_DAYS = 7

CURRENT_TTL_SECONDS = int(os.getenv("WEATHER_CACHE_TTL_SECONDS", "300"))
FORECAST_TTL_SECONDS = int(os.getenv("WEATHER_FORECAST_CACHE_TTL_SECONDS", "3600"))
LONG_TTL_SECONDS = 30 * 24 * 3600  # Coordinates and past climate barely change.

OPENWEATHER = "OpenWeather"
OPEN_METEO = "Open-Meteo"
ATTRIBUTION = {
    OPENWEATHER: {
        "provider": OPENWEATHER,
        "text": "Weather data provided by OpenWeather",
        "url": "https://openweathermap.org/",
    },
    OPEN_METEO: {
        "provider": OPEN_METEO,
        "text": "Weather data by Open-Meteo.com (CC BY 4.0)",
        "url": "https://open-meteo.com/",
    },
}


class WeatherProviders(NamedTuple):
    current: Callable[[str], Awaitable[Any]]  # OpenWeather
    forecast: Callable[[str], Awaitable[Any]]  # OpenWeather, 5 days
    daily: Callable[[float, float], Awaitable[Any]]  # Open-Meteo, 16 days
    climate: Callable[[float, float, str, str], Awaitable[Any]]  # Open-Meteo archive
    geocode: Callable[[str], Awaitable[Any]]  # Open-Meteo, only if OpenWeather fails


class Window(NamedTuple):
    start: date
    end: date
    basis: str


_MONTH_PERIOD = re.compile(r"^(?:(early|mid|late) )?([A-Za-z]+) (\d{4})$")
_WEEK_PERIOD = re.compile(r"^week of (\d{4}-\d{2}-\d{2})$")
_MONTH_NUMBERS = {name: number for number, name in enumerate(calendar.month_name) if name}


def _parse_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _trip_length(duration: Any) -> int | None:
    match = re.match(r"(\d+) (day|night|week|month)", extract_duration(str(duration or "")) or "")
    if not match:
        return None
    amount, unit = int(match[1]), match[2]
    return {"day": amount, "night": amount + 1, "week": amount * 7, "month": amount * 30}[unit]


def _period_window(period: str) -> tuple[date, date] | None:
    week = _WEEK_PERIOD.match(period)
    if week:
        start = _parse_date(week[1])
        return (start, start + timedelta(days=6)) if start else None

    month = _MONTH_PERIOD.match(period)
    if not month or month[2] not in _MONTH_NUMBERS:
        return None
    year, number = int(month[3]), _MONTH_NUMBERS[month[2]]
    last = calendar.monthrange(year, number)[1]
    first, final = {"early": (1, 10), "mid": (11, 20), "late": (21, last)}.get(month[1], (1, last))
    return date(year, number, first), date(year, number, final)


def trip_window(constraints: dict[str, Any], today: date) -> Window | None:
    """Return the dates to describe, or None if the stated timing cannot be dated."""
    start = _parse_date(constraints.get("departure_date"))
    period = str(constraints.get("travel_period") or "")

    if start:
        end = _parse_date(constraints.get("return_date"))
        basis = "travel dates"
        if not end or end < start:
            end = start + timedelta(days=(_trip_length(constraints.get("duration")) or 1) - 1)
    elif period:
        bounds = _period_window(period)
        if not bounds:
            return None
        start, end = bounds
        basis = f"approximate period: {period}"
    else:
        start = today
        end = today + timedelta(days=UNDATED_WINDOW_DAYS - 1)
        basis = "next 7 days, travel dates not given"

    start = max(start, today)
    if end < start:
        return None
    return Window(start, min(end, start + timedelta(days=MAX_WINDOW_DAYS - 1)), basis)


async def _cached(key: str, provider: str, ttl: int, fetch: Callable[[], Awaitable[Any]]) -> Any:
    """Return the stored response for ``key``, else fetch and store it. Failures are not stored."""
    value = weather_cache.get(key)
    if value is not None:
        logger.info("Weather cache hit: %s", key)
        return value
    value = await fetch()
    if isinstance(value, dict):
        weather_cache.put(key, provider, value, ttl)
    return value


def _location_of(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    latitude, longitude = payload.get("latitude"), payload.get("longitude")
    if latitude is None or longitude is None:
        return None
    return {
        "name": payload.get("city") or payload.get("name") or "",
        "country": payload.get("country") or "",
        "latitude": latitude,
        "longitude": longitude,
    }


def _point(location: dict[str, Any]) -> str:
    return f"{location['latitude']:.2f},{location['longitude']:.2f}"


def _openweather_days(payload: Any) -> list[dict[str, Any]]:
    """Group OpenWeather's three-hour entries into days."""
    entries = payload.get("forecast") if isinstance(payload, dict) else None
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in entries or []:
        grouped.setdefault(str(entry.get("datetime", ""))[:10], []).append(entry)

    days = []
    for day, items in grouped.items():
        temperatures = [i["temperature_c"] for i in items if i.get("temperature_c") is not None]
        if not _parse_date(day) or not temperatures:
            continue
        conditions = [str(i.get("condition", "")) for i in items]
        days.append(
            {
                "date": day,
                "temp_max_c": max(temperatures),
                "temp_min_c": min(temperatures),
                "condition": max(conditions, key=conditions.count),
                "precipitation_probability": None,
            }
        )
    return days


async def build_trip_weather(
    city: str,
    constraints: dict[str, Any],
    providers: WeatherProviders,
    today: date,
) -> dict[str, Any]:
    """Collect current conditions, forecast days and, beyond the horizon, past averages."""
    errors: list[str] = []
    used: set[str] = set()
    window = trip_window(constraints, today)
    city_key = f"location:{city.strip().lower()}"

    def failed(what: str, exc: Exception) -> None:
        logger.warning("Weather %s failed: %s", what, type(exc).__name__)
        errors.append(f"{what}: {exc}")

    location = weather_cache.get(city_key)
    current: dict[str, Any] | None = None
    try:
        if location:
            current = await _cached(
                f"current:{_point(location)}:metric",
                OPENWEATHER,
                CURRENT_TTL_SECONDS,
                lambda: providers.current(city),
            )
        else:
            current = await providers.current(city)
            location = _location_of(current)
            if location:
                weather_cache.put(city_key, OPENWEATHER, location, LONG_TTL_SECONDS)
                weather_cache.put(
                    f"current:{_point(location)}:metric", OPENWEATHER, current, CURRENT_TTL_SECONDS
                )
        used.add(OPENWEATHER)
    except Exception as exc:
        failed("current conditions", exc)
        if not location:
            try:
                location = _location_of(
                    await _cached(city_key, OPEN_METEO, LONG_TTL_SECONDS, lambda: providers.geocode(city))
                )
            except Exception as geocode_exc:
                failed("location lookup", geocode_exc)

    wanted = (
        [window.start + timedelta(days=n) for n in range((window.end - window.start).days + 1)]
        if window
        else []
    )
    horizon = today + timedelta(days=FORECAST_DAYS - 1)
    near = {day.isoformat() for day in wanted if day <= horizon}
    far = [day for day in wanted if day > horizon]

    forecast: list[dict[str, Any]] = []
    forecast_provider = ""
    forecast_retrieved_at = ""
    current_provider = OPENWEATHER if current else ""
    daily: Any = None
    needs_current_fallback = current is None
    if location and (near or needs_current_fallback):
        try:
            daily = await _cached(
                f"daily:{_point(location)}:days={FORECAST_DAYS}:metric",
                OPEN_METEO,
                FORECAST_TTL_SECONDS,
                lambda: providers.daily(location["latitude"], location["longitude"]),
            )
            forecast = [d for d in daily.get("days", []) if d.get("date") in near]
            if forecast:
                forecast_provider = OPEN_METEO
                forecast_retrieved_at = str(daily.get("timestamp") or "")
                used.add(OPEN_METEO)
            if needs_current_fallback and daily.get("current"):
                current = daily["current"]
                current_provider = OPEN_METEO
                used.add(OPEN_METEO)
        except Exception as exc:
            failed("Open-Meteo forecast", exc)

    if near and not forecast:
        try:
            key = f"owm-forecast:{_point(location) if location else city.strip().lower()}:metric"
            payload = await _cached(key, OPENWEATHER, FORECAST_TTL_SECONDS, lambda: providers.forecast(city))
            forecast = [d for d in _openweather_days(payload) if d["date"] in near]
            if forecast:
                forecast_provider = OPENWEATHER
                forecast_retrieved_at = str(payload.get("timestamp") or "")
                used.add(OPENWEATHER)
        except Exception as exc:
            failed("OpenWeather forecast", exc)

    climate: dict[str, Any] | None = None
    if far and location:
        start, end = far[0].isoformat(), far[-1].isoformat()
        try:
            data = await _cached(
                f"climate:{_point(location)}:{start}:{end}:metric",
                OPEN_METEO,
                LONG_TTL_SECONDS,
                lambda: providers.climate(location["latitude"], location["longitude"], start, end),
            )
            if data.get("years"):
                climate = {**data, "start_date": start, "end_date": end, "data_type": "historical_average"}
                used.add(OPEN_METEO)
        except Exception as exc:
            failed("historical climate", exc)

    covered = {d["date"] for d in forecast}
    missing = [d.isoformat() for d in wanted if d.isoformat() not in covered and not (climate and d in far)]

    if forecast and climate:
        status = "forecast_and_historical"
    elif forecast:
        status = "live"
    elif climate:
        status = "historical_average"
    elif current:
        status = "current_only"
    else:
        status = "unavailable"

    return {
        "search_status": status,
        "city": city,
        "location": location,
        "window": window,
        "current": current,
        "forecast": [{**d, "data_type": "forecast"} for d in forecast],
        "forecast_provider": forecast_provider,
        "forecast_retrieved_at": forecast_retrieved_at,
        "current_provider": current_provider,
        "climate": climate,
        "missing_dates": missing,
        "attribution": [ATTRIBUTION[name] for name in (OPENWEATHER, OPEN_METEO) if name in used],
        "errors": errors,
    }


def _degrees(value: Any) -> str:
    return "?" if value is None else str(round(value))


def summarize_weather(report: dict[str, Any]) -> str:
    """Return compact labelled text. Labels come first so prompt clipping keeps them."""
    location = report["location"] or {}
    place = ", ".join(x for x in (location.get("name"), location.get("country")) if x) or report["city"]
    window: Window | None = report["window"]
    lines = [
        f"Weather for {place}: {window.start} to {window.end} ({window.basis})"
        if window
        else f"Weather for {place}: forecast unavailable for the stated timing"
    ]

    climate = report["climate"]
    if climate:
        years = climate["years"]
        lines.append(
            f"HISTORICAL AVERAGE, NOT A FORECAST ({OPEN_METEO} records {min(years)}-{max(years)}), "
            f"{climate['start_date']} to {climate['end_date']}: typical high {_degrees(climate['mean_max_c'])} °C, "
            f"low {_degrees(climate['mean_min_c'])} °C, rain on about {round(climate['rainy_day_share'] * 100)}% of days."
        )
    if report["forecast"]:
        lines.append(f"FORECAST ({report['forecast_provider']}):")
        for day in report["forecast"]:
            rain = day.get("precipitation_probability")
            lines.append(
                f"- {day['date']}: {_degrees(day['temp_min_c'])} to {_degrees(day['temp_max_c'])} °C, "
                f"{day['condition']}" + (f", rain chance {rain}%" if rain is not None else "")
            )
    missing = report["missing_dates"]
    if missing:
        lines.append(f"FORECAST UNAVAILABLE for {len(missing)} day(s) from {missing[0]} to {missing[-1]}.")

    current = report["current"]
    if current:
        lines.append(
            f"Current conditions now (not the trip dates): {current.get('temperature_c')} °C, "
            f"{current.get('condition', 'unknown')}."
        )
    lines.extend(item["text"] for item in report["attribution"])
    return "\n".join(lines)
