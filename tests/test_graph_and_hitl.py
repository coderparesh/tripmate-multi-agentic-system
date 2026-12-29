"""Tests for LangGraph parallel execution, aggregation, and HITL revision loop."""

from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

import backend


def _build_mock_graph():
    return backend.graph.compile(checkpointer=MemorySaver())


def test_parallel_execution_aggregation_and_hitl_revision_loop():
    mock_graph = _build_mock_graph()
    backend.set_travel_graph(mock_graph)

    try:
        with (
            patch("backend.input_guardrail_node", return_value={
                "guardrail_allowed": True,
                "guardrail_reason": "ok",
                "guardrail_error": False,
                "agent_execution_status": {"input_guardrail": "completed"},
                "llm_calls": 1,
            }),
            patch("backend.supervisor_node", return_value={
                "selected_agents": ["flight_agent", "weather_agent", "budget_agent", "itinerary_agent"],
                "trip_constraints": {"destination": "Tokyo", "origin": "Dhaka", "currency": "USD"},
                "supervisor_reasoning": "Selected flight, weather, budget, itinerary.",
                "clarification_required": False,
                "clarification_questions": [],
                "agent_execution_status": {"supervisor": "completed"},
                "llm_calls": 1,
            }),
            patch("backend.aviation_mcp_call", side_effect=[{"airports": []}, {"airlines": []}]),
            patch("backend.weather_mcp_search", return_value={"temperature_c": 20, "timestamp": "2026-12-29T00:00:00Z"}),
            patch("backend.forecast_mcp_search", return_value={"forecast": []}),
            patch("backend.llm") as mock_llm,
        ):
            mock_llm.invoke.side_effect = [
                # Parallel flight_agent + budget_agent + itinerary_agent (initial)
                AIMessage(content="Flight guidance"),
                AIMessage(content="Budget feasibility"),
                AIMessage(content="Draft itinerary v0"),
                # Revision 1 itinerary_agent
                AIMessage(content="Draft itinerary v1 (cheaper hotel)"),
                # Final agent
                AIMessage(content="Final polished plan"),
            ]

            res1 = backend.run_travel_agent("Plan a trip to Tokyo from Dhaka")
            assert res1["requires_approval"] is True
            assert res1["agent_execution_status"]["flight_agent"] == "completed"
            assert res1["agent_execution_status"]["weather_agent"] == "completed"
            assert res1["agent_execution_status"]["hotel_agent"] == "skipped"
            assert res1["agent_execution_status"]["budget_agent"] == "completed"
            assert res1["revision_count"] == 0

            # Reject -> regenerates draft and interrupts again
            res2 = backend.resume_travel_agent(
                res1["thread_id"], approved=False, feedback="Use a cheaper hotel"
            )
            assert res2["requires_approval"] is True
            assert res2["revision_count"] == 1
            assert "cheaper hotel" in res2["itinerary"]
            assert len(res2["itinerary_drafts"]) == 2

            # Approve -> finalizes
            res3 = backend.resume_travel_agent(res1["thread_id"], approved=True, feedback="")
            assert res3["requires_approval"] is False
            assert res3["approved"] is True
            assert res3["answer"] == "Final polished plan"

            # Repeated approval on completed thread must fail
            with pytest.raises(ValueError, match="already completed"):
                backend.resume_travel_agent(res1["thread_id"], approved=True, feedback="")
    finally:
        backend.set_travel_graph(None)


def test_max_revision_limit_routes_to_final_agent():
    mock_graph = _build_mock_graph()
    backend.set_travel_graph(mock_graph)

    try:
        with (
            patch("backend.MAX_REVISIONS", 1),
            patch("graph.routing.MAX_REVISIONS", 1),
            patch("backend.input_guardrail_node", return_value={
                "guardrail_allowed": True,
                "guardrail_reason": "ok",
                "guardrail_error": False,
                "agent_execution_status": {"input_guardrail": "completed"},
                "llm_calls": 1,
            }),
            patch("backend.supervisor_node", return_value={
                "selected_agents": ["itinerary_agent"],
                "trip_constraints": {"destination": "Paris"},
                "supervisor_reasoning": "Itinerary only.",
                "clarification_required": False,
                "clarification_questions": [],
                "agent_execution_status": {"supervisor": "completed"},
                "llm_calls": 1,
            }),
            patch("backend.llm") as mock_llm,
        ):
            mock_llm.invoke.side_effect = [
                AIMessage(content="Draft v0"),
                AIMessage(content="Final after max revisions"),
            ]
            r1 = backend.run_travel_agent("Plan Paris")
            assert r1["requires_approval"] is True

            r2 = backend.resume_travel_agent(r1["thread_id"], approved=False, feedback="Change day 1")
            assert r2["requires_approval"] is False
            assert r2["revision_count"] == 1
            assert r2["answer"] == "Final after max revisions"
    finally:
        backend.set_travel_graph(None)
