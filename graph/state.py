"""Reducer-safe LangGraph state definition for parallel execution."""

import operator
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage


def merge_dicts(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    """Merge two dictionaries without mutating either input (parallel-safe reducer)."""
    merged: dict[str, Any] = dict(left or {})
    if right:
        merged.update(right)
    return merged


class TravelState(TypedDict, total=False):
    """Shared state for the TripMate AI LangGraph workflow."""

    # Core conversation and query
    messages: Annotated[list[AnyMessage], operator.add]
    user_query: str

    # Guardrail + Supervisor
    guardrail_allowed: bool
    guardrail_reason: str
    guardrail_error: bool
    selected_agents: list[str]
    trip_constraints: dict[str, Any]
    supervisor_reasoning: str
    clarification_required: bool
    clarification_questions: list[dict[str, Any]]
    clarification_rounds: int
    clarification_answers: Annotated[list[dict[str, Any]], operator.add]

    # Parallel-safe specialist tracking & outputs
    agent_execution_status: Annotated[dict[str, str], merge_dicts]
    agent_outputs: Annotated[dict[str, Any], merge_dicts]
    errors: Annotated[list[dict[str, str]], operator.add]
    aggregated_results: dict[str, Any]

    # Backward-compatible specialist result fields
    flight_results: str
    hotel_results: str
    weather_results: str
    budget_results: str
    itinerary: str

    # HITL & revision tracking
    itinerary_drafts: list[dict[str, Any]]
    revision_count: int
    approval_request: str
    approved: bool
    human_feedback: str
    final_response: str

    # Observability & metrics
    execution_metadata: Annotated[dict[str, Any], merge_dicts]
    llm_calls: Annotated[int, operator.add]
