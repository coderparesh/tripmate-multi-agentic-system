# TripMate AI – Current Architecture (Phase 0 Baseline)

## 1. High-Level System Overview

TripMate AI is currently a 4-file Python backend (`app.py`, `backend.py`, `mcp_client.py`, `custom_weather_mcp_server.py`) paired with a vanilla HTML/CSS/JS frontend (`templates/index.html`, `static/style.css`, `static/script.js`) and a PostgreSQL-backed LangGraph checkpointer.

```
Browser (index.html + script.js)
   │
   │ POST /api/travel, POST /api/travel/approve, GET /health
   ▼
FastAPI (app.py)  [nest_asyncio.apply()]
   │
   │ synchronous run_travel_agent() / resume_travel_agent()
   ▼
LangGraph StateGraph (backend.py) ◄──► PostgreSQL (PostgresSaver, global _conn)
   │
   ├──► Groq LLM (llama-3.3-70b-versatile)
   └──► MCP Client (mcp_client.py)
           ├── Tavily MCP (streamable_http)
           ├── AviationStack MCP (stdio via uvx aviationstack-mcp)
           └── Custom Weather MCP (stdio via custom_weather_mcp_server.py)
```

---

## 2. Current LangGraph Workflow

In `backend.py`, the graph executes specialists **sequentially** via `route_after_agent`, and `human_approval` always transitions to `final_agent`:

```mermaid
flowchart TD
    START((START)) --> supervisor["supervisor (Guardrail + Routing)"]
    supervisor -->|guardrail_allowed = false| guardrail_blocked["guardrail_blocked"]
    guardrail_blocked --> END1((END))

    supervisor -->|first selected agent| specialists["flight_agent -> hotel_agent -> weather_agent -> budget_agent (sequential)"]
    specialists --> itinerary_agent["itinerary_agent"]
    itinerary_agent --> human_approval["human_approval (interrupt)"]
    human_approval --> final_agent["final_agent (always, even on rejection)"]
    final_agent --> END2((END))
```

### Current Routing Logic
- `route_from_supervisor(state)` checks `guardrail_allowed` and returns the first agent in `AGENT_ORDER = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"]` that is present in `selected_agents`.
- `route_after_agent(current_agent)` advances linearly through `AGENT_ORDER` until `itinerary_agent`.
- `itinerary_agent` has a static edge to `human_approval`.
- `human_approval` has a static edge to `final_agent`.

---

## 3. Current `TravelState` (`backend.py`)

| Field | Type | Purpose |
| :--- | :--- | :--- |
| `messages` | `Annotated[list[AnyMessage], operator.add]` | Conversation/agent message log |
| `user_query` | `str` | Original user prompt |
| `guardrail_allowed` | `bool` | Whether input passed guardrail |
| `guardrail_reason` | `str` | Reason if blocked or fallback note |
| `selected_agents` | `list[str]` | Ordered list of agents chosen by Supervisor |
| `trip_constraints` | `dict[str, Any]` | `destination`, `origin`, `duration`, `budget`, `travel_style`, `special_preferences` |
| `supervisor_reasoning` | `str` | Supervisor routing explanation |
| `flight_results` | `str` | Output from `flight_agent` |
| `hotel_results` | `str` | Raw Tavily search output from `hotel_agent` |
| `weather_results` | `str` | Current weather + forecast string from `weather_agent` |
| `budget_results` | `str` | Budget analysis markdown from `budget_agent` |
| `itinerary` | `str` | Draft itinerary markdown from `itinerary_agent` |
| `approval_request` | `str` | Prompt shown to user at HITL pause |
| `approved` | `bool` | Human review decision |
| `human_feedback` | `str` | Revision feedback from human review |
| `final_response` | `str` | Final polished markdown from `final_agent` |
| `llm_calls` | `int` | Counter (no reducer; manually incremented) |

---

## 4. Current MCP Integrations (`mcp_client.py`)

| Server | Transport | Tools Used | Called By |
| :--- | :--- | :--- | :--- |
| `tavily` | `streamable_http` | `tavily_search` | `hotel_agent` |
| `aviationstack` | `stdio` (`uvx aviationstack-mcp`) | `list_airports`, `list_airlines` | `flight_agent` |
| `weather` | `stdio` (`custom_weather_mcp_server.py`) | `get_current_weather`, `get_forecast` | `weather_agent` |

---

## 5. Current API & Frontend

- `GET /`: Serves `templates/index.html`.
- `GET /health`: Returns static JSON status and feature list.
- `POST /api/travel`: Calls `run_travel_agent(message, thread_id)`, generating a `user_<uuid>` thread ID if omitted, and returns serialized `TravelState` + `requires_approval`.
- `POST /api/travel/approve`: Calls `resume_travel_agent(thread_id, approved, feedback)` with `Command(resume=...)`.
- `static/script.js`: Persists `travel_thread_id` in `localStorage`, renders markdown via `marked.parse()`, and exports PDF via `html2pdf.js`.
