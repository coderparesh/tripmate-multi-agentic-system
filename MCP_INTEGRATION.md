# MCP Integration Guide

TripMate AI preserves and hardens three MCP integrations in `mcp_client.py` and `custom_weather_mcp_server.py`:

| Server | Transport | Tools Used | Reliability Controls |
| :--- | :--- | :--- | :--- |
| `tavily` | `streamable_http` | `tavily_search` | `MCP_TIMEOUT_SECONDS` (default 25s), `MCP_MAX_RETRIES` (default 2) with exponential backoff, URL sanitization in `parse_tavily_results` |
| `aviationstack` | `stdio` (`uvx aviationstack-mcp`) | `list_airports`, `list_airlines` | Timeout + retry, `limit=20`, explicit directory-only limitation |
| `weather` | `stdio` (`custom_weather_mcp_server.py`) | `get_current_weather`, `get_forecast` | City validation, 300s TTL cache (`WEATHER_CACHE_TTL_SECONDS`), response schema validation, UTC `timestamp` & `units: "metric"` |

## Testing MCP Connectivity
```powershell
.venv\Scripts\python.exe -c "import asyncio, mcp_client; asyncio.run(mcp_client.get_all_tools())"
```
