"""Performance and lifecycle tests for the persistent weather server.

A real server process is started. Calls use coordinates the server rejects
before any request, so the tests need no network or API key.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import time
from unittest.mock import patch

import mcp.client.stdio as stdio
import pytest

import backend
import custom_weather_mcp_server as ws
import mcp_client


@pytest.fixture
def processes():
    """Record every server process started, and stop them afterwards."""
    started = []
    create = stdio._create_platform_compatible_process

    async def recording(*args, **kwargs):
        process = await create(*args, **kwargs)
        started.append(process)
        return process

    mcp_client.close_mcp_sessions()
    with patch.object(stdio, "_create_platform_compatible_process", recording):
        yield started
        mcp_client.close_mcp_sessions()


def _lookup():
    """One lookup on its own event loop, as the weather agent does it."""
    started = time.perf_counter()
    with pytest.raises(mcp_client.MCPPermanentError, match="latitude|failed after"):
        with patch.object(mcp_client, "MCP_MAX_RETRIES", 0):
            asyncio.run(_call())
    return time.perf_counter() - started


async def _call():
    try:
        return await mcp_client.daily_forecast_mcp_search(999.0, 0.0)
    except RuntimeError as exc:
        raise mcp_client.MCPPermanentError(str(exc)) from None


def test_subsequent_lookups_reuse_one_process_and_are_much_faster(processes, capsys):
    cold = _lookup()
    warm = [_lookup() for _ in range(5)]
    with capsys.disabled():
        print(f"\n  cold start {cold * 1000:.0f} ms, subsequent {max(warm) * 1000:.0f} ms (slowest of 5)")
    assert len(processes) == 1
    assert max(warm) < cold / 5


def test_concurrent_cold_requests_share_one_process(processes):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: _lookup(), range(8)))
    assert len(processes) == 1


def test_close_stops_the_process_and_the_next_call_starts_a_new_one(processes):
    _lookup()
    mcp_client.close_mcp_sessions()
    mcp_client.close_mcp_sessions()
    assert processes[0].returncode is not None
    _lookup()
    assert len(processes) == 2


def test_a_dead_server_is_replaced(processes):
    _lookup()
    pid = processes[0].pid
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], check=True, capture_output=True)
    else:
        processes[0].kill()
    with patch.object(mcp_client, "MCP_TIMEOUT_SECONDS", 10), patch.object(mcp_client, "MCP_MAX_RETRIES", 2):
        with pytest.raises(RuntimeError, match="latitude"):
            asyncio.run(mcp_client.daily_forecast_mcp_search(999.0, 0.0))
    assert len(processes) == 2


def test_server_runs_tools_concurrently():
    """A slow request must not hold up other requests to the shared server."""

    def slow(url, **kwargs):
        time.sleep(0.5)
        raise ws.requests.ConnectionError("offline")

    async def both():
        calls = [ws.mcp.call_tool("get_daily_forecast", {"latitude": 1, "longitude": 1}) for _ in range(2)]
        return await asyncio.gather(*calls, return_exceptions=True)

    with patch.object(ws.requests.Session, "get", side_effect=slow):
        started = time.perf_counter()
        results = asyncio.run(both())
    assert all(isinstance(result, Exception) for result in results)
    assert time.perf_counter() - started < 0.9


def test_http_sessions_are_reused():
    used = []
    with patch.object(ws.requests.Session, "get", lambda self, url, **kwargs: used.append(self)):
        ws._http_get("https://example.com")
        ws._http_get("https://example.com")
    assert used[0] is used[1]


def test_warm_up_does_not_block_and_the_first_lookup_reuses_it(processes, capsys):
    started = time.perf_counter()
    mcp_client.warm_up_mcp_sessions()
    blocked = time.perf_counter() - started
    time.sleep(8)  # Startup work and the user's first request.
    first = _lookup()
    with capsys.disabled():
        print(f"\n  warm-up blocked startup {blocked * 1000:.0f} ms, first lookup after it {first * 1000:.0f} ms")
    assert blocked < 0.5
    assert first < 0.5
    assert len(processes) == 1


def test_a_lookup_during_warm_up_shares_the_same_process(processes):
    mcp_client.warm_up_mcp_sessions()
    _lookup()
    assert len(processes) == 1


def test_failed_warm_up_is_harmless_and_the_next_lookup_recovers(processes):
    session = mcp_client._sessions["weather"]
    with patch.object(mcp_client, "load_mcp_tools", side_effect=RuntimeError("cannot start")):
        mcp_client.warm_up_mcp_sessions()
        deadline = time.monotonic() + 20
        while not (session._connection and session._connection.retired) and time.monotonic() < deadline:
            time.sleep(0.1)
    _lookup()
    assert len(processes) == 2


def test_backend_startup_warms_the_weather_server():
    with (
        patch.object(backend, "init_checkpointer"),
        patch.object(backend.graph, "compile"),
        patch.object(backend, "warm_up_mcp_sessions") as warm_up,
    ):
        backend.init_backend()
    backend.set_travel_graph(None)
    warm_up.assert_called_once_with()
