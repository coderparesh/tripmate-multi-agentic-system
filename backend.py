import os
import certifi
from dotenv import load_dotenv

load_dotenv()
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

from typing import Any
import uuid
import asyncio
import logging
import time
from langgraph.graph import StateGraph, START, END
from langgraph.types import Command, interrupt
from langchain_core.messages import (
    AnyMessage,
    HumanMessage,
    AIMessage,
    SystemMessage,
)
from langchain_groq import ChatGroq

from database.checkpoint import (
    check_database_health,
    close_checkpointer,
    get_checkpointer,
    get_database_url,
    init_checkpointer,
)
from services.observability import build_run_config, configure_langsmith
from services.prompt_budget import clip_to_tokens, fit_sections

configure_langsmith()

logger = logging.getLogger(__name__)

from agents.supervisor import supervisor_node
from graph.nodes import aggregate_results_node
from graph.routing import (
    MAX_REVISIONS,
    route_after_aggregation,
    route_after_human_approval,
    route_from_guardrail,
    route_from_supervisor,
)
from graph.state import TravelState
from guardrails.input_guardrail import input_guardrail_node
from mcp_client import (
    tavily_mcp_search,
    aviation_mcp_call,
    extract_destination,
    forecast_mcp_search,
    parse_tavily_results,
    weather_mcp_search,
)
from models.agents import (
    BudgetResult,
    FlightResult,
    HotelItem,
    HotelResult,
    WeatherResult,
)
from models.travel import AGENT_ORDER, KNOWN_AGENTS, TripConstraints


GROQ_API_KEY = os.getenv("GROQ_API_KEY")

if not GROQ_API_KEY:
    raise ValueError("GROQ_API_KEY is missing. Please add it to your .env file.")

GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

# =========================
# LLM
# =========================
llm = ChatGroq(
    model=GROQ_MODEL,
    api_key=GROQ_API_KEY,
    # Honours Groq's Retry-After, so per-minute limits delay a run instead of failing it.
    max_retries=5,
)

# =========================
# State imported from graph.state.TravelState
# =========================


# =========================
# Shared helpers
# =========================
def _empty_constraints() -> dict[str, Any]:
    return TripConstraints().model_dump()


# =========================
# Input Guardrail + Supervisor Agent
# =========================
def input_guardrail(state: TravelState):
    return input_guardrail_node(state, llm)


def supervisor_agent(state: TravelState):
    return supervisor_node(state, llm)


# =========================
# Guardrail blocked response
# =========================
def guardrail_blocked_agent(state: TravelState):
    reason = state.get("final_response") or state.get("guardrail_reason") or (
        "This request was blocked by the travel input guardrail."
    )
    return {
        "final_response": reason,
        "messages": [AIMessage(content=reason)],
    }


# =========================
# Flight Agent - original behavior kept
# =========================
FLIGHT_AGENT_PROMPT = """
You are a travel flight expert.

User Query:
{query}

Airport Information:
{airport_data}

Airline Information:
{airline_data}

Generate:
1. Likely departure airport
2. Likely arrival airport
3. Airlines serving this route
4. Typical flight duration
5. Estimated airfare range
6. Peak season pricing warning
7. Booking advice

Return concise travel guidance.
"""


