# TripMate AI – Phase 0 Project Audit

**Audit Date:** 2026-12-29  
**Repository:** `Multi-Agent-System-using-LangGraph-MCP-Supervisor-Guardrails-HITL`  
**Scope:** Full read-only inspection and baseline verification prior to Phase 1.

---

## 1. Repository Inventory

| File | Role | Lines |
| :--- | :--- | ---: |
| `app.py` | FastAPI web server, static/template mounting, API endpoints (`/`, `/api/travel`, `/api/travel/approve`, `/health`, `/favicon.ico`) | 160 |
| `backend.py` | `TravelState`, input guardrail, Supervisor, 5 specialist/synthesis agents, HITL `interrupt()`, LangGraph wiring, PostgreSQL `PostgresSaver` | 843 |
| `mcp_client.py` | `MultiServerMCPClient` setup for `tavily`, `aviationstack`, and `weather`; tool wrappers and `extract_destination` | 322 |
| `custom_weather_mcp_server.py` | FastMCP stdio server calling OpenWeatherMap `/weather` and `/forecast` | 150 |
| `templates/index.html` | Single-page UI with prompt input, workflow card, result card, HITL approval card | 136 |
| `static/script.js` | Frontend fetch logic, `marked.parse` rendering, `html2pdf` export, `localStorage` thread persistence | 299 |
| `static/style.css` | Dark-theme glassmorphic UI styles | 617 |
| `requirements.txt` | Pinned Python dependencies (20 packages) | 20 |
| `Dockerfile` | `python:3.11-slim` container running `uvicorn app:app --host 0.0.0.0 --port 8000` | 23 |
| `.env.example` | Environment variable template (`GROQ_API_KEY`, `DATABASE_URL`, `TAVILY_API_KEY`, `AVIATION_STACK_API_KEY`, `OPENWEATHER_API_KEY`) | 14 |

---

## 2. Baseline Verification Results

### Environment & Prerequisites
- **Python Virtual Environment:** `.venv` created with Python 3.12.10; all 20 packages in `requirements.txt` installed cleanly.
- **`.env` Credentials:** All core keys (`GROQ_API_KEY`, `DATABASE_URL`, `TAVILY_API_KEY`, `AVIATION_STACK_API_KEY`, `OPENWEATHER_API_KEY`, `LANGSMITH_API_KEY`, `LANGSMITH_TRACING`) are present.
- **`uvx` CLI:** Available at `C:\Users\pares\.local\bin\uvx.exe`.

### Baseline Checks Executed
1. **App Import & PostgreSQL Checkpointer (`import app`):**
   - **Result:** Passed (`app imported successfully`).
   - **Observation:** Importing `app.py` immediately triggers `psycopg.connect(DATABASE_URL, ...)` and `checkpointer.setup()` at module import time in `backend.py`. Without network access, importing `app` fails immediately with `psycopg.OperationalError`.
2. **FastAPI Endpoints (`fastapi.testclient.TestClient`):**
   - `GET /health` -> `200 OK`: `{'status': 'ok', 'message': 'TripMate AI API is running', 'features': ['supervisor_agent', 'input_guardrail', 'human_in_the_loop']}`
   - `GET /` -> `200 OK`
3. **MCP Server Connectivity (`mcp_client.get_all_tools()`):**
   - `tavily`: **OK** -> `tavily_search`, `tavily_extract`, `tavily_crawl`, `tavily_map`, `tavily_research`
   - `aviationstack`: **OK** -> `get_flight_status`, `flights_with_airline`, `historical_flights_by_date`, `flight_arrival_departure_schedule`, `future_flights_arrival_departure_schedule`, `random_aircraft_type`, `random_airplanes_detailed_info`, `random_countries_detailed_info`, `random_cities_detailed_info`, `list_airports`, `list_airlines`, `list_routes`, `list_taxes`
   - `weather`: **OK** -> `get_current_weather`, `get_forecast`

---

## 3. Problems Identified in Actual Source Code

### 3.1 Guardrail & Supervisor (`backend.py`)
1. **Guardrail Fails Open (`backend.py:165-182`):** If `llm.invoke` or `_json_from_llm` raises an exception, `supervisor_agent` catches it and sets `allowed = True`. Any LLM outage or malformed response silently bypasses the guardrail.
2. **Coupled Guardrail and Supervisor (`backend.py:143-270`):** Both the guardrail check and supervisor routing live inside `supervisor_agent` instead of separate graph nodes, making independent testing, tracing, and failure handling harder.
3. **Fragile JSON Parsing (`backend.py:119-127`):** `_json_from_llm` uses `text.find("{")` and `text.rfind("}")` + `json.loads()` rather than Pydantic-validated structured output.
4. **Incomplete Constraint Extraction (`backend.py:130-138`):** `_empty_constraints()` only captures `destination`, `origin`, `duration`, `budget`, `travel_style`, `special_preferences`. Missing: `departure_date`, `return_date`, `number_of_travelers`, `currency`, `accommodation_preferences`, `clarification_required`, `clarification_questions`.
5. **Redundant Destination Extraction (`backend.py:415`, `mcp_client.py:297-322`):** `weather_agent` calls `extract_destination(state["user_query"])`, making an extra LLM call even when the Supervisor already extracted `destination`.

