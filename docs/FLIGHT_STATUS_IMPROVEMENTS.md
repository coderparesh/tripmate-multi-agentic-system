# Flight Status Improvements: Review and Plan

Status: **proposed, not implemented.** Reviewed on 2026-12-31 against the Phase 3B code in `services/flight_status.py`.

## Summary

| Area | Current behaviour | Proposed |
|---|---|---|
| Dates | Only `YYYY-MM-DD`, yesterday, today, tomorrow | Natural dates, resolved for status (nearest), with trip context |
| Timezones | Offset dropped, time labelled "local" without a check | Verified airport zone per time; labelled unverified otherwise |
| Status | Provider status shown as is | Derived from timestamps, shown beside the provider status |
| Intent | Needs a flight number and certain words | Recognises more questions and asks for a missing number |
| Security | No authentication | Unchanged here; Phase 5 |
| Interface | Formatted text | Unchanged here; panel in Phase 6 |

## Findings

### 1. Dates
- "Is AI306 delayed on 2 January?", "on 30 December" and "next Friday" are read as **no date**. Every returned date is then shown, so an unrelated day can look like the answer.
- `services/trip_dates.py` cannot be reused unchanged: it always picks the next occurrence, so on 31 December "30 December" becomes 2027-12-30. Trip planning needs that; status lookups need the nearest date.
- "today" uses the server's date. The provider's `flight_date` is the departure airport's date, and a container runs on UTC.
- No trip context is used. The frontend already sends the previous `thread_id`, so that trip's dates are available before a new thread starts.
- Only recent dates have been observed in results (the previous days and the current one). Future-date coverage on the free plan is unverified.

### 2. Timestamp semantics
Aviationstack marks every time `+00:00`. One live request for 100 landed flights shows the values are **airport local time**:

| Test | Read as UTC | Read as airport local |
|---|---|---|
| Actual arrivals that would be in the future (impossible for landed flights) | 32 of 100 | 0 of 100 |
| Flights crossing time zones: median gap from a distance-based duration estimate (6 flights) | 54 min | 10 min |

- The provider's `timezone` name gave the same offset as `airportsdata` for all 81 departures where both exist (compared for January offsets).
- `airportsdata`, already a dependency, has a zone for every airport it lists.
- Limits: this is one sample from one day. No Aviationstack documentation stating the semantics was found. Behaviour could change, or differ between airlines.

The current code is correct for this sample, but it states "local time" even when nothing confirms it, including when no zone is supplied.

### 3. Status accuracy
- The provider status is passed through. A flight was observed as `active` shortly before its scheduled departure.
- The provider's `delay` minutes and runway times are discarded.
- Without a date, only the first three records are shown, with no notice.

### 4. Intent detection
| Question | Today |
|---|---|
| Is my flight delayed? / Has my flight departed? / When will my flight land? | Not recognised; goes to trip planning |
| When will AI306 land? | Not recognised ("land" is missing) |
| Is the B737 delayed? | Looks up flight "B737", spending a request on an aircraft model |

The question is re-parsed from the original message in the supervisor, the Flight Agent and routing. A flight number given later as an answer would be lost, so it has to be stored in state.

## Proposed rules

### Dates
1. Precedence: date in the message, then the current trip's departure or return date, then none.
2. Accept ISO dates, "2 January", "Jan 2", yesterday, today, tomorrow and weekdays. Without a year, take the nearest occurrence to today. Ask when a numeric date such as 02/01 is ambiguous.
3. Judge "today" in the departure airport's zone.
4. Keep the provider's `flight_date` exactly as returned.
5. Show a record as a match only when its date equals the resolved date. Otherwise say there is no match, list the available dates, and show no times.
6. With no date, label the results by date and say that no date was given. Do not call any one of them "your flight".
7. Say when a date came from the trip context.

### Timezones
1. Take the zone from `airportsdata` by IATA code, and check it against the provider's zone.
2. If they agree, show local time and convert to UTC for comparisons.
3. If the airport is unknown or the zones disagree, show the time as "as reported, time zone unverified" and do no comparison with the current time.
4. If a converted *actual* time is in the future, mark it unverified.

