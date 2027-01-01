"""Hotel search: StayingAPI when a live key is set, otherwise web search, plus a Google Hotels link.

Web results give hotel names and source links only. Prices, ratings and addresses
are shown only when a provider API returns them. Nothing here reserves a room.
"""

import logging
import os
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, NamedTuple
from urllib.parse import urlencode, urlparse

import requests
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from models.agents import HotelGuide, HotelItem
from services.flight_search import _PRICE, _iso_date, _trip_length_days

logger = logging.getLogger(__name__)

API_URL = "https://api.stayingapi.com"
PROVIDER = "StayingAPI"
TIMEOUT_SECONDS = 10
# A live search may be queued; stop waiting after this long.
JOB_WAIT_SECONDS = 20
MAX_STAY_NIGHTS = 30
# One platform and five results is the cheapest live search (5 credits).
PLATFORM = "booking"
RESULT_LIMIT = 5

_PLACE = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .,'’()/-]){1,79}$")


class HotelSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    destination: str
    check_in: date | None = None
    check_out: date | None = None
    guests: int | None = Field(default=None, ge=1, le=30)
    rooms: int | None = Field(default=None, ge=1, le=9)
    # The whole-trip budget as the user wrote it; only used to word the web search.
    budget: str | None = Field(default=None, max_length=40)
    max_price_per_night: float | None = Field(default=None, gt=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    preferences: str | None = Field(default=None, max_length=200)

    @field_validator("destination")
    @classmethod
    def _place(cls, value: str) -> str:
        if not _PLACE.match(value):
            raise ValueError("enter a city or area name")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "HotelSearchRequest":
        if bool(self.check_in) != bool(self.check_out):
            raise ValueError("give both check-in and check-out, or neither")
        if self.check_in:
            if self.check_in < date.today():
                raise ValueError("check-in date is in the past")
            nights = (self.check_out - self.check_in).days
            if nights < 1:
                raise ValueError("check-out must be after check-in")
            if nights > MAX_STAY_NIGHTS:
                raise ValueError(f"a stay can be at most {MAX_STAY_NIGHTS} nights")
        if self.rooms and self.guests and self.rooms > self.guests:
            raise ValueError("there cannot be more rooms than guests")
        if self.max_price_per_night and not self.currency:
            raise ValueError("a nightly price limit needs a currency")
        return self


class ProviderResult(BaseModel):
    """What happened with StayingAPI."""

    mode: str  # live | sandbox | not_configured
    outcome: str
    message: str
    data_label: str = "UNAVAILABLE"
    hotels: list[HotelItem] = Field(default_factory=list)


class HotelSearchResponse(BaseModel):
    data_label: str = "UNAVAILABLE"  # LIVE_API | WEB_SEARCH | UNAVAILABLE
    hotels: list[HotelItem] = Field(default_factory=list)
    guides: list[HotelGuide] = Field(default_factory=list)
    provider_status: ProviderResult
    # Test-key fixtures, kept apart: they are not hotels at the destination.
    sandbox_samples: list[HotelItem] = Field(default_factory=list)
    messages: list[str] = Field(default_factory=list)
    google_hotels_url: str
    retrieved_at: datetime
    search: HotelSearchRequest
    # Web search failed, as opposed to finding nothing.
    failed: bool = False


def request_from_trip(
    constraints: dict[str, Any], destination: str, user_query: str
) -> HotelSearchRequest:
    """Build a search from trip details, dropping any that are unusable."""
    check_in = _iso_date(constraints.get("departure_date"))
    check_out = _iso_date(constraints.get("return_date"))
    if check_in and not check_out:
        nights = _trip_length_days(constraints.get("duration"))
        check_out = check_in + timedelta(days=nights) if nights else None
    if not (check_in and check_out and date.today() <= check_in < check_out) or (
        check_out - check_in
    ).days > MAX_STAY_NIGHTS:
        check_in = check_out = None

    guests = constraints.get("number_of_travelers")
    guests = guests if isinstance(guests, int) and 1 <= guests <= 30 else None
    rooms_match = re.search(r"\b([1-9])\s*rooms?\b", user_query, re.I)
    rooms = int(rooms_match[1]) if rooms_match else None
    if rooms and guests and rooms > guests:
        rooms = None

    budget = " ".join(
        str(constraints.get(key) or "") for key in ("budget", "currency")
    ).strip()
    preferences = ", ".join(
        str(constraints[key])
        for key in ("accommodation_preferences", "travel_style")
        if constraints.get(key)
    )
    return HotelSearchRequest(
        destination=destination,
        check_in=check_in,
        check_out=check_out,
        guests=guests,
        rooms=rooms,
        budget=budget[:40] or None,
        preferences=preferences[:200] or None,
    )


def build_query(search: HotelSearchRequest) -> str:
    parts = [f"Hotels in {search.destination}"]
    if search.check_in:
        parts.append(f"check-in {search.check_in}, check-out {search.check_out}")
    if search.guests:
        parts.append(f"{search.guests} guest(s)")
    if search.rooms:
        parts.append(f"{search.rooms} room(s)")
    if search.preferences:
        parts.append(search.preferences)
    if search.max_price_per_night:
        parts.append(f"under {search.max_price_per_night:g} {search.currency} per night")
    elif search.budget:
        parts.append(f"for a total trip budget of {search.budget}")
    # Tavily rejects queries over 400 characters.
    return ", ".join(parts)[:400]


def google_hotels_url(search: HotelSearchRequest) -> str:
    """External search link. Guests and rooms cannot be passed this way."""
    query = f"hotels in {search.destination}"
    if search.check_in:
        query += f" from {search.check_in} to {search.check_out}"
    return "https://www.google.com/travel/search?" + urlencode({"q": query})


# --- Web search results -------------------------------------------------------

_LODGING = re.compile(
    r"hotel|resort|hostel|ryokan|guest ?house|\binn\b|accommodation|where to stay|apartment|villa",
    re.I,
)
# Words that show a "name" is really an article or list heading.
_HEADLINE = re.compile(
    r"^(?:\d|the best\b|best\b|top\b|where\b|cheap\b|luxury hotels\b|hotels\b)|\bhotels (?:in|near)\b|"
    r"\b(?:guide|deals|compared|ranked|reviews)\b|[?!:]|\$|"
    # Booking and comparison sites are where hotels are listed, not hotels.
    r"\b(?:hostelworld|booking\.com|agoda|expedia|trip ?advisor|hotels\.com|trivago|orbitz|kayak|airbnb)\b",
    re.I,
)
_PROPERTY_PAGE = re.compile(
    r"booking\.com/hotel/|tripadvisor\.[a-z.]+/Hotel_Review|agoda\.com/.+/hotel/|"
    r"\.Hotel-Information|hotels\.com/ho\d",
    re.I,
)

Extractor = Callable[[list[dict[str, str]]], list[dict[str, Any]]]


def _plain(text: str) -> str:
    """Single-spaced text with nothing that reads as markup."""
    return " ".join(re.sub(r"[<>\[\]`*#|]", " ", str(text)).split())


def _without_prices(text: str) -> str:
    """Drop sentences quoting money: a web snippet's price is not a verified rate."""
    sentences = re.split(r"(?<=[.!?])\s+", _plain(text))
    return " ".join(s for s in sentences if not _PRICE.search(s))[:220]


def _key(name: str, destination: str) -> str:
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", folded) or [name.lower()]
    ignored = {"the", "hotel", "a", *re.findall(r"[a-z0-9]+", destination.lower())}
    return " ".join(w for w in words if w not in ignored) or " ".join(words)


def _is_name(name: str) -> bool:
    return 3 <= len(name) <= 80 and not _HEADLINE.search(name)


def relevant_results(items: list[dict[str, str]], destination: str) -> list[dict[str, str]]:
    """Keep results about lodging at the destination, one per page address."""
    place = destination.split(",")[0].strip().lower()
    seen: set[str] = set()
    kept = []
    for item in items:
        text = f"{item.get('title', '')} {item.get('content', '')} {item.get('url', '')}"
        parsed = urlparse(item.get("url", ""))
        address = f"{parsed.netloc.removeprefix('www.')}{parsed.path.rstrip('/')}".lower()
        if not parsed.netloc or address in seen:
            continue
        if place in text.lower() and _LODGING.search(text):
            seen.add(address)
            kept.append(item)
    return kept


def _page_names(items: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Without the model, only a booking site's page for one property names a hotel."""
    return [
        {"name": re.split(r"\s+[|–—-]\s+|,| \(", item["title"])[0], "source": index}
        for index, item in enumerate(items)
        if _PROPERTY_PAGE.search(item["url"])
    ]


def web_hotels(
    items: list[dict[str, str]],
    destination: str,
    retrieved_at: datetime,
    extract: Extractor | None = None,
) -> list[HotelItem]:
    """Turn search results into hotels, accepting only names the source really contains."""
    candidates: list[dict[str, Any]] = []
    if extract and items:
        try:
            candidates = list(extract(items))
        except Exception as exc:
            logger.warning("Hotel name extraction failed: %s", type(exc).__name__)

    hotels: dict[str, HotelItem] = {}
    for candidate in [*candidates, *_page_names(items)]:
        if not isinstance(candidate, dict):
            continue
        name = _plain(candidate.get("name", ""))
        index = candidate.get("source")
        if not (isinstance(index, int) and 0 <= index < len(items) and _is_name(name)):
            continue
        item = items[index]
        source_text = _plain(f"{item['title']} {item['content']}").casefold()
        if name.casefold() not in source_text:
            continue
        key = _key(name, destination)
        if key in hotels:
            if item["url"] not in hotels[key].source_urls:
                hotels[key].source_urls.append(item["url"])
            continue
        hotels[key] = HotelItem(
            hotel_name=name,
            location=destination,
            source_url=item["url"],
            source_urls=[item["url"]],
            provider="Web search (Tavily)",
            data_label="WEB_SEARCH",
            retrieved_at=retrieved_at,
        )
    return list(hotels.values())[:8]


# --- StayingAPI ---------------------------------------------------------------


class _Refused(NamedTuple):
    outcome: str
    message: str


_QUOTA = _Refused("quota_exhausted", "StayingAPI credits or request rate are used up.")
_MALFORMED = _Refused("malformed_response", "StayingAPI sent an unreadable response.")


def key_mode() -> str:
    key = os.getenv("STAY_API_KEY", "")
    if key.startswith("stay_live_"):
        return "live"
    return "sandbox" if key.startswith("stay_test_") else "not_configured"


def _get(path: str, params: dict[str, Any] | None = None) -> tuple[int, Any, Any]:
    """One authenticated GET, returning status, decoded body and headers."""
    response = requests.get(
        API_URL + path,
        params=params,
        headers={"Authorization": f"Bearer {os.getenv('STAY_API_KEY', '')}"},
        timeout=TIMEOUT_SECONDS,
    )
    try:
        body = response.json()
    except ValueError:
        body = None
    return response.status_code, body, response.headers


def _refusal(status: int, body: Any) -> _Refused | None:
    error = body.get("error") if isinstance(body, dict) else None
    error = error if isinstance(error, dict) else {}
    codes = {str(error.get("type")), str(error.get("code"))}
    if status == 401:
        return _Refused("missing_credentials", "StayingAPI did not accept the API key.")
    if status in (402, 429) or "free_tier_budget_exhausted" in codes:
        return _QUOTA
    if status == 403:
        return _Refused("restricted", "The StayingAPI account does not permit this search.")
    if status >= 400 or error:
        return _Refused("api_error", f"StayingAPI failed (HTTP {status}).")
    return None


def _rows(body: Any, headers: Any) -> list[Any] | _Refused:
    """Return result rows, waiting a bounded time if the search was queued."""
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, list):
        return data
    path = str(data.get("pollUrl", "")) if isinstance(data, dict) else ""
    if not path.startswith("/v1/jobs/"):
        return _MALFORMED

    deadline = time.monotonic() + JOB_WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            delay = float(headers.get("Retry-After", 3))
        except (TypeError, ValueError):
            delay = 3.0
        time.sleep(min(max(delay, 1.0), 5.0))
        status, body, headers = _get(path)
        refused = _refusal(status, body)
        if refused:
            return refused
        job = body.get("data") if isinstance(body, dict) else None
        if not isinstance(job, dict) or job.get("status") == "failed":
            return _Refused("api_error", "The StayingAPI search job failed.")
        if job.get("status") == "completed":
            result = job.get("result")
            result = result.get("data") if isinstance(result, dict) else result
            return result if isinstance(result, list) else _MALFORMED
    return _Refused("timeout", "StayingAPI did not finish the search in time.")


def _web_address(value: Any) -> str | None:
    return value if isinstance(value, str) and value.startswith("https://") else None


def _positive(value: Any) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return float(value) if ok else None


def _hotel(row: Any, label: str, retrieved_at: datetime) -> HotelItem | None:
    if not isinstance(row, dict) or not isinstance(row.get("name"), str):
        return None
    name, url = _plain(row["name"])[:120], _web_address(row.get("url"))
    if not name or not url:
        return None
    place = row.get("location") if isinstance(row.get("location"), dict) else {}
    price = row.get("price") if isinstance(row.get("price"), dict) else {}
    currency = price.get("currency")
    nightly, total = _positive(price.get("nightlyPrice")), _positive(price.get("totalPrice"))
    if not (isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency)):
        currency = nightly = total = None
    rating, scale = _positive(row.get("guestRating")), _positive(row.get("ratingScale"))
    images = row.get("images") if isinstance(row.get("images"), list) else []
    rooms = [
        f"{label_}: {row[field]}"
        for field, label_ in (("maxOccupancy", "sleeps"), ("bedrooms", "bedrooms"), ("bathrooms", "bathrooms"))
        if isinstance(row.get(field), int)
    ]
    try:
        return HotelItem(
            hotel_name=name,
            location=_plain(", ".join(str(place[k]) for k in ("city", "country") if place.get(k))),
            address=_plain(place["address"]) if place.get("address") else None,
            rating=f"{rating:g}/{scale:g}" if rating and scale else None,
            image_url=_web_address(images[0]) if images else None,
            room_details=", ".join(rooms) or None,
            nightly_price=nightly,
            total_price=total,
            currency=currency if (nightly or total) else None,
            price_information=(
                f"{currency} {nightly or total:g} {'per night' if nightly else 'total'}"
                if currency and (nightly or total)
                else "No price returned"
            ),
            source_url=url,
            source_urls=[url],
            provider=PROVIDER,
            data_label=label,
            retrieved_at=retrieved_at,
        )
    except ValidationError:
        return None


