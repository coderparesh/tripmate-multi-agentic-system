"""Unit tests for Supervisor routing, constraint extraction, and validation."""

from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from agents.supervisor import plan_supervisor_routing, supervisor_node
from models.travel import AGENT_ORDER, SupervisorDecision, TripConstraints


def test_supervisor_rejects_invalid_agent_names():
    with pytest.raises(ValidationError):
        SupervisorDecision(
            selected_agents=["flight_agent", "malicious_agent"],
            reasoning="Invalid",
        )


def test_supervisor_flight_only_request():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.return_value = SupervisorDecision(
        selected_agents=["flight_agent"],
        trip_constraints=TripConstraints(origin="Dhaka", destination="Dubai"),
        reasoning="Flight-only query.",
    )

    decision, calls = plan_supervisor_routing("Flights from Dhaka to Dubai", mock_llm)
    assert decision.selected_agents == ["flight_agent"]
    assert decision.trip_constraints.origin == "Dhaka"
    assert decision.trip_constraints.destination == "Dubai"
    assert calls == 1


def test_supervisor_hotel_only_request():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.return_value = SupervisorDecision(
        selected_agents=["hotel_agent"],
        trip_constraints=TripConstraints(destination="Bangkok"),
        reasoning="Hotel-only query.",
    )

    decision, _ = plan_supervisor_routing("Best hotels in Bangkok", mock_llm)
    assert decision.selected_agents == ["hotel_agent"]


def test_supervisor_weather_only_request():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.return_value = SupervisorDecision(
        selected_agents=["weather_agent"],
        trip_constraints=TripConstraints(destination="Tokyo"),
        reasoning="Weather-only query.",
    )

    decision, _ = plan_supervisor_routing("What is the weather in Tokyo?", mock_llm)
    assert decision.selected_agents == ["weather_agent"]


def test_supervisor_complete_trip_includes_itinerary_agent():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.return_value = SupervisorDecision(
        selected_agents=["flight_agent", "hotel_agent"],
        trip_constraints=TripConstraints(destination="Japan", duration="7 days"),
        reasoning="Complete trip plan.",
    )

    decision, _ = plan_supervisor_routing("Plan a 7 day trip to Japan", mock_llm)
    assert "itinerary_agent" in decision.selected_agents


def test_supervisor_incomplete_request_flags_clarification():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.return_value = SupervisorDecision(
        selected_agents=["hotel_agent", "itinerary_agent"],
        trip_constraints=TripConstraints(destination="Paris"),
        reasoning="Missing origin and dates.",
        clarification_required=True,
        clarification_questions=["What is your departure city?", "What are your travel dates?"],
    )

    result = supervisor_node({"user_query": "Plan a trip to Paris"}, mock_llm)
    assert result["clarification_required"] is True
    assert len(result["clarification_questions"]) == 2


def test_supervisor_invalid_response_uses_controlled_fallback():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.side_effect = ValueError("Bad schema")
    mock_llm.invoke.return_value = MagicMock(content="not json")

    result = supervisor_node({"user_query": "Plan a trip to Rome"}, mock_llm)
    assert result["selected_agents"] == AGENT_ORDER
    assert len(result["errors"]) == 1
