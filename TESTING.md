# Testing Guide

Automated tests use `pytest` and mock all external LLM, MCP, and PostgreSQL calls so the suite runs offline without paid API usage.

## Run All Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```

## Test Modules
- `tests/test_guardrails.py`: Valid/unrelated/empty requests and fail-closed error handling.
- `tests/test_supervisor.py`: Targeted vs. full-trip routing, constraint extraction, clarification flags, invalid agent rejection, fallback behavior.
- `tests/test_graph_and_hitl.py`: Parallel `Send` fan-out, `aggregate_results`, `llm_calls` reducer, HITL rejection -> draft regeneration -> approval, `MAX_REVISIONS`, completed-thread protection.
- `tests/test_mcp.py`: Weather server validation/caching/timestamps, Tavily URL sanitization, missing credentials, timeouts, and exponential-backoff retries.
- `tests/test_api.py`: `/health`, `/api/travel`, `/api/travel/approve`, `/api/travel/{thread_id}`, `/api/agents/status`, `/api/history`.
- `tests/test_regressions.py`: Real MCP payload shapes, API-key redaction, prompt token budget, retry after a failed step, rate-limit responses.