def flight_agent(state: TravelState):
    query = state["user_query"]
    constraints = state.get("trip_constraints") or {}
    errors: list[dict[str, str]] = []
    calls_made = 0

    # Directory lookups are optional context: some AviationStack plans refuse them,
    # and the LLM can still give clearly labelled general guidance without them.
    directory: dict[str, str] = {}
    for tool_name in ("list_airports", "list_airlines"):
        try:
            directory[tool_name] = str(
                asyncio.run(aviation_mcp_call(tool_name, {"limit": 20}))
            )[:3000]
        except Exception as exc:
            logger.warning("Flight agent MCP error: %s", exc)
            errors.append({"agent": "flight_agent", "error": str(exc)})

    unavailable = "Unavailable. Use general knowledge and label it as non-live guidance."
    if directory:
        search_status = "live_directory_only"
        availability = "directory_only_no_live_seats"
        sources = [f"AviationStack MCP ({', '.join(directory)})"]
        limitations = [
            "Airport and airline directory data does not include live seat availability or ticket prices."
        ]
    else:
        search_status = "general_guidance"
        availability = "not_live_checked"
        sources = []
        limitations = [
            "AviationStack data was unavailable; this is general guidance, not live flight data."
        ]

    try:
        prompt = FLIGHT_AGENT_PROMPT.format(
            query=query,
            airport_data=directory.get("list_airports", unavailable),
            airline_data=directory.get("list_airlines", unavailable),
        )

        response = llm.invoke(
            [
                SystemMessage(content="You are an expert travel flight planner."),
                HumanMessage(content=prompt),
            ]
        )
        flight_data = str(response.content)
        calls_made = 1
        status = "completed"
        structured = FlightResult(
            search_status=search_status,
            origin=constraints.get("origin"),
            destination=constraints.get("destination"),
            flight_availability_status=availability,
            price_information="Estimated / live ticket prices unavailable from AviationStack directory tools",
            sources=sources,
            limitations=limitations,
            summary=flight_data,
        ).model_dump()
    except Exception as exc:
        flight_data = f"Flight information unavailable: {exc}"
        errors.append({"agent": "flight_agent", "error": str(exc)})
        status = "failed"
        structured = FlightResult(
            search_status="unavailable",
            origin=constraints.get("origin"),
            destination=constraints.get("destination"),
            limitations=[str(exc)],
            summary=flight_data,
        ).model_dump()

    return {
        "flight_results": flight_data,
        "agent_execution_status": {"flight_agent": status},
        "agent_outputs": {"flight_agent": structured},
        "errors": errors,
        "messages": [AIMessage(content="Flight recommendations generated")],
        "llm_calls": calls_made,
    }


# =========================
# Hotel Agent - structured Tavily extraction
# =========================
def hotel_agent(state: TravelState):
    constraints = state.get("trip_constraints") or {}
    destination = (constraints.get("destination") or "").strip()
    prefs = (constraints.get("accommodation_preferences") or "").strip()
    query = (
        f"Best hotels in {destination} {prefs}".strip()
        if destination
        else f"Best hotels for {state['user_query']}"
    )
    errors: list[dict[str, str]] = []

    try:
        raw_results = asyncio.run(tavily_mcp_search(query))
        parsed_items = parse_tavily_results(raw_results)
        hotels = [
            HotelItem(
                hotel_name=item["title"],
                location=destination,
                description=item["content"],
                source_url=item["url"],
                availability_status="unverified",
            )
            for item in parsed_items[:6]
        ]
        sources = [h.source_url for h in hotels if h.source_url]

        if hotels:
            lines = []
            for h in hotels:
                src = f" ({h.source_url})" if h.source_url else ""
                lines.append(f"- **{h.hotel_name}**{src}: {h.description}")
            hotel_results = "\n".join(lines)
            search_status = "live_search"
        else:
            hotel_results = clip_to_tokens(raw_results, 1000)
            search_status = "raw_unparsed"

        status = "completed"
        structured = HotelResult(
            search_status=search_status,
            hotels=hotels,
            sources=sources,
            limitations=["Live room availability and checkout prices must be verified on the booking site."],
            summary=hotel_results,
        ).model_dump()
    except Exception as exc:
        logger.warning("Hotel agent MCP error: %s", exc)
        hotel_results = (
            "Live hotel search is temporarily unavailable. "
            "Provide general accommodation and neighborhood "
            "guidance based on the destination and clearly "
            "label it as non-live advice."
        )
        errors.append({"agent": "hotel_agent", "error": str(exc)})
        status = "failed"
        structured = HotelResult(
            search_status="unavailable",
            limitations=[str(exc)],
            summary=hotel_results,
        ).model_dump()

    return {
        "hotel_results": hotel_results,
        "agent_execution_status": {"hotel_agent": status},
        "agent_outputs": {"hotel_agent": structured},
        "errors": errors,
        "messages": [AIMessage(content="Hotel information processed.")],
        "llm_calls": 0,
    }


