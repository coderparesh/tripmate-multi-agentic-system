"""Supervisor Agent with Pydantic-validated routing and constraint extraction."""

import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from models.travel import (
    AGENT_ORDER,
    KNOWN_AGENTS,
    SupervisorDecision,
    TripConstraints,
    extract_json_object,
)

SUPERVISOR_SYSTEM_PROMPT = (
    "You are the Supervisor Agent of TripMate AI, a multi-agent travel-planning system. "
    "Analyze the user's travel intent, extract only explicitly stated constraints "
    "(use null or empty list for missing details — never invent values), and select "
    "only the specialist agents needed."
)

SUPERVISOR_USER_TEMPLATE = """Select the minimal set of specialist agents required for this request and extract travel constraints.

Available agents:
- flight_agent: flights, airports, airlines, routes, airfare, or booking advice
- hotel_agent: hotels, accommodation, neighborhoods, or places to stay
- weather_agent: weather, climate, season, forecast, or packing advice
- budget_agent: cost analysis, affordability, price limits, or budget feasibility
- itinerary_agent: creates the integrated travel plan; ALWAYS include for complete trip-planning requests

Routing rules:
1. Avoid invoking unnecessary agents for targeted single-topic questions (e.g., weather-only -> ["weather_agent"], flight-only -> ["flight_agent"]).
2. For complete trip-planning requests (e.g., "plan a trip", multi-day itinerary, or multi-aspect travel), ALWAYS include "itinerary_agent" along with the relevant specialists.
3. Never invent missing constraint values; use null (or [] for special_requirements) when not stated.
4. If critical details are missing for a complete plan, set clarification_required=true and list concise clarification_questions, while still selecting agents so a helpful draft can proceed.

User request:
{query}"""


# Whole words only, so "plane" or "tourist visa" do not count as "plan" / "tour".
_PLANNING_PATTERN = re.compile(
    r"\b(?:plan(?:s|ning)?|trips?|itinerar(?:y|ies)|vacations?|holidays?|tours?|visit(?:ing)?)\b",
    re.IGNORECASE,
)


def _is_complete_trip_request(query: str, selected: list[str]) -> bool:
    """Detect whether the user is asking for a full trip plan rather than a single lookup."""
    if _PLANNING_PATTERN.search(query):
        return True
    return len(selected) > 1


def plan_supervisor_routing(query: str, llm: Any) -> tuple[SupervisorDecision, int]:
    """Run the Supervisor LLM and return a validated SupervisorDecision."""
    user_prompt = SUPERVISOR_USER_TEMPLATE.format(query=query.strip())

    try:
        structured_llm = llm.with_structured_output(SupervisorDecision)
        decision = structured_llm.invoke(
            [
                SystemMessage(content=SUPERVISOR_SYSTEM_PROMPT),
                HumanMessage(content=user_prompt),
            ]
        )
        if not isinstance(decision, SupervisorDecision):
            decision = SupervisorDecision.model_validate(decision)
    except Exception:
        # Fallback: request strict JSON and validate via Pydantic
        raw_msg = llm.invoke(
            [
                SystemMessage(
                    content=SUPERVISOR_SYSTEM_PROMPT + " Return strict JSON only."
                ),
                HumanMessage(
                    content=user_prompt
                    + """

Return strict JSON matching:
{
  "selected_agents": ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"],
  "trip_constraints": {
    "origin": null,
    "destination": null,
    "departure_date": null,
    "return_date": null,
    "duration": null,
    "number_of_travelers": null,
    "budget": null,
    "currency": null,
    "travel_style": null,
    "accommodation_preferences": null,
    "special_requirements": []
  },
  "reasoning": "",
  "clarification_required": false,
  "clarification_questions": []
}"""
                ),
            ]
        )
        parsed = extract_json_object(str(raw_msg.content))
        decision = SupervisorDecision.model_validate(parsed)

    # Enforce itinerary_agent for complete travel-planning requests
    selected = list(decision.selected_agents)
    if _is_complete_trip_request(query, selected) and "itinerary_agent" not in selected:
        selected.append("itinerary_agent")
        selected = [name for name in AGENT_ORDER if name in selected and name in KNOWN_AGENTS]
        decision = decision.model_copy(update={"selected_agents": selected})

    return decision, 1


def supervisor_node(state: dict[str, Any], llm: Any) -> dict[str, Any]:
    """LangGraph node for Supervisor routing and constraint extraction."""
    query = state.get("user_query", "")

    try:
        decision, calls_made = plan_supervisor_routing(query, llm)
        return {
            "selected_agents": decision.selected_agents,
            "trip_constraints": decision.trip_constraints.model_dump(),
            "supervisor_reasoning": decision.reasoning.strip(),
            "clarification_required": decision.clarification_required,
            "clarification_questions": decision.clarification_questions,
            "agent_execution_status": {"supervisor": "completed"},
            "messages": [AIMessage(content="Supervisor created the agent plan.")],
            "llm_calls": calls_made,
        }
    except Exception as exc:
        # Controlled fallback: route through full workflow and record the fallback reason
        fallback_constraints = TripConstraints().model_dump()
        reasoning = (
            f"Supervisor structured routing failed ({type(exc).__name__}); "
            "using full travel workflow fallback."
        )
        return {
            "selected_agents": AGENT_ORDER.copy(),
            "trip_constraints": fallback_constraints,
            "supervisor_reasoning": reasoning,
            "clarification_required": False,
            "clarification_questions": [],
            "agent_execution_status": {"supervisor": "completed"},
            "errors": [{"agent": "supervisor", "error": str(exc)}],
            "messages": [AIMessage(content="Supervisor used fallback agent plan.")],
            "llm_calls": 1,
        }
