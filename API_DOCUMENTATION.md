# API Documentation

Base URL: `http://127.0.0.1:8000`

## Endpoints

### `GET /`
Serves the TripMate AI web interface (`templates/index.html`).

### `GET /health`
Returns API, PostgreSQL pool, and LangSmith observability status.

### `POST /api/travel`
Starts a new travel-planning workflow and pauses at `human_approval` (unless blocked by guardrail).
- **Body:** `{ "message": "Plan a 5-day trip to Japan", "thread_id": null }`
- **Responses:** `200 OK` (with `thread_id`, `requires_approval`, `itinerary`, `agent_execution_status`, `agent_outputs`, `revision_count`), `400` (empty message), `409` (thread awaiting approval), `502`/`503` (AI provider error / usage limit, retryable), `500` (sanitized internal error).

### `POST /api/travel/approve`
Resumes a paused thread at `human_approval`.
- **Body:** `{ "thread_id": "user_...", "approved": true|false, "feedback": "..." }`
- **Behavior:** If `approved=false`, `feedback` is required (`400` if empty); regenerates draft via `itinerary_agent` up to `MAX_REVISIONS` and pauses again with `requires_approval=true`. If `approved=true`, finalizes via `final_agent`.
- **Responses:** `200 OK`, `400` (missing feedback), `409` (thread not found or already completed), `502`/`503` (AI provider error / usage limit; send the same request again to continue), `500` (sanitized internal error).

### `GET /api/travel/{thread_id}`
Retrieves the latest checkpointed state for `thread_id` (`404` if not found).

### `GET /api/agents/status?thread_id=...`
Returns per-agent execution statuses (`pending`, `running`, `completed`, `failed`, `skipped`, or `idle` when `thread_id` is omitted).

### `GET /api/history?limit=20`
Returns recent tracked conversation summaries.
