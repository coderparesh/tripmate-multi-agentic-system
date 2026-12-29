"""Tests for MCP client reliability, retries, timeouts, and custom weather server."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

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
