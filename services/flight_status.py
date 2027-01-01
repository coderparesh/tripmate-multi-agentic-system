"""Flight status from Aviationstack. This is not ticket search: it has no fares or seats.

Each lookup is one request, never retried, because the free plan allows 100 a month.
The plan refuses the ``flight_date`` filter, so a date is matched against the
records returned for the flight number.
"""

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, NamedTuple

import requests
from pydantic import BaseModel, ConfigDict, Field, field_validator

import mcp_client

logger = logging.getLogger(__name__)

PROVIDER = "Aviationstack"
API_URL = "https://api.aviationstack.com/v1/flights"
TIMEOUT_SECONDS = 10

StatusLabel = Literal["LIVE_API", "UNAVAILABLE", "ERROR"]
Outcome = Literal[
    "found",
    "no_match",
    "missing_credentials",
    "restricted",
    "quota_exhausted",
    "timeout",
    "api_error",
    "malformed_response",
]


class _RedactAccessKey(logging.Filter):
    """Aviationstack takes its key in the URL, which urllib3 logs at debug level."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "access_key=" in message:
            record.msg = re.sub(r"(access_key=)[^&\s\"']+", r"\1[REDACTED]", message)
            record.args = ()
        return True


logging.getLogger("urllib3.connectionpool").addFilter(_RedactAccessKey())

# A two-character airline code (not two digits), then 1-4 digits.
_CODE = r"(?:[A-Z][A-Z0-9]|[0-9][A-Z])"
_FLIGHT_NUMBER = re.compile(rf"^{_CODE}\d{{1,4}}[A-Z]?$")


class FlightStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flight_number: str
    flight_date: date | None = None

    @field_validator("flight_number")
    @classmethod
    def _number(cls, value: str) -> str:
        number = re.sub(r"[\s-]", "", value).upper()
        if not _FLIGHT_NUMBER.match(number):
            raise ValueError("enter an IATA flight number such as AI306 or 6E2341")
        return number


class FlightStatusRecord(BaseModel):
    """One dated flight. Times are local airport times as supplied; missing stays None."""

    flight_date: str | None = None
    flight_number: str | None = None
    airline: str | None = None
    status: str | None = None
    departure_airport: str | None = None
    departure_iata: str | None = None
    departure_timezone: str | None = None
    scheduled_departure: str | None = None
    estimated_departure: str | None = None
    actual_departure: str | None = None
    arrival_airport: str | None = None
    arrival_iata: str | None = None
    arrival_timezone: str | None = None
    scheduled_arrival: str | None = None
    estimated_arrival: str | None = None
    actual_arrival: str | None = None


class FlightStatusResponse(BaseModel):
    data_label: StatusLabel
    outcome: Outcome
    message: str
    provider: str = PROVIDER
    flight_number: str
    flight_date: date | None = None
    records: list[FlightStatusRecord] = Field(default_factory=list)
    retrieved_at: datetime


def _text(value: Any) -> str | None:
    """A provider string, without its placeholders or anything that looks like markup."""
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"[<>\[\]`*|\r\n]", " ", value).strip()[:80]
    return None if cleaned.lower() in {"", "empty", "unknown", "null"} else cleaned


def _local_time(value: Any) -> str | None:
    """Drop the offset: Aviationstack sends airport local times marked "+00:00"."""
    match = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", str(value or ""))
    return f"{match[1]} {match[2]}" if match else None


def _record(row: Any) -> FlightStatusRecord | None:
    if not isinstance(row, dict):
        return None
    flight, airline, departure, arrival = (
        row.get(key) if isinstance(row.get(key), dict) else {}
        for key in ("flight", "airline", "departure", "arrival")
    )
    values: dict[str, Any] = {
        "flight_date": _text(row.get("flight_date")),
        "flight_number": _text(flight.get("iata")),
        "airline": _text(airline.get("name")),
        "status": _text(row.get("flight_status")),
    }
    for side, block, verb in (("departure", departure, "departure"), ("arrival", arrival, "arrival")):
        values[f"{side}_airport"] = _text(block.get("airport"))
        values[f"{side}_iata"] = _text(block.get("iata"))
        values[f"{side}_timezone"] = _text(block.get("timezone"))
        for kind in ("scheduled", "estimated", "actual"):
            values[f"{kind}_{verb}"] = _local_time(block.get(kind))
    record = FlightStatusRecord(**values)
    if not record.flight_number or not (record.status or record.scheduled_departure):
        return None
    return record


_API_ERRORS: dict[str, tuple[StatusLabel, Outcome, str]] = {
    **dict.fromkeys(
        ("missing_access_key", "invalid_access_key", "inactive_user"),
        ("UNAVAILABLE", "missing_credentials", "Aviationstack did not accept the API key."),
    ),
    **dict.fromkeys(
        ("function_access_restricted", "https_access_restricted"),
        ("UNAVAILABLE", "restricted", "The Aviationstack subscription does not permit this lookup."),
    ),
    "usage_limit_reached": (
        "UNAVAILABLE",
        "quota_exhausted",
        "The Aviationstack monthly request quota is used up.",
    ),
    "rate_limit_reached": (
        "UNAVAILABLE",
        "quota_exhausted",
        "Aviationstack is limiting request rate. Try again later.",
    ),
}


def get_flight_status(request: FlightStatusRequest) -> FlightStatusResponse:
    retrieved_at = datetime.now(timezone.utc)

    def respond(
        data_label: StatusLabel, outcome: Outcome, message: str, records: list | None = None
    ) -> FlightStatusResponse:
        return FlightStatusResponse(
            data_label=data_label,
            outcome=outcome,
            message=message,
            records=records or [],
            retrieved_at=retrieved_at,
            flight_number=request.flight_number,
            flight_date=request.flight_date,
        )

    key = mcp_client.AVIATION_STACK_API_KEY
    if not key:
        return respond(
            "UNAVAILABLE",
            "missing_credentials",
            "Flight status is not configured: set AVIATIONSTACK_API_KEY.",
        )

    malformed = ("ERROR", "malformed_response", "Aviationstack sent an unreadable response.")
    try:
        response = requests.get(
            API_URL,
            params={"access_key": key, "flight_iata": request.flight_number, "limit": 10},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        return respond("ERROR", "timeout", "Aviationstack did not answer in time.")
    except requests.RequestException as exc:
        # The exception text holds the request URL, and with it the key.
        logger.warning("Flight status request failed: %s", type(exc).__name__)
        return respond("ERROR", "api_error", "Aviationstack could not be reached.")

    try:
        payload = response.json()
    except ValueError:
        payload = None

    error = payload.get("error") if isinstance(payload, dict) else None
    if error:
        code = str(error.get("code")) if isinstance(error, dict) else ""
        logger.warning("Flight status refused: HTTP %s %s", response.status_code, code[:60])
        if code in _API_ERRORS:
            return respond(*_API_ERRORS[code])
    if response.status_code == 429:
        return respond(*_API_ERRORS["usage_limit_reached"])
    if error or response.status_code >= 400:
        return respond("ERROR", "api_error", f"Aviationstack failed (HTTP {response.status_code}).")

    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return respond(*malformed)

    parsed = [record for record in map(_record, rows) if record]
    if rows and not parsed:
        return respond(*malformed)

    records = [r for r in parsed if r.flight_number.upper() == request.flight_number]
    if not records:
        return respond(
            "UNAVAILABLE", "no_match", f"No flight {request.flight_number} was found."
        )
    if request.flight_date:
        wanted = [r for r in records if r.flight_date == request.flight_date.isoformat()]
        if not wanted:
            dates = ", ".join(sorted({r.flight_date for r in records if r.flight_date}))
            return respond(
                "UNAVAILABLE",
                "no_match",
                f"No record of {request.flight_number} on {request.flight_date}. "
                f"Aviationstack returned these dates: {dates or 'none'}.",
            )
        records = wanted
    records.sort(key=lambda r: r.flight_date or "", reverse=True)
    return respond("LIVE_API", "found", f"Status of {request.flight_number} from {PROVIDER}.", records)


# --- Chat requests ------------------------------------------------------------------

_STATUS_WORDS = re.compile(
    r"\b(?:status|on[\s-]time|delay(?:ed|s)?|cancel+ed|landed|departed|arrived|track(?:ing)?)\b", re.I
)
_OTHER_TOPICS = re.compile(
    r"\b(?:plan|trip|itinerary|hotels?|stay|weather|forecast|budget|book(?:ing)?|fares?|price|cheap)\b",
    re.I,
)
# Typed in capitals anywhere, or in any case straight after the word "flight".
_IN_TEXT = re.compile(
    rf"(?:\b({_CODE})[ -]?(\d{{1,4}})\b|(?i:\bflight\s+(?:number\s+|no\.?\s+)?({_CODE})(\d{{1,4}})\b))"
)
_DAY_WORDS = {"yesterday": -1, "today": 0, "tonight": 0, "tomorrow": 1}


class StatusQuery(NamedTuple):
    request: FlightStatusRequest
    status_only: bool


def detect_status_query(text: str) -> StatusQuery | None:
    """Recognise a question about a numbered flight's status. No LLM is involved."""
    match = _IN_TEXT.search(text or "")
    if not match or not _STATUS_WORDS.search(text):
        return None
    number = f"{match[1] or match[3]}{match[2] or match[4]}"

    flight_date = None
    iso = re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)
    word = re.search(r"\b(yesterday|today|tonight|tomorrow)\b", text, re.I)
    if iso:
        try:
            flight_date = date.fromisoformat(iso[0])
        except ValueError:
            pass
    elif word:
        flight_date = date.today() + timedelta(days=_DAY_WORDS[word[1].lower()])

    return StatusQuery(
        FlightStatusRequest(flight_number=number, flight_date=flight_date),
        status_only=not _OTHER_TOPICS.search(text),
    )


def format_status(result: FlightStatusResponse) -> str:
    """Write the result as Markdown using only the fields that were supplied."""
    lines = [
        f"### Flight status: {result.flight_number}",
        f"**{result.data_label}** — {result.message}",
    ]
    for record in result.records[:3]:
        title = " · ".join(
            filter(None, (record.flight_date, record.airline, record.status))
        )
        lines += ["", f"**{title or record.flight_number}**"]
        for side, verb in (("departure", "departure"), ("arrival", "arrival")):
            airport = getattr(record, f"{side}_airport")
            iata = getattr(record, f"{side}_iata")
            label = " ".join(filter(None, (airport, f"({iata})" if iata else None)))
            if label:
                lines.append(f"- {side.title()}: {label}")
            times = [
                f"{kind} {value}"
                for kind in ("scheduled", "estimated", "actual")
                if (value := getattr(record, f"{kind}_{verb}"))
            ]
            if times:
                lines.append(f"  - {', '.join(times)} (as reported; time zone not verified)")
    lines += [
        "",
        f"_Source: {result.provider}, retrieved {result.retrieved_at:%Y-%m-%d %H:%M} UTC. "
        "Confirm with the airline. This is flight status, not fares or seat availability._",
    ]
    return "\n".join(lines)
