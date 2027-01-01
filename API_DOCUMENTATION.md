# API Documentation

Base URL: `http://127.0.0.1:8000`

## Authentication
Every `/api/` endpoint except register and login needs a session cookie. Requests that change something (`POST`) also need the `X-CSRF-Token` header, with the value returned by register, login or `me`.

| Endpoint | Body | Result |
|---|---|---|
| `POST /api/auth/register` | `{"email", "password"}` | Creates an account and signs in. `409` if the email is taken |
| `POST /api/auth/login` | `{"email", "password"}` | Signs in. `401` for a wrong email or password |
| `POST /api/auth/logout` | none | Ends the session |
| `GET /api/auth/me` | none | `{"email", "csrf_token"}` |

Passwords are 10 to 128 characters. Sessions last 7 days (`SESSION_TTL_HOURS`).

| Status | Meaning |
|---|---|
| `401` | Not signed in, or the session expired |
| `403` | Missing or wrong CSRF token, or a request from another site |
| `404` | The thread does not exist or belongs to someone else |
| `429` | Too many logins, new accounts, or provider requests |

Limits: 5 failed logins per address and email and 30 per address in 15 minutes; 5 registrations per address per hour; 30 planning, hotel and flight-status requests per user per hour (`USER_HOURLY_REQUEST_LIMIT`).

## Endpoints

### `GET /`
Serves the TripMate AI web interface (`templates/index.html`).

### `GET /health`
Returns API, PostgreSQL pool, and LangSmith observability status.

### `POST /api/travel`
Starts a new travel-planning workflow. It pauses for missing trip details or at `human_approval` (unless blocked by guardrail).
- **`pending_action`** tells the pauses apart in every trip response: `"clarification"` (answer `clarification_questions`), `"approval"` (review the draft), `"retry"` (answers are saved but a later step failed), or `null`.
- **Body:** `{ "message": "Plan a 5-day trip to Japan", "thread_id": null }`
- **Responses:** `200 OK` (with `thread_id`, `requires_approval`, `itinerary`, `agent_execution_status`, `agent_outputs`, `revision_count`), `400` (empty message), `409` (thread awaiting approval or trip details), `502`/`503` (AI provider error / usage limit, retryable), `500` (sanitized internal error).

### `POST /api/travel/clarify`
Answers the questions of a thread whose `pending_action` is `"clarification"`, then continues the same thread.
- **Body:** `{ "thread_id": "user_...", "answers": { "dates": "next Monday for 5 days", "origin": "Delhi" }, "skip": false }`
- **Fields:** `destination`, `dates`, `origin`, `travelers`, `budget`; each answer is natural language, up to 500 characters.
- **Behavior:** Required details that are still missing are asked once more; planning then continues without them. `skip=true` continues immediately. When `pending_action` is `"retry"`, send empty `answers` to rerun only the unfinished steps.
- **Responses:** `200 OK`, `400` (no answer given), `409` (thread not found or not waiting for details), `422` (unknown field or answer too long), `502`/`503` (AI provider error / usage limit, retryable), `500` (sanitized internal error).

### `POST /api/travel/approve`
Resumes a paused thread at `human_approval`.
- **Body:** `{ "thread_id": "user_...", "approved": true|false, "feedback": "..." }`
- **Behavior:** If `approved=false`, `feedback` is required (`400` if empty); regenerates draft via `itinerary_agent` up to `MAX_REVISIONS` and pauses again with `requires_approval=true`. If `approved=true`, finalizes via `final_agent`.
- **Responses:** `200 OK`, `400` (missing feedback), `409` (thread not found or already completed), `502`/`503` (AI provider error / usage limit; send the same request again to continue), `500` (sanitized internal error).

### `POST /api/flights/search`
Validates a flight search and returns an external Google Flights link. No live fare provider is configured, so `data_label` is `UNAVAILABLE` and `offers` is empty.

```json
{"origin": "DEL", "destination": "NRT", "departure_date": "2027-02-10", "return_date": "2027-02-15", "trip_type": "round_trip"}
```

`trip_type` is `one_way` (no `return_date`) or `round_trip`. Places are city names, or 3 capital letters checked as IATA codes. Extra fields such as passengers or cabin class are not supported. Invalid input returns `400` with `{"success": false, "error": "..."}`. A success response has `data_label`, `provider`, `offers`, `message`, `retrieved_at`, `search`, `google_flights_url` and `notes`.

### `POST /api/flights/status`
Looks up a numbered flight in Aviationstack. This is flight status, not ticket search.

```json
{"flight_number": "AI306", "flight_date": "2027-01-01"}
```

`flight_number` is an IATA number. `flight_date` is optional and is matched against the records returned, because the free plan cannot filter by date. Invalid input returns `400`. Otherwise the response has `data_label` (`LIVE_API`, `UNAVAILABLE` or `ERROR`), `outcome`, `message`, `records` and `retrieved_at`.

| `outcome` | `data_label` |
|---|---|
| `found` | `LIVE_API` |
| `no_match`, `missing_credentials`, `restricted`, `quota_exhausted` | `UNAVAILABLE` |
| `timeout`, `api_error`, `malformed_response` | `ERROR` |

Times are passed through as Aviationstack sends them; they appear to be airport local time, but this is not verified. Each call uses one request of the monthly quota and is not retried or cached.

### `POST /api/hotels/search`
Searches hotels. It does not reserve or pay for anything.

```json
{"destination": "Tokyo", "check_in": "2027-02-10", "check_out": "2027-02-14", "guests": 2, "rooms": 1}
```

Only `destination` is required. `check_in` and `check_out` go together (at most 30 nights). Optional: `guests` (1-30), `rooms` (1-9, not more than guests), `budget` (free text, used to word the web search), `max_price_per_night` with `currency`, and `preferences`. Invalid input returns `400`.

The response has `data_label`, `hotels`, `guides`, `provider_status`, `sandbox_samples`, `messages`, `google_hotels_url`, `retrieved_at` and `search`.

| `data_label` | Meaning |
|---|---|
| `LIVE_API` | StayingAPI live key. Prices are as returned; availability is still unconfirmed |
| `WEB_SEARCH` | Hotel names found in Tavily results. No prices, ratings or availability |
| `UNAVAILABLE` | Nothing usable; use `google_hotels_url` |

With a `stay_test_` key, StayingAPI sample properties appear only in `sandbox_samples`, labelled `SANDBOX`. They are not hotels at the destination and are never used in travel plans. A `stay_live_` key spends credits on every search.

### `GET /api/travel/{thread_id}`
Retrieves the latest checkpointed state for `thread_id` (`404` if not found).

### `GET /api/agents/status?thread_id=...`
Returns per-agent execution statuses (`pending`, `running`, `completed`, `failed`, `skipped`, or `idle` when `thread_id` is omitted).

### `GET /api/history?limit=20`
Returns recent tracked conversation summaries.