# =========================
# Weather Agent - structured WeatherResult
# =========================
def weather_agent(state: TravelState):
    constraints = state.get("trip_constraints") or {}
    city = (constraints.get("destination") or "").strip()
    calls_made = 0
    errors: list[dict[str, str]] = []

    try:
        if not city:
            calls_made = 1
            city = extract_destination(state["user_query"])

        weather_data = asyncio.run(weather_mcp_search(city))
        forecast_data = asyncio.run(forecast_mcp_search(city))

        timestamp = (
            weather_data.get("timestamp", "")
            if isinstance(weather_data, dict)
            else ""
        )
        temp_val = (
            f"{weather_data.get('temperature_c')} °C"
            if isinstance(weather_data, dict) and weather_data.get("temperature_c") is not None
            else ""
        )
        forecast_list = (
            forecast_data.get("forecast", [])
            if isinstance(forecast_data, dict) and isinstance(forecast_data.get("forecast"), list)
            else []
        )

        weather_results = f"""
Current Weather (metric, fetched {timestamp or 'live'}):
{weather_data}

Forecast:
{forecast_data}
"""
        status = "completed"
        structured = WeatherResult(
            search_status="live",
            destination=city,
            current_conditions=weather_data if isinstance(weather_data, dict) else {"raw": weather_data},
            forecast=forecast_list,
            temperature=temp_val,
            data_timestamp=timestamp,
            units="metric",
            summary=weather_results,
        ).model_dump()
    except Exception as exc:
        logger.warning("Weather agent MCP error: %s", exc)
        weather_results = (
            f"Live weather information for {city or 'the destination'} "
            "is temporarily unavailable. Give general "
            "seasonal guidance and advise the traveler "
            "to verify the forecast before departure."
        )
        errors.append({"agent": "weather_agent", "error": str(exc)})
        status = "failed"
        structured = WeatherResult(
            search_status="unavailable",
            destination=city,
            summary=weather_results,
        ).model_dump()

    return {
        "weather_results": weather_results,
        "agent_execution_status": {"weather_agent": status},
        "agent_outputs": {"weather_agent": structured},
        "errors": errors,
        "messages": [AIMessage(content="Weather information processed.")],
        "llm_calls": calls_made,
    }


# =========================
# Budget Agent - new specialist
# =========================
def budget_agent(state: TravelState):
    sections = fit_sections(
        {key: state.get(key) for key in ("flight_results", "hotel_results", "weather_results")}
    )
    prompt = f"""
Analyze whether this trip is realistic for the user's budget.

User Query:
{state['user_query']}

Trip Constraints:
{state.get('trip_constraints', {})}

Flight Results:
{sections['flight_results']}

Hotel Results:
{sections['hotel_results']}

Weather Results:
{sections['weather_results']}

Return:
1. Estimated cost categories
2. Budget risk areas
3. Money-saving suggestions
4. Overall feasibility

If exact live prices are unavailable, clearly label estimates as approximate.
"""

    currency = (state.get("trip_constraints") or {}).get("currency") or "USD"
    try:
        response = llm.invoke(
            [
                SystemMessage(content="You are a practical travel budget analyst."),
                HumanMessage(content=prompt),
            ]
        )
    except Exception as exc:
        # The itinerary is still useful without a budget assessment.
        logger.warning("Budget agent LLM error: %s", exc)
        budget_summary = (
            "Budget assessment is temporarily unavailable. "
            "Label any cost figures as rough estimates."
        )
        return {
            "budget_results": budget_summary,
            "agent_execution_status": {"budget_agent": "failed"},
            "agent_outputs": {
                "budget_agent": BudgetResult(
                    currency=currency,
                    budget_feasibility="Unavailable",
                    limitations=["The budget assessment could not be generated."],
                    summary=budget_summary,
                ).model_dump()
            },
            "errors": [{"agent": "budget_agent", "error": str(exc)}],
            "messages": [AIMessage(content="Budget assessment unavailable.")],
            "llm_calls": 1,
        }

    budget_summary = str(response.content)
    structured = BudgetResult(
        currency=currency,
        budget_feasibility="See detailed assessment",
        limitations=["Cost figures are approximate unless live provider quotes are attached."],
        summary=budget_summary,
    ).model_dump()

    return {
        "budget_results": budget_summary,
        "agent_execution_status": {"budget_agent": "completed"},
        "agent_outputs": {"budget_agent": structured},
        "messages": [AIMessage(content="Budget assessment generated.")],
        "llm_calls": 1,
    }


