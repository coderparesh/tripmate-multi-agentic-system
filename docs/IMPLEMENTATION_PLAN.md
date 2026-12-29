# TripMate AI – Implementation Plan

This document outlines the phased upgrade plan from the Phase 0 baseline to a modular, reliable, observable, and tested multi-agent travel planner.

---

## Target Modular Structure

Refactor gradually while preserving existing imports (`app.py`, `backend.py`, `mcp_client.py`, `custom_weather_mcp_server.py` remain valid entrypoints/facades):

```
tripmate-ai/
├── agents/
│   ├── supervisor.py
│   ├── flight_agent.py
│   ├── hotel_agent.py
│   ├── weather_agent.py
│   ├── budget_agent.py
│   ├── itinerary_agent.py
│   └── final_agent.py
├── graph/
│   ├── state.py
│   ├── workflow.py
│   ├── routing.py
│   └── nodes.py
├── guardrails/
│   └── input_guardrail.py
├── mcp/
│   ├── client.py
│   └── weather_server.py
├── models/
│   ├── travel.py
│   ├── agents.py
│   └── responses.py
├── database/
│   └── checkpoint.py
├── services/
│   ├── travel_service.py
│   └── observability.py
├── tests/
├── docs/
├── templates/
├── static/
├── app.py
├── backend.py
├── mcp_client.py
├── custom_weather_mcp_server.py
├── requirements.txt
├── .env.example
└── README.md
```

---

## Phased Execution Roadmap

### Phase 1 – Supervisor Agent and Guardrail Enhancement
- Separate `input_guardrail` from `supervisor_agent` into distinct nodes/modules (`guardrails/input_guardrail.py`, `agents/supervisor.py`).
- Replace fail-open guardrail behavior with controlled failure handling (explicit error/blocked state on LLM/parse failure).
- Add Pydantic schemas (`models/travel.py`, `models/agents.py`) for `TripConstraints` (origin, destination, departure_date, return_date, duration, number_of_travelers, budget, currency, travel_style, accommodation_preferences, special_requirements) and `SupervisorDecision` (`selected_agents`, `trip_constraints`, `reasoning`, `clarification_required`, `clarification_questions`).
- Validate selected agents against `KNOWN_AGENTS` and ensure `itinerary_agent` is included for complete travel-planning requests.

### Phase 2 – LangGraph Workflow and Parallel Execution
- Refactor `TravelState` (`graph/state.py`) with reducer-safe fields (`llm_calls`, `agent_execution_status`, `errors`, `agent_outputs`, `itinerary_drafts`, `revision_count`, `execution_metadata`).
- Implement dynamic parallel fan-out via LangGraph `Send` API for independent specialists (`flight_agent`, `hotel_agent`, `weather_agent`).
- Add a dedicated `aggregate_results` node before `budget_agent` and `itinerary_agent`.

### Phase 3 – Human-in-the-Loop Revision Workflow
- Fix the `human_approval` conditional edge (`graph/routing.py`):
  - `approved == True` -> `final_agent` -> `END`
  - `approved == False` -> increment `revision_count`, store `human_feedback` and draft history -> route back to `itinerary_agent` -> `human_approval` (interrupt again).
- Enforce configurable `MAX_REVISIONS` and prevent re-approvals on already completed threads.
- Update `app.py` and `static/script.js` to support multi-round revision loops.

### Phase 4 – Structured Agent Outputs and MCP Reliability
- Add Pydantic response models (`FlightResult`, `HotelResult`, `WeatherResult`, `BudgetResult`, `ItineraryResult`) in `models/agents.py`.
- Improve `mcp/client.py` (timeouts, exponential-backoff retries, structured error reporting, `list_routes` / filtered AviationStack usage, validated Tavily hotel extraction).
- Improve `mcp/weather_server.py` (city validation, TTL caching, timestamps, units).
- Ensure `weather_agent` reuses Supervisor-extracted destination before falling back to LLM extraction.

### Phase 5 – Backend, Database, and API Improvements
- Move PostgreSQL connection and `PostgresSaver` setup out of module import time into `database/checkpoint.py` with FastAPI lifespan management and connection pooling.
- Avoid blocking the FastAPI event loop (`asyncio.to_thread` / async graph invocation where appropriate).
- Add `GET /api/travel/{thread_id}`, `GET /api/agents/status`, `GET /api/history`.
- Sanitize HTTP 500 error responses and strengthen thread lifecycle management.

### Phase 6 – LangSmith Observability
- Add `services/observability.py` supporting `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, and `LANGCHAIN_PROJECT=tripmate-ai`.
- Ensure graceful no-op when LangSmith is unconfigured and zero key leakage.

### Phase 7 – Frontend Enhancement
- Update `templates/index.html`, `static/style.css`, `static/script.js`:
  - New conversation control & conversation history panel.
  - Per-agent status badges (`Pending`, `Running`, `Completed`, `Failed`, `Skipped`) and Supervisor reasoning display.
  - Revision count, draft history, and multi-round HITL review UI.
  - Live vs. estimated labels and source links in final itinerary.
  - Safe DOM rendering / HTML sanitization for Markdown output.

### Phase 8 – Testing and Quality Assurance
- Add `pytest` (and `pytest-asyncio`) to `requirements.txt`.
- Build unit & integration tests in `tests/` with mocked LLMs and MCP tools covering Supervisor, Guardrails, LangGraph parallel execution, HITL revision limits, MCP retries/timeouts, and FastAPI endpoints.

### Phase 9 – Documentation and Finalization
- Update `README.md`, `.env.example`, `requirements.txt`, and `docs/`.
- Create `SYSTEM_ARCHITECTURE.md`, `AGENT_WORKFLOW.md`, `MCP_INTEGRATION.md`, `API_DOCUMENTATION.md`, `LOCAL_SETUP.md`, and `TESTING.md`.