### Status
Show both the provider's status and a derived one.

| Derived status | Rule |
|---|---|
| Cancelled, diverted, incident | Provider status only; never inferred |
| Landed | Actual arrival exists and is not in the future |
| Departed | Actual departure exists, no actual arrival |
| Delayed | Not departed, and estimated minus scheduled (or provider `delay`) is at least 15 minutes |
| Scheduled | None of the above and departure is still ahead |
| Unconfirmed | Departure time has passed with no actual time, or the provider status contradicts the times |

Lateness on a departed or landed flight is reported as actual minus scheduled. A missing value is shown as unavailable, not as "on time".

### Intent and missing flight number
- Recognise departure, arrival, landing, delay, cancellation and tracking wording about a specific flight.
- Do not treat general questions as lookups: compensation, cancellation policy, fare tracking, or "my flight lands at 9pm, plan my evening".
- Do not read aircraft models such as A380 or B737 as flight numbers unless the word "flight" precedes them.
- When the number is missing, ask for it with the existing clarification pause (new field `flight_number`). After an answer, look it up and finish. After a skip or repeated unreadable answers, finish with a short explanation. Never continue into trip planning.

## Phased plan

Each phase is implemented, tested and reviewed before the next.

### Phase A: Timezones and derived status
Comes first because it affects what users are told today.

| File | Change |
|---|---|
| `services/flight_status.py` | Keep `delay` and runway times, zone verification, derived status, truncation notice |
| `requirements.txt` | List `tzdata` (now installed only as a Windows dependency of `psycopg`) |
| `tests/test_flight_status.py` | Zone agreement and mismatch, unknown airport, daylight saving, each derived state, contradictions |
| `API_DOCUMENTATION.md` | New response fields |

Impact: the response gains fields; existing ones keep their names. No workflow change.

### Phase B: Dates and trip context

| File | Change |
|---|---|
| `services/flight_status.py` | Status date resolver, matching rules |
| `services/trip_dates.py` | Share the date parsing, with trip-planning behaviour unchanged |
| `backend.py` | Carry the previous trip's dates into a follow-up status question |
| `tests/test_flight_status.py` | Year boundary, weekdays, ambiguous dates, context precedence, no unrelated matches |

Impact: the existing clarification date tests must stay green.

### Phase C: Intent detection and missing number

| File | Change |
|---|---|
| `services/flight_status.py` | Wider detection, general-question and aircraft-model exclusions |
| `agents/supervisor.py` | Route status questions and request a missing number |
| `models/travel.py` | Add `flight_number` to `ClarificationField` |
| `graph/state.py` | Add one field holding the status query |
| `graph/routing.py`, `backend.py` | Read that field; handle the answer, skip and retry |
| `tests/`, `AGENT_WORKFLOW.md` | Detection examples, pause and resume, approval flow unaffected |

Impact: highest of the three, since it touches routing and state. `app.py` and the frontend render clarification generically and should need no change; the tests must confirm this. The input guardrail must be checked live with short questions such as "Is my flight delayed?".

No new paid services, caching or agents. Each status lookup stays one request with no retry. The free plan allows 100 requests a month for personal use.

## Security (Phase 5)

Implemented on 2026-12-31: every API endpoint requires sign-in, threads are restricted to their owner, and each user's provider-using requests are limited per hour. There is no separate monthly cap for flight-status lookups, so keep `ALLOW_REGISTRATION=false` on any shared deployment.

## Interface (Phase 6)

The dedicated flight-status panel remains a Phase 6 requirement. Until then, keep the formatted-text answer. The panel should show the provider and derived status, each time with its zone or "unverified", the data label, the retrieval time and the source.

## Decisions to confirm

| Question | Recommendation |
|---|---|
| Delay threshold | 15 minutes, the usual on-time convention |
| Use the previous trip's dates for status questions? | Yes, and say so in the answer |
| Add one field to `TravelState`? | Yes; without it a supplied flight number is lost |
| Run Phases A to C before Phase 4 (hotels)? | At least Phase A |