# =========================
# Itinerary Agent - original behavior extended with selected results & HITL revisions
# =========================
def itinerary_agent(state: TravelState):
    feedback = (state.get("human_feedback") or "").strip()
    previous_draft = (state.get("itinerary") or "").strip()
    drafts = list(state.get("itinerary_drafts") or [])
    revision_count = state.get("revision_count", 0)

    sections = fit_sections(
        {
            "previous_draft": previous_draft if feedback else "",
            **{
                key: state.get(key)
                for key in ("flight_results", "hotel_results", "weather_results", "budget_results")
            },
        },
        priority="previous_draft",
    )

    revision_section = ""
    if feedback and previous_draft:
        revision_section = f"""
Previous Draft (Revision {revision_count - 1}):
{sections['previous_draft']}

Human Revision Feedback (MUST be addressed carefully):
{feedback}
"""

    prompt = f"""
Create a complete travel itinerary.

User Query:
{state['user_query']}

Trip Constraints:
{state.get('trip_constraints', {})}

Flight Results:
{sections['flight_results']}

Hotel Results:
{sections['hotel_results']}

Weather Results:
{sections['weather_results']}

Budget Results:
{sections['budget_results']}
{revision_section}
Make the itinerary practical, budget-aware, and easy to follow.
Create a clear draft that is ready for human review.
Keep the draft under about 900 words.
"""

    response = llm.invoke(
        [
            SystemMessage(content="You are an expert travel planner."),
            HumanMessage(content=prompt),
        ]
    )

    draft_text = str(response.content)
    drafts.append(
        {
            "revision": revision_count,
            "draft": draft_text,
            "feedback_applied": feedback,
        }
    )

    if revision_count > 0:
        approval_request = (
            f"Revised draft (revision {revision_count}/{MAX_REVISIONS}) is ready. "
            "Approve it to finalize, or provide further feedback."
        )
    else:
        approval_request = (
            "Please review the generated draft itinerary. Approve it to create the "
            "final polished plan, or provide feedback for revision."
        )

    return {
        "itinerary": draft_text,
        "itinerary_drafts": drafts,
        "approval_request": approval_request,
        "agent_execution_status": {"itinerary_agent": "completed"},
        "messages": [AIMessage(content="Draft itinerary created for human review.")],
        "llm_calls": 1,
    }


# =========================
# Human-in-the-Loop approval
# =========================
def human_approval_agent(state: TravelState):
    revision_count = state.get("revision_count", 0)
    # Do not wrap interrupt() in try/except. LangGraph uses it to pause execution.
    review = interrupt(
        {
            "question": "Do you approve this itinerary?",
            "draft_itinerary": state.get("itinerary", ""),
            "approval_request": state.get("approval_request", ""),
            "selected_agents": state.get("selected_agents", []),
            "supervisor_reasoning": state.get("supervisor_reasoning", ""),
            "revision_count": revision_count,
            "max_revisions": MAX_REVISIONS,
            "expected_response": {
                "approved": True,
                "feedback": "Optional revision feedback",
            },
        }
    )

    approved = bool(review.get("approved", False))
    human_feedback = str(review.get("feedback", "")).strip()
    next_revision_count = revision_count if approved else revision_count + 1

    return {
        "approved": approved,
        "human_feedback": human_feedback,
        "revision_count": next_revision_count,
        "messages": [
            AIMessage(
                content=(
                    "Human approved the itinerary."
                    if approved
                    else f"Human requested revision ({next_revision_count}/{MAX_REVISIONS})."
                )
            )
        ],
    }


