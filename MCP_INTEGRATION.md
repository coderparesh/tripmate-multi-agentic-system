# MCP Integration Guide

TripMate AI preserves and hardens three MCP integrations in `mcp_client.py` and `custom_weather_mcp_server.py`:

| Server | Transport | Tools Used | Reliability Controls |
| :--- | :--- | :--- | :--- |
| `tavily` | `streamable_http` | `tavily_search` | `MCP_TIMEOUT_SECONDS` (default 25s), `MCP_MAX_RETRIES` (default 2) with exponential backoff, URL sanitization in `parse_tavily_results` |
| `aviationstack` | `stdio` (`uvx aviationstack-mcp`) | `list_airports`, `list_airlines` | Timeout + retry, `limit=20`, explicit directory-only limitation |
| `weather` | `stdio` (`custom_weather_mcp_server.py`) | OpenWeather: `get_current_weather`, `get_forecast`. Open-Meteo: `get_daily_forecast`, `get_climate_estimate`, `geocode_city` | City and coordinate validation, PostgreSQL cache, response schema validation, UTC `timestamp` & `units: "metric"` |

## Weather Providers and Cache
- **Current conditions:** OpenWeather, which also supplies the coordinates. Open-Meteo (geocoding and current) is the fallback.
- **Forecast:** Open-Meteo, 16 days including today. OpenWeather's 5-day forecast is the fallback.
- **Beyond 16 days:** an average of the same calendar dates over the last five years from Open-Meteo's archive (at least three are required). It is labelled a historical average, never a forecast. Otherwise the dates are reported as unavailable.
- **Cache:** table `weather_cache`, created at startup, in the existing PostgreSQL database. Keys hold coordinates and query parameters. Current conditions last `WEATHER_CACHE_TTL_SECONDS` (300), forecasts `WEATHER_FORECAST_CACHE_TTL_SECONDS` (3600), coordinates and climate averages 30 days. Failures are not cached; a database error only disables caching. The cache lives in the main app, so the weather subprocess never receives the database URL.
- **Terms:** Open-Meteo's free API is for non-commercial use (under 10,000 calls a day) and requires CC BY 4.0 attribution, which the web page shows with the results.

## Weather Server Lifetime
- The weather server process is started on the first lookup and reused until the app shuts down; a failed session is replaced on the next attempt. Tools run in worker threads, so requests do not wait for each other, and HTTPS connections are reused.
- The server's in-memory cache is switched off in this setup; PostgreSQL is the only weather cache.
- The process is started in the background when the app starts, so startup is not delayed.
- `tavily` and `aviationstack` still open a new session per call.

## Known Issues for Phase 3
- **Aviationstack starts a new process per call, twice.** `_get_server_tool` lists the tools in one `uvx aviationstack-mcp` process and the call runs in another, at about 3.5s each to start (6s for the first; measured without an API call). Phase 3A removed the flight agent's two directory calls, which the current plan refused (`function_access_restricted`), so no request starts Aviationstack now. If flight status lookups (Phase 3B) use it, consider a persistent session (`_PERSISTENT_SERVERS`), keep its readiness checks (API key, `uvx`), and check that the server can run calls concurrently.
- **Flight status does not use MCP.** `services/flight_status.py` calls `https://api.aviationstack.com/v1/flights` with `requests`, using the same configured key: one request per lookup, no retries, real HTTP and error codes. The MCP server configuration is unchanged and no request currently uses it. Verified on the free plan on 2026-12-31: lookup by `flight_iata` works; `flight_date` returns `function_access_restricted`.

## Secret Isolation
- Each `stdio` server receives only its own API key plus certificate paths; the MCP library adds basic system variables. `os.environ` is never copied, so `DATABASE_URL` and other keys do not reach the third-party `aviationstack-mcp` package.
- The Tavily key is sent in the `Authorization` header, not in the URL.
- Error text is passed through `redact_secrets` before it is logged, stored, or printed.

## Testing MCP Connectivity
```powershell
.venv\Scripts\python.exe -c "import asyncio, mcp_client; asyncio.run(mcp_client.get_all_tools())"
```
