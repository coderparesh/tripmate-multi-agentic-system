"""Flight search: input validation, provider contract, normalization and Google Flights fallback.

No live fare provider is configured. A provider can be passed to ``search_flights``
once one is verified; until then results are UNAVAILABLE and the caller gets an
external Google Flights search link. Nothing here invents fares or schedules.
"""

import logging
import re
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Literal, Protocol
from urllib.parse import urlencode

import airportsdata
import requests
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

logger = logging.getLogger(__name__)

DataLabel = Literal["LIVE_API", "TEST_DATA", "ESTIMATE", "UNAVAILABLE"]
TripType = Literal["one_way", "round_trip"]

_PLACE = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .,'’()/-]){1,79}$")
_ONE_WAY = re.compile(r"\bone[\s-]?way\b", re.I)
_CURRENCY_CODES = "INR|USD|EUR|GBP|JPY|AED|SGD|AUD|CAD|CHF|CNY|THB|BDT"
_PRICE = re.compile(
    rf"(?:₹|\$|€|£|¥|\bRs\.?|\b(?:{_CURRENCY_CODES})\b)\s?\d"
    rf"|\d[\d,.]*\s?(?:k\s)?(?:{_CURRENCY_CODES}|rupees|dollars|euros|pounds|yen)\b",
    re.I,
)


@lru_cache(maxsize=1)
def _airports() -> dict[str, dict[str, Any]]:
    return airportsdata.load("IATA")