# =========================
# Final Response Agent - original format kept, HITL feedback added
# =========================
def final_agent(state: TravelState):
    if state.get("approved", False):
        review_instruction = (
            "The user approved the draft. Preserve its decisions while polishing it."
        )
    else:
        review_instruction = f"""
The user requested a revision. Apply this feedback carefully:
{state.get('human_feedback', '') or 'Improve the draft before finalizing it.'}
"""

    sections = fit_sections(
        {
            key: state.get(key)
            for key in (
                "itinerary",
                "flight_results",
                "hotel_results",
                "weather_results",
                "budget_results",
            )
        },
        priority="itinerary",
    )

    final_prompt = f"""
Generate the final travel response for the user.

Human Review:
{review_instruction}

User Request:
{state['user_query']}

Supervisor Constraints:
{state.get('trip_constraints', {})}

Flights:
{sections['flight_results']}

Hotels:
{sections['hotel_results']}

Weather:
{sections['weather_results']}

Budget Analysis:
{sections['budget_results']}

Draft Itinerary:
{sections['itinerary']}

Format the final answer beautifully using these sections:
1. Trip Summary
2. Flight Information
3. Hotel Suggestions
4. Weather Information
5. Day-by-Day Itinerary
6. Estimated Budget
7. Final Recommendations

Important:
- Be clear and practical.
- Mention that live flight APIs may not provide ticket prices when pricing is unavailable.
- Include weather-based travel advice.
- Keep the response useful for real travel planning.
- Incorporate the human feedback when revision was requested.
"""

    response = llm.invoke(
        [
            SystemMessage(
                content="You are a professional AI travel booking assistant."
            ),
            HumanMessage(content=final_prompt),
        ]
    )

    return {
        "final_response": response.content,
        "agent_execution_status": {"final_agent": "completed"},
        "messages": [response],
        "llm_calls": 1,
    }


# =========================
# Build Graph (Parallel Fan-Out / Fan-In)
# =========================
graph = StateGraph(TravelState)

graph.add_node("input_guardrail", input_guardrail)
graph.add_node("supervisor", supervisor_agent)
graph.add_node("guardrail_blocked", guardrail_blocked_agent)
graph.add_node("flight_agent", flight_agent)
graph.add_node("hotel_agent", hotel_agent)
graph.add_node("weather_agent", weather_agent)
graph.add_node("aggregate_results", aggregate_results_node)
graph.add_node("budget_agent", budget_agent)
graph.add_node("itinerary_agent", itinerary_agent)
graph.add_node("human_approval", human_approval_agent)
graph.add_node("final_agent", final_agent)

graph.add_edge(START, "input_guardrail")
graph.add_conditional_edges(
    "input_guardrail",
    route_from_guardrail,
    {
        "supervisor": "supervisor",
        "guardrail_blocked": "guardrail_blocked",
    },
)
graph.add_conditional_edges(
    "supervisor",
    route_from_supervisor,
    [
        "flight_agent",
        "hotel_agent",
        "weather_agent",
        "aggregate_results",
        "guardrail_blocked",
    ],
)

graph.add_edge("flight_agent", "aggregate_results")
graph.add_edge("hotel_agent", "aggregate_results")
graph.add_edge("weather_agent", "aggregate_results")

graph.add_conditional_edges(
    "aggregate_results",
    route_after_aggregation,
    {
        "budget_agent": "budget_agent",
        "itinerary_agent": "itinerary_agent",
    },
)
graph.add_edge("budget_agent", "itinerary_agent")
graph.add_edge("itinerary_agent", "human_approval")
graph.add_conditional_edges(
    "human_approval",
    route_after_human_approval,
    {
        "final_agent": "final_agent",
        "itinerary_agent": "itinerary_agent",
    },
)
graph.add_edge("final_agent", END)
graph.add_edge("guardrail_blocked", END)

# =========================
# Lazy / Lifespan-Managed Graph Compilation
# =========================
_travel_graph = None
_THREAD_HISTORY: list[dict[str, Any]] = []


def init_backend():
    """Initialize PostgreSQL checkpointer and compile the LangGraph workflow."""
    global _travel_graph
    checkpointer = init_checkpointer()
    _travel_graph = graph.compile(checkpointer=checkpointer)
    return _travel_graph


