"""Deterministic travel-date resolution, so date arithmetic never depends on the LLM."""

import re
from datetime import date, timedelta
from typing import Any, NamedTuple

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

_NUMBER = r"\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))
_WEEKDAY = "|".join(_WEEKDAYS)
_MONTH = "|".join(f"{name}|{name[:3]}" for name in _MONTHS) + "|sept"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?"
_RANGE = r"\s*(?:-|–|to|until|till|through)\s*"
_YEAR = r"(?:,?\s*(?P<year>\d{4}))?"

# Earlier patterns win where matches overlap.
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DAY_FIRST = re.compile(
    rf"\b(?P<d1>{_DAY})(?:{_RANGE}(?P<d2>{_DAY}))?\s+(?:of\s+)?(?P<month>{_MONTH})\b{_YEAR}", re.I
)
_MONTH_FIRST = re.compile(
    rf"\b(?P<month>{_MONTH})\s+(?P<d1>{_DAY})(?:{_RANGE}(?P<d2>{_DAY}))?\b(?!\d){_YEAR}", re.I
)
_RELATIVE = re.compile(
    rf"\b(?:(?P<after>day after tomorrow)|(?P<tomorrow>tomorrow)|(?P<today>today|tonight)"
    rf"|in\s+(?P<n1>{_NUMBER})\s+(?P<u1>day|week)s?\b(?!\s+(?:trip|tour|itinerary))"
    rf"|(?P<n2>{_NUMBER})\s+(?P<u2>day|week)s?\s+from\s+(?:now|today)"
    rf"|(?P<mod>this|next|coming|upcoming|on)\s+(?P<name>{_WEEKDAY}|weekend))\b",
    re.I,
)
_BARE_DAY = re.compile(rf"\b(?P<name>{_WEEKDAY}|weekend)\b", re.I)
_RETURN_CONTEXT = re.compile(
    r"\b(?:return(?:ing)?|back|until|till|by|end(?:ing)?)\s+(?:home\s+)?(?:on\s+)?$", re.I
)

_MONTH_PERIOD = re.compile(
    rf"\b(?:(?P<lead>in|during|early|mid|late|this|next|around)[\s-]+)?(?P<month>{_MONTH})\b(?:\s+(?P<year>\d{{4}}))?",
    re.I,
)
_NEXT_PERIOD = re.compile(r"\b(this|next)\s+(week|month)\b", re.I)
_NAMED_PERIOD = re.compile(
    r"\b(?:spring|summer|autumn|fall|winter|monsoon|christmas|new year|easter|diwali|eid)\b", re.I
)
_DURATION = re.compile(
    rf"(?<!\bin )\b({_NUMBER})[\s-]*(day|night|week|month)s?\b(?!\s+(?:from|later|after|before)\b)", re.I
)


class DateMatch(NamedTuple):
    start: date
    end: date | None
    relative: bool
    span: tuple[int, int]


def _number(text: str) -> int:
    return int(text) if text.isdigit() else _NUMBER_WORDS[text.lower()]


def _month_number(name: str) -> int:
    return next(i for i, month in enumerate(_MONTHS, 1) if month.startswith(name.lower()[:3]))


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _next_occurrence(month: int, day: int, today: date) -> date | None:
    """Return the first such day from today onwards."""
    for year in (today.year, today.year + 1):
        candidate = _safe_date(year, month, day)
        if candidate and candidate >= today:
            return candidate
    return None


def _calendar_match(match: re.Match[str], today: date) -> tuple[date, date | None] | None:
    month = _month_number(match["month"])
    first, second = (
        int(re.sub(r"\D", "", match[key])) if match[key] else None for key in ("d1", "d2")
    )
    if match["year"]:
        start = _safe_date(int(match["year"]), month, first)
    else:
        start = _next_occurrence(month, first, today)
    if start is None:
        return None
    return start, _safe_date(start.year, month, second) if second else None


def _named_day(modifier: str, name: str, today: date) -> tuple[date, date | None]:
    """Resolve a weekday or weekend. "Next" means in the following Monday-Sunday week."""
    next_monday = today + timedelta(days=7 - today.weekday())
    if name == "weekend":
        if modifier == "next":
            saturday = next_monday + timedelta(days=5)
        elif today.weekday() == 6:
            return today, today
        else:
            saturday = today + timedelta(days=5 - today.weekday())
        return saturday, saturday + timedelta(days=1)

    weekday = _WEEKDAYS.index(name)
    if modifier == "next":
        return next_monday + timedelta(days=weekday), None
    ahead = (weekday - today.weekday()) % 7
    if ahead == 0 and modifier != "this":
        ahead = 7
    return today + timedelta(days=ahead), None


def _relative_match(match: re.Match[str], today: date) -> tuple[date, date | None]:
    if match["after"]:
        return today + timedelta(days=2), None
    if match["tomorrow"]:
        return today + timedelta(days=1), None
    if match["today"]:
        return today, None
    amount = match["n1"] or match["n2"]
    if amount:
        unit = (match["u1"] or match["u2"]).lower()
        return today + timedelta(days=_number(amount) * (7 if unit == "week" else 1)), None
    return _named_day(match["mod"].lower(), match["name"].lower(), today)


