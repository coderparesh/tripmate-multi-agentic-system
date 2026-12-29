"""Dynamic routing functions for TripMate AI LangGraph workflow."""

import os

from langgraph.types import Send

from graph.state import TravelState

MAX_REVISIONS: int = int(os.getenv("MAX_REVISIONS", "3"))

PARALLEL_SPECIALISTS: tuple[str, ...] = (
    "flight_agent",
    "hotel_agent",
    "weather_agent",
)


def route_from_guardrail(state: TravelState) -> str:
    """Route to supervisor if allowed, otherwise to guardrail_blocked."""
    if not state.get("guardrail_allowed", False):
        return "guardrail_blocked"
    return "supervisor"


def route_from_supervisor(state: TravelState) -> list[Send] | str:
    """Fan out in parallel to selected independent specialists via Send API."""
    if not state.get("guardrail_allowed", True):
        return "guardrail_blocked"

    selected = state.get("selected_agents", [])
    parallel_targets = [
        Send(agent_name, state)
        for agent_name in PARALLEL_SPECIALISTS
        if agent_name in selected
    ]
    if parallel_targets:
        return parallel_targets

    return "aggregate_results"


def route_after_aggregation(state: TravelState) -> str:
    """Route to budget_agent if selected, otherwise directly to itinerary_agent."""
    selected = state.get("selected_agents", [])
    if "budget_agent" in selected:
        return "budget_agent"
    return "itinerary_agent"


def route_after_human_approval(state: TravelState) -> str:
    """Route to final_agent when approved or max revisions reached; otherwise revise."""
    if state.get("approved", False):
        return "final_agent"

    revision_count = state.get("revision_count", 0)
    if revision_count >= MAX_REVISIONS:
        return "final_agent"

    return "itinerary_agent"