def shutdown_backend():
    """Close PostgreSQL pool and reset compiled graph reference."""
    global _travel_graph
    _travel_graph = None
    close_checkpointer()


def get_travel_graph():
    """Return the compiled travel_graph, initializing lazily if needed."""
    global _travel_graph
    if _travel_graph is None:
        checkpointer = get_checkpointer()
        _travel_graph = graph.compile(checkpointer=checkpointer)
    return _travel_graph


def set_travel_graph(custom_graph) -> None:
    """Override the compiled graph (primarily for isolated unit tests)."""
    global _travel_graph
    _travel_graph = custom_graph


def _record_thread_summary(thread_id: str, serialized: dict[str, Any], user_query: str = "") -> None:
    """Keep a bounded in-memory summary of recent threads for /api/history."""
    entry = {
        "thread_id": thread_id,
        "user_query": user_query or serialized.get("user_query", ""),
        "requires_approval": serialized.get("requires_approval", False),
        "approved": serialized.get("approved"),
        "revision_count": serialized.get("revision_count", 0),
        "guardrail_allowed": serialized.get("guardrail_allowed", True),
        "selected_agents": serialized.get("selected_agents", []),
        "updated_at": time.time(),
    }
    for idx, existing in enumerate(_THREAD_HISTORY):
        if existing["thread_id"] == thread_id:
            if not entry["user_query"]:
                entry["user_query"] = existing.get("user_query", "")
            del _THREAD_HISTORY[idx]
            break
    _THREAD_HISTORY.insert(0, entry)
    del _THREAD_HISTORY[50:]


def list_thread_history(limit: int = 20) -> list[dict[str, Any]]:
    """Return recent conversation summaries."""
    return _THREAD_HISTORY[: max(1, min(limit, 50))]


# =========================
# FastAPI-facing helpers
# =========================
def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
    interrupts = result.get("__interrupt__", [])
    if not interrupts:
        return None

    first_interrupt = interrupts[0]
    payload = getattr(first_interrupt, "value", first_interrupt)
    return payload if isinstance(payload, dict) else {"value": payload}


def _serialize_result(
    result: dict[str, Any],
    thread_id: str,
) -> dict[str, Any]:
    messages = result.get("messages", [])
    last_message = messages[-1].content if messages else ""
    answer = result.get("final_response") or last_message
    interrupt_payload = _interrupt_payload(result)

    if interrupt_payload:
        answer = interrupt_payload.get("draft_itinerary") or result.get(
            "itinerary", ""
        )

    return {
        "thread_id": thread_id,
        "user_query": result.get("user_query", ""),
        "answer": answer,
        "requires_approval": interrupt_payload is not None,
        "approval_request": (
            interrupt_payload.get("approval_request", "")
            if interrupt_payload
            else result.get("approval_request", "")
        ),
        "flight_results": result.get("flight_results", ""),
        "hotel_results": result.get("hotel_results", ""),
        "weather_results": result.get("weather_results", ""),
        "budget_results": result.get("budget_results", ""),
        "itinerary": (
            interrupt_payload.get("draft_itinerary", "")
            if interrupt_payload
            else result.get("itinerary", "")
        ),
        "selected_agents": result.get("selected_agents", []),
        "trip_constraints": result.get("trip_constraints", {}),
        "supervisor_reasoning": result.get("supervisor_reasoning", ""),
        "guardrail_allowed": result.get("guardrail_allowed", True),
        "guardrail_reason": result.get("guardrail_reason", ""),
        "guardrail_error": result.get("guardrail_error", False),
        "clarification_required": result.get("clarification_required", False),
        "clarification_questions": result.get("clarification_questions", []),
        "agent_execution_status": result.get("agent_execution_status", {}),
        "agent_outputs": result.get("agent_outputs", {}),
        "errors": result.get("errors", []),
        "aggregated_results": result.get("aggregated_results", {}),
        "approved": result.get("approved"),
        "human_feedback": result.get("human_feedback", ""),
        "revision_count": result.get("revision_count", 0),
        "max_revisions": MAX_REVISIONS,
        "itinerary_drafts": result.get("itinerary_drafts", []),
        "llm_calls": result.get("llm_calls", 0),
    }