def _blank(text: str, span: tuple[int, int]) -> str:
    return text[: span[0]] + " " * (span[1] - span[0]) + text[span[1] :]


def _scan(text: str, today: date, bare_days: bool = False) -> tuple[list[DateMatch], str]:
    """Return the dates in ``text`` in order, and the text with those dates blanked out."""
    found: list[DateMatch] = []

    def collect(pattern: re.Pattern[str], resolver: Any, relative: bool) -> None:
        nonlocal text
        for match in list(pattern.finditer(text)):
            resolved = resolver(match)
            text = _blank(text, match.span())
            if resolved and resolved[0]:
                found.append(DateMatch(resolved[0], resolved[1], relative, match.span()))

    collect(_ISO, lambda m: (_safe_date(int(m[1]), int(m[2]), int(m[3])), None), False)
    collect(_DAY_FIRST, lambda m: _calendar_match(m, today), False)
    collect(_MONTH_FIRST, lambda m: _calendar_match(m, today), False)
    collect(_RELATIVE, lambda m: _relative_match(m, today), True)
    if bare_days:
        collect(_BARE_DAY, lambda m: _named_day("", m["name"].lower(), today), True)
    return sorted(found, key=lambda item: item.span), text


def _resolve_period(text: str, today: date, named: bool = True) -> str | None:
    """Return an approximate travel period such as "March 2027", or None."""
    match = _NEXT_PERIOD.search(text)
    if match:
        is_next = match[1].lower() == "next"
        if match[2].lower() == "week":
            monday = today - timedelta(days=today.weekday()) + timedelta(days=7 * is_next)
            return f"week of {monday.isoformat()}"
        month_index = today.month - 1 + is_next
        return f"{_MONTHS[month_index % 12].title()} {today.year + month_index // 12}"

    for match in _MONTH_PERIOD.finditer(text):
        # "may" is usually a verb unless something marks it as a month.
        if match["month"].lower() == "may" and not (
            match["lead"] or match["year"] or text.strip().lower() == "may"
        ):
            continue
        month = _month_number(match["month"])
        year = int(match["year"]) if match["year"] else today.year + (month < today.month)
        if (year, month) < (today.year, today.month):
            continue
        part = (match["lead"] or "").lower()
        prefix = f"{part} " if part in {"early", "mid", "late"} else ""
        return f"{prefix}{_MONTHS[month - 1].title()} {year}"

    if named and _NAMED_PERIOD.search(text):
        return " ".join(text.split())[:60]
    return None


def extract_duration(text: str) -> str | None:
    """Return a trip length such as "5 days" from free text, or None."""
    match = _DURATION.search(text)
    if not match:
        return None
    amount = _number(match[1])
    return f"{amount} {match[2].lower()}{'' if amount == 1 else 's'}"


def normalize_trip_dates(
    constraints: dict[str, Any], user_text: str, today: date
) -> dict[str, Any]:
    """Return constraints whose departure and return dates are valid ISO dates or None.

    The LLM only says which words mean departure or return. Relative wording is
    resolved here, and a period such as "next month" is stored in
    ``travel_period`` instead of being turned into an invented exact date.
    """
    result = dict(constraints)
    raw_departure = str(result.get("departure_date") or "")
    raw_return = str(result.get("return_date") or "")

    departures, departure_rest = _scan(raw_departure, today, bare_days=True)
    returns, _ = _scan(raw_return, today, bare_days=True)
    in_text, text_rest = _scan(user_text, today)
    text_period = _resolve_period(text_rest, today, named=False)

    start = departures[0].start if departures else None
    end = (departures[-1].end or (departures[-1].start if len(departures) > 1 else None)) if departures else None
    if returns:
        end = returns[-1].end or returns[-1].start

    # The user's own relative wording outranks a date the LLM calculated from it.
    if len(in_text) == 1 and in_text[0].relative and (start or not text_period):
        only = in_text[0]
        if _RETURN_CONTEXT.search(user_text[: only.span[0]]):
            end = only.end or only.start
        else:
            start = only.start
            # With one date and a trip length, any return date is the LLM's own calculation.
            end = only.end or (None if result.get("duration") else end)

    def upcoming(value: date | None) -> date | None:
        if value and value < today and str(value.year) not in user_text:
            return _next_occurrence(value.month, value.day, today)
        return value if value and value >= today else None

    start, end = upcoming(start), upcoming(end)
    if start and end and end < start:
        # "28 December to 3 January": the return date belongs to the following year.
        rolls_over = str(end.year) not in user_text
        end = _next_occurrence(end.month, end.day, start) if rolls_over else None
    # A weekend only sets the return date when no trip length was given.
    if result.get("duration") and not returns and in_text and in_text[0].relative and in_text[0].end:
        end = None

    result["departure_date"] = start.isoformat() if start else None
    result["return_date"] = end.isoformat() if end else None
    result["travel_period"] = None if start else (
        _resolve_period(str(result.get("travel_period") or ""), today)
        or _resolve_period(departure_rest, today)
        or text_period
    )
    return result