def stay_search(search: HotelSearchRequest, retrieved_at: datetime) -> ProviderResult:
    """One StayingAPI search, never retried."""
    mode = key_mode()

    def result(outcome: str, message: str, **extra: Any) -> ProviderResult:
        return ProviderResult(mode=mode, outcome=outcome, message=message, **extra)

    if mode == "not_configured":
        return result("missing_credentials", "No StayingAPI key is configured.")

    params: dict[str, Any] = {"location": search.destination, "platforms": PLATFORM, "limit": RESULT_LIMIT}
    if search.check_in:
        params |= {"checkIn": search.check_in.isoformat(), "checkOut": search.check_out.isoformat()}
    if search.guests:
        params["adults"] = search.guests
    if search.rooms:
        params["rooms"] = search.rooms
    if search.currency:
        params["currency"] = search.currency
    if search.max_price_per_night:
        params["priceMax"] = search.max_price_per_night

    try:
        status, body, headers = _get("/v1/search", params)
        rows = _refusal(status, body) or _rows(body, headers)
    except requests.Timeout:
        return result("timeout", "StayingAPI did not answer in time.")
    except requests.RequestException as exc:
        logger.warning("StayingAPI request failed: %s", type(exc).__name__)
        return result("api_error", "StayingAPI could not be reached.")

    if isinstance(rows, _Refused):
        logger.warning("StayingAPI: %s", rows.outcome)
        return result(rows.outcome, rows.message)

    label = "LIVE_API" if mode == "live" else "SANDBOX"
    hotels = [h for h in (_hotel(row, label, retrieved_at) for row in rows) if h]
    if not hotels:
        return (
            result(_MALFORMED.outcome, _MALFORMED.message)
            if rows
            else result("no_results", "StayingAPI returned no properties.")
        )
    message = (
        "Live StayingAPI results. Confirm availability and the final price on the booking site."
        if mode == "live"
        else "SANDBOX test data: sample properties, not real availability at this destination."
    )
    return result("found", message, data_label=label, hotels=hotels)


