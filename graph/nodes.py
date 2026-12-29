"""Shared graph orchestration nodes such as specialist result aggregation."""

from typing import Any

from langchain_core.messages import AIMessage

from graph.routing import PARALLEL_SPECIALISTS
from graph.state import TravelState


def aggregate_results_node(state: TravelState) -> dict[str, Any]:
    """Collect parallel specialist results and normalize execution statuses.

    Preserves individual outputs and marks unselected specialists as 'skipped'
    without confusing unavailable data with successful retrieval.
    """
    selected = set(state.get("selected_agents", []))
    statuses = dict(state.get("agent_execution_status") or {})
    outputs = dict(state.get("agent_outputs") or {})

    field_map = {
        "flight_agent": "flight_results",
        "hotel_agent": "hotel_results",
        "weather_agent": "weather_results",
    }

    for agent_name in PARALLEL_SPECIALISTS:
        if agent_name not in selected:
            statuses.setdefault(agent_name, "skipped")
            continue

        result_key = field_map[agent_name]
        raw_value = state.get(result_key, "")
        if agent_name not in statuses:
            statuses[agent_name] = "completed" if raw_value else "failed"

        if agent_name not in outputs:
            outputs[agent_name] = {
                "status": statuses[agent_name],
                "summary": raw_value,
            }

    if "budget_agent" not in selected:
        statuses.setdefault("budget_agent", "skipped")

    aggregated = {
        "selected_specialists": [a for a in PARALLEL_SPECIALISTS if a in selected],
        "statuses": {a: statuses.get(a, "pending") for a in PARALLEL_SPECIALISTS},
        "flight_results": state.get("flight_results", ""),
        "hotel_results": state.get("hotel_results", ""),
        "weather_results": state.get("weather_results", ""),
        "errors": state.get("errors", []),
    }

    return {
        "agent_execution_status": statuses,
        "agent_outputs": outputs,
        "aggregated_results": aggregated,
        "messages": [AIMessage(content="Specialist results aggregated.")],
    }
