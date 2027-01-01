"""Tests for MCP client reliability, retries, timeouts, and custom weather server."""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

from mcp.client.stdio import get_default_environment
import pytest

import custom_weather_mcp_server as ws
import mcp_client


def test_weather_server_validation_and_caching():
    ws._WEATHER_CACHE.clear()
    with pytest.raises(ValueError, match="empty"):
        ws.get_current_weather("   ")

    with (
        patch.object(ws, "_get_api_key", return_value="test-key"),
        patch.object(
            ws,
            "_request_json",
            return_value={
                "name": "Tokyo",
                "main": {"temp": 21.0, "feels_like": 20.5, "humidity": 55},
                "weather": [{"description": "clear sky"}],
                "wind": {"speed": 4.0},
            },
        ) as mock_req,
    ):
        first = ws.get_current_weather("Tokyo")
        second = ws.get_current_weather("Tokyo")
        assert mock_req.call_count == 1
        assert first["units"] == "metric"
        assert first["timestamp"]
        assert first == second


def test_weather_server_invalid_response_raises():
    ws._WEATHER_CACHE.clear()
    with (
        patch.object(ws, "_get_api_key", return_value="test-key"),
        patch.object(ws, "_request_json", return_value={"unexpected": "payload"}),
    ):
        with pytest.raises(RuntimeError, match="incomplete"):
            ws.get_current_weather("London")


def test_tavily_result_parsing_sanitizes_urls():
    parsed = mcp_client.parse_tavily_results(
        [
            {"title": "Hotel A", "url": "https://hotels.example.com/a", "content": "Great stay"},
            {"title": "Bad", "url": "javascript:alert(1)", "content": "Unsafe URL"},
        ]
    )
    assert len(parsed) == 2
    assert parsed[0]["url"] == "https://hotels.example.com/a"
    assert parsed[1]["url"] == ""


SECRET_NAMES = (
    "DATABASE_URL",
    "GROQ_API_KEY",
    "TAVILY_API_KEY",
    "OPENWEATHER_API_KEY",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
    "STAY_API_KEY",
)


def test_subprocess_env_never_copies_application_secrets(monkeypatch):
    for name in (*SECRET_NAMES, "SOME_FUTURE_SECRET"):
        monkeypatch.setenv(name, f"value-of-{name}")

    env = mcp_client._subprocess_env(AVIATION_STACK_API_KEY="aviation-key")

    assert set(env) <= {"AVIATION_STACK_API_KEY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"}
    assert env["AVIATION_STACK_API_KEY"] == "aviation-key"
    # The MCP library starts the process with these system variables plus ours.
    launched = {**get_default_environment(), **env}
    assert not any("value-of-" in value for value in launched.values())


def test_configured_mcp_servers_hold_only_their_own_key():
    connections = mcp_client.client.connections
    assert not set(SECRET_NAMES) & set(connections["aviationstack"]["env"])
    assert set(SECRET_NAMES) & set(connections["weather"]["env"]) <= {"OPENWEATHER_API_KEY"}
    assert "AVIATION_STACK_API_KEY" not in connections["weather"]["env"]

    # Values are checked too, so a secret cannot hide under another name.
    config = repr(connections["aviationstack"])
    for name in SECRET_NAMES:
        if os.getenv(name):
            assert os.environ[name] not in config, f"{name} is exposed to aviationstack"


def test_tavily_key_is_not_part_of_the_logged_url():
    assert mcp_client.client.connections["tavily"]["url"] == "https://mcp.tavily.com/mcp/"


@pytest.mark.asyncio
async def test_connection_check_output_is_redacted(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:sekret@db.example.com/app")
    error = RuntimeError("failed: postgresql://user:sekret@db.example.com/app")
    with patch.object(mcp_client, "client", MagicMock(get_tools=AsyncMock(side_effect=error))):
        await mcp_client.get_all_tools()
    output = capsys.readouterr().out
    assert "aviationstack: FAILED" in output
    assert "sekret" not in output


@pytest.mark.asyncio
async def test_mcp_missing_credentials_raises():
    with patch.object(mcp_client, "TAVILY_API_KEY", None):
        with pytest.raises(RuntimeError, match="TAVILY_API_KEY is missing"):
            await mcp_client._get_server_tool("tavily", "tavily_search")


@pytest.mark.asyncio
async def test_mcp_retry_succeeds_after_transient_error():
    mock_tool = MagicMock()
    mock_tool.ainvoke = AsyncMock(side_effect=[RuntimeError("temporary"), {"ok": True}])

    with (
        patch.object(mcp_client, "_get_server_tool", AsyncMock(return_value=mock_tool)),
        patch("asyncio.sleep", AsyncMock()),
    ):
        result = await mcp_client._call_with_retry("tavily", "tavily_search", {"query": "tokyo"})
        assert result == {"ok": True}
        assert mock_tool.ainvoke.call_count == 2


@pytest.mark.asyncio
async def test_mcp_timeout_exhausts_retries():
    mock_tool = MagicMock()
    mock_tool.ainvoke = AsyncMock(side_effect=asyncio.TimeoutError())

    with (
        patch.object(mcp_client, "MCP_MAX_RETRIES", 1),
        patch.object(mcp_client, "_get_server_tool", AsyncMock(return_value=mock_tool)),
        patch("asyncio.sleep", AsyncMock()),
    ):
        with pytest.raises(RuntimeError, match="failed after 2 attempts"):
            await mcp_client._call_with_retry("tavily", "tavily_search", {"query": "tokyo"})
