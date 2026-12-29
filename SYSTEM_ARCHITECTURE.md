# System Architecture

TripMate AI uses a layered, modular architecture while keeping `app.py`, `backend.py`, `mcp_client.py`, and `custom_weather_mcp_server.py` as backward-compatible entrypoints.

```
Browser (templates/index.html + static/script.js + DOMPurify + marked + html2pdf)
   │
   │ HTTP/JSON (async FastAPI routes + asyncio.to_thread)
   ▼
FastAPI Server (app.py) ── Lifespan ──► PostgreSQL ConnectionPool (database/checkpoint.py)
   │                                            │
   ▼                                            ▼
LangGraph Workflow (backend.py + graph/) ◄──► PostgresSaver Checkpointer
   │
   ├──► Guardrail & Supervisor (guardrails/, agents/supervisor.py, models/)
   ├──► Groq LLM (openai/gpt-oss-120b, override with GROQ_MODEL)
   ├──► LangSmith Tracing (services/observability.py)
   └──► MCP Client (mcp_client.py)
           ├── Tavily MCP (streamable_http)
           ├── AviationStack MCP (stdio via uvx)
           └── Custom Weather MCP (custom_weather_mcp_server.py)
```

## Module Responsibilities
- `models/travel.py`: `TripConstraints`, `GuardrailDecision`, `SupervisorDecision`, `KNOWN_AGENTS`, `AGENT_ORDER`.
- `models/agents.py`: `FlightResult`, `HotelResult`, `WeatherResult`, `BudgetResult`, `ItineraryResult`.
- `guardrails/input_guardrail.py`: Fail-closed domain validation node.
- `agents/supervisor.py`: Pydantic-validated routing and constraint extraction.
- `graph/state.py`: Reducer-safe `TravelState` (`operator.add` for `messages`, `errors`, `llm_calls`; `merge_dicts` for `agent_execution_status`, `agent_outputs`, `execution_metadata`).
- `graph/routing.py`: `Send` fan-out, aggregation routing, and HITL revision routing (`MAX_REVISIONS`).
- `graph/nodes.py`: `aggregate_results_node`.
- `database/checkpoint.py`: `psycopg_pool.ConnectionPool` and `PostgresSaver` lifecycle management.
- `services/observability.py`: Configurable LangSmith tracing setup.
