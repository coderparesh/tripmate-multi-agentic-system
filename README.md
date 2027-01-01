# TripMate AI — Multi-Agent Travel Planner (LangGraph + MCP + Supervisor + Guardrails + HITL)

TripMate AI is a modular multi-agent travel-planning application built with **LangGraph**, **LangChain**, **Groq**, **Model Context Protocol (MCP)**, **FastAPI**, and **PostgreSQL**. It combines an input guardrail, a Pydantic-validated Supervisor router, parallel specialist execution, Human-in-the-Loop (HITL) draft review and revision loops, and optional LangSmith observability.

## Key Features
- **Input Guardrail (`guardrails/input_guardrail.py`)**: Dedicated LangGraph node that blocks unrelated or unsafe requests and fails closed on validation errors.
- **Supervisor Agent (`agents/supervisor.py`)**: Extracts structured `TripConstraints` and selects only needed specialist agents via `SupervisorDecision` Pydantic validation.
- **Parallel Specialist Execution (`graph/routing.py`, `graph/nodes.py`)**: Fans out `flight_agent`, `hotel_agent`, and `weather_agent` concurrently via LangGraph `Send` API, then aggregates results before `budget_agent` and `itinerary_agent`.
- **Human-in-the-Loop Revision Workflow (`backend.py`)**: Supports `interrupt()` / `Command(resume=...)` with PostgreSQL checkpointing, feedback-driven draft regeneration, revision history, and configurable `MAX_REVISIONS`.
- **MCP Integrations (`mcp_client.py`, `custom_weather_mcp_server.py`)**: Tavily Search (`streamable_http`) and a custom weather FastMCP server (`stdio`, OpenWeather and Open-Meteo) with timeouts, retries and a PostgreSQL weather cache.
- **FastAPI + Web UI (`app.py`, `templates/index.html`, `static/`)**: Accounts with private history, result cards with source labels, flight, flight-status and hotel search forms, clarification and approval steps, and PDF export.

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

## Providers, limits and fallbacks
The app shows where data came from. It does not sell, reserve or take payment for anything.

| Data | Provider | Free limit | When unavailable |
|---|---|---|---|
| Flight fares and schedules | None connected | - | `UNAVAILABLE` and a Google Flights link |
| Flight status | Aviationstack | 100 requests a month, personal use. No date filter | `UNAVAILABLE` or `ERROR` with the reason |
| Hotels | StayingAPI with a live key (not tested) | 300 signup credits, valid 90 days; 5 or more per search | Tavily web search, then a Google Hotels link |
| Hotel web search | Tavily | Monthly credits; see your dashboard | Google Hotels link |
| Weather | OpenWeather, Open-Meteo | Open-Meteo: non-commercial, under 10,000 calls a day; OpenWeather: see your dashboard | The other provider, then a plain "unavailable" |
| Language model | Groq | Free tier has per-minute token limits | The request fails with a retry message |

Limits were noted on 2026-12-31 and can change. A Render free PostgreSQL database also expires; check its date.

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
