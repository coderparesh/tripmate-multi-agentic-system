# Testing Guide

Automated tests use `pytest` and mock all external LLM, MCP, and PostgreSQL calls so the suite runs offline without paid API usage.

## Run All Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```

## Offline and live
The suite uses fakes for every provider and database call, so it needs no credentials and spends no quota. Only `tests/test_auth_postgres.py` needs a database, and is skipped without `AUTH_TEST_DATABASE_URL`. There are no automated tests against live providers.

## Test Modules
- `tests/test_auth.py`: registration, login, sessions, CSRF, rate limits and thread ownership (offline). Other test modules run as a signed-in test user (`tests/conftest.py`).
- `tests/test_auth_postgres.py`: the SQL itself, in a temporary schema that is dropped afterwards. Runs only when `AUTH_TEST_DATABASE_URL` is set.
- `tests/test_hotels.py`: hotel input validation, web result filtering and deduplication, StayingAPI failures and sandbox handling, the Hotel Agent and `POST /api/hotels/search`. All providers are mocked.
- `tests/test_flights.py`: flight input validation, provider success and failures with fake providers (no network, no live fares), Google Flights links, the flight agent and `POST /api/flights/search`.
- `tests/test_flight_status.py`: flight status with mocked HTTP (no quota used): failures, key redaction, detection, routing and `POST /api/flights/status`.
- `tests/test_guardrails.py`: Valid/unrelated/empty requests and fail-closed error handling.
- `tests/test_supervisor.py`: Targeted vs. full-trip routing, constraint extraction, clarification flags, invalid agent rejection, fallback behavior.
- `tests/test_graph_and_hitl.py`: Parallel `Send` fan-out, `aggregate_results`, `llm_calls` reducer, HITL rejection -> draft regeneration -> approval, `MAX_REVISIONS`, completed-thread protection.
- `tests/test_clarification.py`: Missing details, natural-language answers, relative dates, clarification vs. approval pauses, retry without rerunning finished agents, `/api/travel/clarify`.
- `tests/test_weather.py`: Travel-date windows, forecast horizon, historical labelling, provider fallbacks, attribution, cache hit/miss/expiry, coordinate validation.
- `tests/test_weather_performance.py`: Cold vs. subsequent lookup latency, one shared server process, restart after failure, shutdown cleanup, concurrency, HTTP session reuse.
- `tests/test_mcp.py`: Weather server validation/caching/timestamps, Tavily URL sanitization, missing credentials, timeouts, and exponential-backoff retries.
- `tests/test_api.py`: `/health`, `/api/travel`, `/api/travel/approve`, `/api/travel/{thread_id}`, `/api/agents/status`, `/api/history`.
- `tests/test_regressions.py`: Real MCP payload shapes, API-key redaction, prompt token budget, retry after a failed step, rate-limit responses.