class FlightSearchRequest(BaseModel):
    """A validated search. Unknown fields (passengers, cabin, extra legs) are rejected."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    origin: str
    destination: str
    departure_date: date
    return_date: date | None = None
    trip_type: TripType

    @field_validator("origin", "destination")
    @classmethod
    def _place(cls, value: str) -> str:
        if not _PLACE.match(value):
            raise ValueError("enter a city name or a 3-letter airport code")
        # Three capitals are meant as an airport code, so they must be a real one.
        if len(value) == 3 and value.isupper() and value not in _airports():
            raise ValueError(f"{value} is not a known IATA airport code")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "FlightSearchRequest":
        if self.origin.casefold() == self.destination.casefold():
            raise ValueError("origin and destination must be different")
        if self.departure_date < date.today():
            raise ValueError("departure date is in the past")
        if self.trip_type == "one_way" and self.return_date:
            raise ValueError("a one-way search cannot have a return date")
        if self.trip_type == "round_trip":
            if not self.return_date:
                raise ValueError("a round-trip search needs a return date")
            if self.return_date < self.departure_date:
                raise ValueError("return date is earlier than the departure date")
        return self


class FlightOffer(BaseModel):
    """One normalized offer. Every value comes from the provider; missing stays None."""

    airline: str | None = None
    flight_number: str | None = None
    departure_airport: str | None = None
    departure_time: datetime | None = None
    arrival_airport: str | None = None
    arrival_time: datetime | None = None
    duration_minutes: int | None = Field(default=None, gt=0)
    stops: int | None = Field(default=None, ge=0)
    price: float | None = Field(default=None, gt=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    provider: str
    retrieved_at: datetime
    source_url: str | None = Field(default=None, pattern=r"^https://")

    @model_validator(mode="after")
    def _usable(self) -> "FlightOffer":
        if not (self.airline or self.flight_number):
            raise ValueError("offer names no airline or flight")
        # An amount without its currency cannot be shown honestly.
        if self.price is None or self.currency is None:
            self.price = self.currency = None
        return self


class FlightSearchResponse(BaseModel):
    data_label: DataLabel = "UNAVAILABLE"
    provider: str | None = None
    offers: list[FlightOffer] = Field(default_factory=list)
    message: str
    retrieved_at: datetime
    search: FlightSearchRequest
    google_flights_url: str
    notes: list[str] = Field(default_factory=list)


class FlightProviderError(Exception):
    """A provider failure whose message is safe to show to the user."""


class MissingCredentialsError(FlightProviderError):
    def __init__(self) -> None:
        super().__init__("The flight provider has no API credentials configured.")


class QuotaExceededError(FlightProviderError):
    def __init__(self) -> None:
        super().__init__("The flight provider's request quota is used up.")


class FlightProvider(Protocol):
    """What a verified provider must supply. It should use ``requests`` with a timeout."""

    name: str
    data_label: Literal["LIVE_API", "TEST_DATA"]

    def search(self, request: FlightSearchRequest) -> list[dict[str, Any]]:
        """Return offers as dictionaries with ``FlightOffer`` field names."""
        ...


def google_flights_url(
    origin: str,
    destination: str,
    departure_date: date | None = None,
    return_date: date | None = None,
) -> str:
    """Build an external search link. Without a date it searches the route only."""
    query = f"Flights to {destination} from {origin}"
    if departure_date:
        query += f" on {departure_date.isoformat()}"
        query += f" through {return_date.isoformat()}" if return_date else " oneway"
    return "https://www.google.com/travel/flights?" + urlencode({"q": query})


def _place_notes(request: FlightSearchRequest) -> list[str]:
    return [
        f"'{place}' was not checked against an airport list; confirm the airport on the results page."
        for place in (request.origin, request.destination)
        if not (len(place) == 3 and place.isupper())
    ]


def search_flights(
    request: FlightSearchRequest, provider: FlightProvider | None = None
) -> FlightSearchResponse:
    """Run one provider search, never retrying, and always include the external link."""
    retrieved_at = datetime.now(timezone.utc)

    def respond(message: str, **extra: Any) -> FlightSearchResponse:
        return FlightSearchResponse(
            message=message,
            retrieved_at=retrieved_at,
            search=request,
            google_flights_url=google_flights_url(
                request.origin, request.destination, request.departure_date, request.return_date
            ),
            notes=_place_notes(request),
            **extra,
        )

    if provider is None:
        return respond(
            "No live flight fare provider is configured, so TripMate has no fares or schedules. "
            "Use the external Google Flights search."
        )

    try:
        raw = provider.search(request)
    except FlightProviderError as exc:
        logger.warning("Flight provider %s: %s", provider.name, type(exc).__name__)
        return respond(str(exc), provider=provider.name)
    except (TimeoutError, requests.Timeout):
        logger.warning("Flight provider %s timed out", provider.name)
        return respond("The flight provider did not answer in time.", provider=provider.name)
    except Exception as exc:
        # Exception text can contain request URLs with API keys, so log the type only.
        logger.warning("Flight provider %s failed: %s", provider.name, type(exc).__name__)
        return respond("The flight provider request failed.", provider=provider.name)

    if not isinstance(raw, list):
        return respond("The flight provider returned an unreadable response.", provider=provider.name)

    offers = []
    for item in raw:
        try:
            offers.append(
                FlightOffer.model_validate(
                    {**item, "provider": provider.name, "retrieved_at": retrieved_at}
                )
            )
        except (ValidationError, TypeError):
            logger.warning("Flight provider %s sent a malformed offer", provider.name)

    if not offers:
        reason = "no flights" if not raw else "no readable flights"
        return respond(f"The flight provider returned {reason}.", provider=provider.name)
    return respond(
        f"{len(offers)} offer(s) from {provider.name}.",
        provider=provider.name,
        data_label=provider.data_label,
        offers=offers,
    )


def _iso_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _trip_length_days(duration: Any) -> int | None:
    """Days between departure and return for a length such as "5 days" or "4 nights"."""
    match = re.match(r"(\d+)\s*(day|night|week)", str(duration or ""), re.I)
    if not match:
        return None
    amount, unit = int(match[1]), match[2].lower()
    return {"day": max(amount - 1, 0), "night": amount, "week": amount * 7}[unit]


def search_link_for_trip(
    constraints: dict[str, Any], user_query: str
) -> tuple[str | None, list[str]]:
    """Return the best Google Flights link for the trip details, and what it assumes."""
    origin = str(constraints.get("origin") or "").strip()
    destination = str(constraints.get("destination") or "").strip()
    if not (origin and destination):
        return None, ["A flight search link needs both an origin and a destination."]

    departure = _iso_date(constraints.get("departure_date"))
    returning = _iso_date(constraints.get("return_date"))
    notes: list[str] = []
    if _ONE_WAY.search(user_query):
        returning = None
    elif departure and not returning:
        days = _trip_length_days(constraints.get("duration"))
        if days is not None:
            returning = departure + timedelta(days=days)
            notes.append(
                f"Return date {returning.isoformat()} is assumed from the trip length."
            )

    try:
        request = FlightSearchRequest(
            origin=origin,
            destination=destination,
            departure_date=departure,
            return_date=returning,
            trip_type="round_trip" if returning else "one_way",
        )
    except ValidationError:
        if origin.casefold() == destination.casefold():
            return None, ["Origin and destination are the same, so there is no flight to search."]
        return google_flights_url(origin, destination), [
            "No usable travel dates, so the link searches the route only."
        ]
    response = search_flights(request)
    return response.google_flights_url, notes + response.notes


def remove_price_lines(text: str) -> str:
    """Drop lines quoting money amounts: no fare source is connected, so they are invented."""
    return "\n".join(line for line in text.splitlines() if not _PRICE.search(line))