# --- Combined search ----------------------------------------------------------


def search_hotels(
    search: HotelSearchRequest,
    web_search: Callable[[str], list[dict[str, str]]],
    extract: Extractor | None = None,
    include_sandbox: bool = False,
) -> HotelSearchResponse:
    """Use live provider results if there are any, else web search.

    ``include_sandbox`` also runs a test key, for checking the integration.
    Travel plans leave it off, so fixtures never reach them.
    """
    retrieved_at = datetime.now(timezone.utc)
    mode = key_mode()
    if mode == "sandbox" and not include_sandbox:
        provider = ProviderResult(
            mode=mode, outcome="sandbox_only", message="Only a StayingAPI test key is configured."
        )
    else:
        provider = stay_search(search, retrieved_at)

    response = HotelSearchResponse(
        provider_status=provider,
        google_hotels_url=google_hotels_url(search),
        retrieved_at=retrieved_at,
        search=search,
    )
    if provider.data_label == "SANDBOX":
        response.sandbox_samples = provider.hotels
    if provider.data_label == "LIVE_API":
        response.hotels, response.data_label = provider.hotels, "LIVE_API"
        response.messages.append(provider.message)
        return response

    try:
        items = relevant_results(web_search(build_query(search)), search.destination)
    except Exception as exc:
        logger.warning("Hotel web search failed: %s", type(exc).__name__)
        response.failed = True
        response.messages.append("Hotel web search is unavailable. Use the external Google Hotels search.")
        return response

    if not items:
        response.messages.append("No relevant hotel pages were found. Use the external Google Hotels search.")
        return response
    response.data_label = "WEB_SEARCH"
    response.hotels = web_hotels(items, search.destination, retrieved_at, extract)
    response.guides = [
        HotelGuide(title=_plain(i["title"])[:120], url=i["url"], snippet=_without_prices(i["content"]))
        for i in items[:5]
    ]
    response.messages.append(
        "Found by web search. Prices, ratings and room availability were not checked."
    )
    return response


def format_hotels(response: HotelSearchResponse) -> str:
    """Markdown for the plan, built only from returned fields."""
    lines = [f"**{response.data_label}** — {' '.join(response.messages)}"]
    for hotel in response.hotels:
        details = [hotel.price_information] if hotel.data_label == "LIVE_API" else []
        details += [d for d in (hotel.rating and f"rating {hotel.rating}", hotel.address) if d]
        suffix = f": {', '.join(details)}" if details else ""
        lines.append(f"- **{hotel.hotel_name}** ({hotel.source_url}){suffix}")
    if response.guides:
        lines.append("Sources to compare:")
        lines += [f"- {g.title} ({g.url})" + (f": {g.snippet}" if g.snippet else "") for g in response.guides]
    lines.append(
        f"External search (not verified by TripMate, not a booking): {response.google_hotels_url}"
    )
    return "\n".join(lines)