def _can_resume(snapshot: Any) -> bool:
    """True when a thread awaits review, or failed in a step that follows a review.

    In the second case the review is already checkpointed, so only the failed
    step needs to run again.
    """
    pending = set(snapshot.next or ())
    if pending & {"human_approval", "final_agent"}:
        return True
    return "itinerary_agent" in pending and snapshot.values.get("revision_count", 0) > 0


def get_thread_state(thread_id: str) -> dict[str, Any] | None:
    """Fetch the latest serialized state for an existing thread_id."""
    if not thread_id:
        return None
    tg = get_travel_graph()
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = tg.get_state(config)
    if not snapshot or not snapshot.values:
        return None

    values = dict(snapshot.values)
    awaiting = _can_resume(snapshot)
    serialized = _serialize_result(values, thread_id)
    if awaiting:
        serialized["requires_approval"] = True
        serialized["answer"] = values.get("itinerary") or serialized["answer"]
    return serialized


def run_travel_agent(user_input: str, thread_id: str | None = None):
    """Start a new travel-planning run and pause at human approval."""
    tg = get_travel_graph()

    if thread_id:
        snapshot = tg.get_state({"configurable": {"thread_id": thread_id}})
        if snapshot and snapshot.values:
            if "human_approval" in (snapshot.next or ()):
                raise ValueError(
                    "This conversation is awaiting approval. Please approve or "
                    "revise the current draft, or start a new conversation."
                )
            # Completed thread: issue a fresh thread_id to avoid overwriting history
            thread_id = f"user_{uuid.uuid4().hex}"
    else:
        thread_id = f"user_{uuid.uuid4().hex}"

    config = build_run_config(
        thread_id=thread_id,
        run_name="tripmate_plan",
        tags=["tripmate-ai", "travel-plan"],
    )

    result = tg.invoke(
        {
            "messages": [HumanMessage(content=user_input)],
            "user_query": user_input,
            "guardrail_allowed": True,
            "guardrail_reason": "",
            "guardrail_error": False,
            "selected_agents": [],
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": "",
            "clarification_required": False,
            "clarification_questions": [],
            "agent_execution_status": {},
            "agent_outputs": {},
            "errors": [],
            "aggregated_results": {},
            "flight_results": "",
            "hotel_results": "",
            "weather_results": "",
            "budget_results": "",
            "itinerary": "",
            "itinerary_drafts": [],
            "revision_count": 0,
            "approval_request": "",
            "approved": False,
            "human_feedback": "",
            "final_response": "",
            "execution_metadata": {},
            "llm_calls": 0,
        },
        config=config,
    )

    serialized = _serialize_result(result, thread_id)
    _record_thread_summary(thread_id, serialized, user_input)
    return serialized


def resume_travel_agent(
    thread_id: str,
    approved: bool,
    feedback: str = "",
):
    """Resume the paused LangGraph thread after human review."""
    if not thread_id:
        raise ValueError("thread_id is required to resume a travel plan.")

    tg = get_travel_graph()
    config = build_run_config(
        thread_id=thread_id,
        run_name="tripmate_hitl_resume",
        tags=["tripmate-ai", "hitl"],
    )
    snapshot = tg.get_state({"configurable": {"thread_id": thread_id}})
    if not snapshot or not snapshot.values:
        raise ValueError(f"Thread '{thread_id}' was not found.")
    if not _can_resume(snapshot):
        raise ValueError(
            f"Thread '{thread_id}' is already completed or not awaiting human approval."
        )

    if "human_approval" in snapshot.next:
        graph_input = Command(
            resume={
                "approved": approved,
                "feedback": feedback.strip(),
            }
        )
    else:
        # The step after the review failed (e.g. a rate limit): rerun just that step.
        graph_input = None

    result = tg.invoke(graph_input, config=config)

    serialized = _serialize_result(result, thread_id)
    _record_thread_summary(thread_id, serialized)
    return serialized