### 3.2 LangGraph Workflow & State (`backend.py`)
6. **Sequential Specialist Execution (`backend.py:667-715`):** `flight_agent`, `hotel_agent`, `weather_agent` are chained sequentially via `route_after_agent` instead of running in parallel via LangGraph fan-out/fan-in (`Send` API).
7. **Non-Parallel-Safe `TravelState` (`backend.py:68-95`):** `llm_calls: int` and other fields lack LangGraph reducers (`Annotated[..., operator.add]` or custom merge reducers). Running nodes in parallel would raise `InvalidUpdateError` on `llm_calls`.
8. **Missing State Tracking Fields (`backend.py:68-95`):** No `agent_execution_status`, `errors`, `itinerary_drafts`, `revision_count`, `execution_metadata`, or structured `agent_outputs`.
9. **Inaccurate `llm_calls` Accounting (`backend.py:379-407`, `413-444`):** `hotel_agent` makes 0 LLM calls (it only calls `tavily_mcp_search`) yet increments `llm_calls` by 1. `weather_agent` calls `extract_destination` (1 LLM call) yet does not increment `llm_calls`.

### 3.3 Human-in-the-Loop Revision Bug (`backend.py`)
10. **Broken Rejection/Revision Loop (`backend.py:712-713`):** `graph.add_edge("human_approval", "final_agent")` unconditionally routes both approvals and rejections to `final_agent`. When a user rejects a draft with feedback, `itinerary_agent` is never re-invoked to regenerate a revised draft, and no second `human_approval` interrupt occurs.
11. **No Revision Controls:** Missing `revision_count`, configurable maximum revision limit, draft history, and protection against re-approving already-completed threads.

### 3.4 Agent Outputs & MCP Reliability (`backend.py`, `mcp_client.py`, `custom_weather_mcp_server.py`)
12. **Unstructured String Outputs:** All agents return free-form markdown strings instead of validated Pydantic models, making it difficult to separate live retrieved data from estimates or enforce source attribution.
13. **`flight_agent` Tool Usage (`backend.py:327-335`):** Calls `aviation_mcp_call("list_airports")` and `list_airlines` with no filter args and truncates to `[:3000]` characters, ignoring `list_routes` and schedule/status tools.
14. **`hotel_agent` Raw Dump (`backend.py:366-399`):** Stores raw `tavily_mcp_search` output directly in `hotel_results` without validating relevance, filtering non-hotel links, or extracting structured hotel/source fields.
15. **No Timeouts, Retries, or Caching in MCP Layer (`mcp_client.py`, `custom_weather_mcp_server.py`):** No exponential backoff retries on transient MCP/HTTP errors, no client-side timeout wrappers around `client.get_tools` / `ainvoke`, and no caching or response timestamps/units metadata in `custom_weather_mcp_server.py`.

### 3.5 Backend, Database & API (`app.py`, `backend.py`)
16. **Import-Time DB Connection (`backend.py:722-729`):** `_conn = psycopg.connect(...)` and `checkpointer.setup()` run at module import time using a single global connection without pooling, lifecycle management, or graceful error handling.
17. **Event Loop Blocking (`app.py:16, 70, 111`):** `nest_asyncio.apply()` is used so synchronous `run_travel_agent` / `resume_travel_agent` can call `asyncio.run()` inside `async def` FastAPI routes, blocking the Uvicorn event loop.
18. **Thread Overwrite Risk (`backend.py:782-811`):** `run_travel_agent` resets all `TravelState` fields on every call even if an existing `thread_id` is passed.
19. **Error Detail Leakage & Missing Endpoints (`app.py:84-94`, `122-132`):** HTTP 500 responses return raw `str(exc)`. Endpoints `GET /api/travel/{thread_id}`, `GET /api/agents/status`, and `GET /api/history` do not exist.

### 3.6 Frontend (`templates/index.html`, `static/script.js`)
20. **Unsanitized HTML Rendering (`static/script.js:50-56`):** `element.innerHTML = marked.parse(markdown || "")` renders raw HTML/Markdown without sanitization (e.g., DOMPurify), creating an XSS risk.
21. **Incomplete HITL & Status UX (`static/script.js`, `templates/index.html`):**
    - `submitApproval` unconditionally calls `hideApproval()` and renders the result as final, even if `requires_approval` is `true` after a revision loop.
    - No "New Conversation" button or conversation history panel.
    - No per-agent execution status (`Pending`, `Running`, `Completed`, `Failed`, `Skipped`) or individual agent output inspection.
    - No revision counter or revision history display.

### 3.7 Testing & Observability
22. **No Automated Tests:** There is no `tests/` directory and `pytest` is not in `requirements.txt`.
23. **No LangSmith Integration:** `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, and `LANGCHAIN_PROJECT` are not configured or documented in `.env.example` or an observability helper.
