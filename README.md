# TripMate AI — Multi-Agent Travel Planner (LangGraph + MCP + Supervisor + Guardrails + HITL)

TripMate AI is a modular multi-agent travel-planning application built with **LangGraph**, **LangChain**, **Groq**, **Model Context Protocol (MCP)**, **FastAPI**, and **PostgreSQL**. It combines an input guardrail, a Pydantic-validated Supervisor router, parallel specialist execution, Human-in-the-Loop (HITL) draft review and revision loops, and optional LangSmith observability.

## Key Features
- **Input Guardrail (`guardrails/input_guardrail.py`)**: Dedicated LangGraph node that blocks unrelated or unsafe requests and fails closed on validation errors.
- **Supervisor Agent (`agents/supervisor.py`)**: Extracts structured `TripConstraints` and selects only needed specialist agents via `SupervisorDecision` Pydantic validation.
- **Parallel Specialist Execution (`graph/routing.py`, `graph/nodes.py`)**: Fans out `flight_agent`, `hotel_agent`, and `weather_agent` concurrently via LangGraph `Send` API, then aggregates results before `budget_agent` and `itinerary_agent`.
- **Human-in-the-Loop Revision Workflow (`backend.py`)**: Supports `interrupt()` / `Command(resume=...)` with PostgreSQL checkpointing, feedback-driven draft regeneration, revision history, and configurable `MAX_REVISIONS`.
- **MCP Integrations (`mcp_client.py`, `custom_weather_mcp_server.py`)**: Tavily Search (`streamable_http`), AviationStack (`stdio`), and a custom OpenWeather FastMCP server (`stdio`) with timeouts, retries, and TTL caching.
- **FastAPI + Web UI (`app.py`, `templates/index.html`, `static/`)**: Non-blocking endpoints, lifespan-managed PostgreSQL connection pool, sanitized Markdown rendering, per-agent status chips, revision counter, and session history.

## Quick Start (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Fill in GROQ_API_KEY, DATABASE_URL, TAVILY_API_KEY, AVIATION_STACK_API_KEY, OPENWEATHER_API_KEY
uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

Visit `http://127.0.0.1:8000`.

## Running Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```

## Documentation
- [SYSTEM_ARCHITECTURE.md](SYSTEM_ARCHITECTURE.md)
- [AGENT_WORKFLOW.md](AGENT_WORKFLOW.md)
- [MCP_INTEGRATION.md](MCP_INTEGRATION.md)
- [API_DOCUMENTATION.md](API_DOCUMENTATION.md)
- [LOCAL_SETUP.md](LOCAL_SETUP.md)
- [TESTING.md](TESTING.md)
- Audit & Roadmap: [docs/PROJECT_AUDIT.md](docs/PROJECT_AUDIT.md), [docs/CURRENT_ARCHITECTURE.md](docs/CURRENT_ARCHITECTURE.md), [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md)

## License
Preserved under the repository's original `LICENSE`.
