"""Regression tests using the payload shapes that real MCP servers return."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import requests
from fastapi.testclient import TestClient
from groq import RateLimitError
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

import app
import backend
import custom_weather_mcp_server as ws
import mcp_client
from agents.supervisor import _is_complete_trip_request
from database.checkpoint import get_database_url
from services.prompt_budget import estimate_tokens, fit_sections


def _blocks(payload):
    return [{"type": "text", "text": json.dumps(payload), "id": "lc_1"}]


def _tool(**kwargs):
    tool = MagicMock()
    tool.ainvoke = AsyncMock(**kwargs)
    return patch.object(mcp_client, "_get_server_tool", AsyncMock(return_value=tool)), tool


def _rate_limit_error():
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.groq.com"))
    return RateLimitError("rate limited", response=response, body=None)


def test_tavily_content_blocks_are_parsed_into_hotels():
    raw = _blocks({"results": [{"title": "Hotel A", "url": "https://a.example", "content": "Nice"}]})
    assert mcp_client.parse_tavily_results(raw) == [
        {"title": "Hotel A", "url": "https://a.example", "content": "Nice"}
    ]


@pytest.mark.asyncio
async def test_content_blocks_are_decoded():
    ctx, _ = _tool(return_value=_blocks({"temperature_c": 20}))
    with ctx:
        assert await mcp_client.weather_mcp_search("Tokyo") == {"temperature_c": 20}


@pytest.mark.asyncio
async def test_ok_false_payload_is_a_failure_and_plan_limits_are_not_retried():
    ctx, tool = _tool(return_value=_blocks({"ok": False, "error": "function_access_restricted"}))
    with ctx, pytest.raises(mcp_client.MCPPermanentError, match="restricted"):
        await mcp_client.aviation_mcp_call("list_airports")
    assert tool.ainvoke.call_count == 1


@pytest.mark.asyncio
async def test_api_keys_are_redacted_from_mcp_errors():
    ctx, _ = _tool(side_effect=RuntimeError("failed for url ?tavilyApiKey=sekret"))
    with ctx, patch.object(mcp_client, "TAVILY_API_KEY", "sekret"), patch("asyncio.sleep", AsyncMock()):
        with pytest.raises(RuntimeError) as err:
            await mcp_client.tavily_mcp_search("hotels")
    assert "sekret" not in str(err.value)


def test_weather_server_errors_do_not_contain_the_api_key():
    ws._WEATHER_CACHE.clear()
    error = requests.HTTPError("404 for url: https://x/?q=Nowhere&appid=sekret")
    with patch.object(ws, "OPENWEATHER_API_KEY", "sekret"), patch.object(ws.requests.Session, "get", side_effect=error):
        with pytest.raises(RuntimeError) as err:
            ws.get_current_weather("Nowhere")
    assert "sekret" not in str(err.value)


def test_flight_agent_labels_guidance_as_non_live_and_drops_invented_fares():
    with patch("backend.llm") as llm:
        llm.invoke.return_value = AIMessage(content="General guidance\nFare: about USD 420")
        out = backend.flight_agent({"user_query": "Fly Dhaka to Dubai"})
    result = out["agent_outputs"]["flight_agent"]
    assert out["agent_execution_status"]["flight_agent"] == "completed"
    assert result["search_status"] == "general_guidance"
    assert result["data_label"] == "UNAVAILABLE"
    assert result["sources"] == []
    assert "420" not in out["flight_results"]
    assert out["errors"] == []


def test_weather_agent_survives_destination_extraction_failure():
    with patch("backend.extract_destination", side_effect=RuntimeError("LLM down")):
        out = backend.weather_agent({"user_query": "Weather?", "trip_constraints": {}})
    assert out["agent_execution_status"]["weather_agent"] == "failed"


def test_budget_agent_failure_does_not_stop_the_workflow():
    with patch("backend.llm") as llm:
        llm.invoke.side_effect = RuntimeError("LLM down")
        out = backend.budget_agent({"user_query": "Plan Rome"})
    assert out["agent_execution_status"]["budget_agent"] == "failed"
    assert out["budget_results"]


def test_prompts_stay_bounded_for_large_specialist_results():
    big = "| **Day 1** | 09:00 – 11:00 | Sensō-ji 🏯 (¥1 200) https://ex.com/a?b=12 |\n" * 700
    state = {
        "user_query": "Plan Rome",
        "flight_results": big,
        "hotel_results": big,
        "weather_results": big,
        "budget_results": big,
        "itinerary": big,
        "human_feedback": "Cheaper hotel",
        "approved": True,
    }
    with patch("backend.llm") as llm:
        llm.invoke.return_value = AIMessage(content="ok")
        for node in (backend.budget_agent, backend.itinerary_agent, backend.final_agent):
            node(state)
            prompt = llm.invoke.call_args.args[0][1].content
            assert estimate_tokens(prompt) < 4_800


@pytest.mark.parametrize("approved,feedback", [(True, ""), (False, "Cheaper hotel")])
def test_review_can_be_retried_when_the_following_step_fails(approved, feedback):
    backend.set_travel_graph(backend.graph.compile(checkpointer=MemorySaver()))
    guardrail = {"guardrail_allowed": True, "llm_calls": 1}
    supervisor = {"selected_agents": ["itinerary_agent"], "trip_constraints": {}, "llm_calls": 1}
    try:
        with (
            patch("backend.input_guardrail_node", return_value=guardrail),
            patch("backend.supervisor_node", return_value=supervisor),
            patch("backend.llm") as llm,
        ):
            llm.invoke.side_effect = [AIMessage(content="Draft"), _rate_limit_error(), AIMessage(content="Next")]
            thread_id = backend.run_travel_agent("Plan Paris")["thread_id"]
            with pytest.raises(RateLimitError):
                backend.resume_travel_agent(thread_id, approved=approved, feedback=feedback)

            state = backend.get_thread_state(thread_id)
            assert state["requires_approval"] is True
            assert state["answer"] == "Draft"

            result = backend.resume_travel_agent(thread_id, approved=approved, feedback=feedback)
            assert result["answer"] == "Next"
            assert result["requires_approval"] is (not approved)
            assert result["revision_count"] == (0 if approved else 1)
    finally:
        backend.set_travel_graph(None)


def test_rate_limit_returns_a_clear_503():
    with (
        patch("app.init_backend"),
        patch("app.shutdown_backend"),
        patch("app.run_travel_agent", side_effect=_rate_limit_error()),
        TestClient(app.app) as client,
    ):
        res = client.post("/api/travel", json={"message": "Plan Rome"})
    assert res.status_code == 503
    assert "try again" in res.json()["error"]


@pytest.mark.parametrize(
    "query,expected",
    [("Plan a week in Rome", True), ("Which planes fly to Rome?", False), ("Is a tourist visa needed?", False)],
)
def test_planning_keywords_match_whole_words(query, expected):
    assert _is_complete_trip_request(query, ["flight_agent"]) is expected


@pytest.mark.parametrize(
    "url,ssl", [("postgresql://u:p@localhost/db", False), ("postgresql://u:p@db.example.com/db", True)]
)
def test_ssl_is_required_only_for_remote_databases(monkeypatch, url, ssl):
    monkeypatch.setenv("DATABASE_URL", url)
    assert ("sslmode=require" in get_database_url()) is ssl


def test_short_sections_are_kept_whole_and_release_unused_budget():
    fitted = fit_sections({"draft": "a b c", "short": "one two", "long": "word " * 500}, "draft", budget=100)
    assert fitted["draft"] == "a b c"
    assert fitted["short"] == "one two"
    assert 90 <= sum(estimate_tokens(text) for text in fitted.values()) <= 105
