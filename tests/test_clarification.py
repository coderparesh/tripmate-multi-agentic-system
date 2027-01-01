"""Tests for the clarification workflow, date handling, and its separation from approval."""

from datetime import date
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from groq import RateLimitError
import httpx
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
import pytest

import app
import backend
from agents.supervisor import apply_clarification, build_clarification_questions, supervisor_node
from models.travel import SupervisorDecision, TripConstraints
from services.trip_dates import normalize_trip_dates

THURSDAY = date(2026, 12, 31)
ALL_AGENTS = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"]


def _llm(constraints=None, **decision):
    """Return an LLM whose structured output is a routing decision or extracted answers."""
    llm = MagicMock()

    def structured(schema):
        value = (
            SupervisorDecision(trip_constraints=constraints or TripConstraints(), **decision)
            if schema is SupervisorDecision
            else constraints
        )
        return MagicMock(invoke=MagicMock(return_value=value))

    llm.with_structured_output.side_effect = structured
    return llm


def _broken_llm():
    llm = MagicMock()
    llm.with_structured_output.side_effect = RuntimeError("LLM down")
    return llm


def _fields(questions):
    return [question["field"] for question in questions]


# --- Which questions are asked -------------------------------------------------


def _ask(query, selected, clarification_required=False, **constraints):
    llm = _llm(
        TripConstraints(**constraints),
        selected_agents=selected,
        clarification_required=clarification_required,
    )
    return supervisor_node({"user_query": query}, llm)


def test_missing_destination_is_asked():
    result = _ask("Plan a 5 day trip from Delhi", ["flight_agent", "itinerary_agent"], origin="Delhi", duration="5 days")
    assert result["clarification_required"] is True
    assert _fields(result["clarification_questions"]) == ["destination"]


def test_missing_dates_are_asked():
    result = _ask("Plan a trip to Tokyo from Delhi", ["flight_agent", "itinerary_agent"], origin="Delhi", destination="Tokyo")
    assert _fields(result["clarification_questions"]) == ["dates"]
    assert "Tokyo" in result["clarification_questions"][0]["question"]


def test_missing_origin_is_asked_only_when_flights_are_requested():
    known = {"destination": "Tokyo", "duration": "5 days"}
    with_flights = _ask("Plan a trip to Tokyo", ["flight_agent", "itinerary_agent"], **known)
    without_flights = _ask("Plan a trip to Tokyo", ["weather_agent", "itinerary_agent"], **known)
    assert _fields(with_flights["clarification_questions"]) == ["origin"]
    assert without_flights["clarification_required"] is False


def test_optional_details_never_cause_a_question_on_their_own():
    known = {"destination": "Tokyo", "duration": "5 days"}
    complete = _ask("Plan a trip to Tokyo from Delhi", ALL_AGENTS, origin="Delhi", **known)
    assert complete["clarification_required"] is False

    questions = build_clarification_questions(known, ALL_AGENTS)
    assert {q["field"]: q["required"] for q in questions} == {
        "origin": True,
        "travelers": False,
        "budget": False,
    }


def test_general_questions_are_not_interrupted():
    result = _ask("Which airlines allow 30 kg of baggage?", ["flight_agent"])
    assert result["clarification_required"] is False
    flagged = _ask("Find me a flight", ["flight_agent"], clarification_required=True)
    assert _fields(flagged["clarification_questions"]) == ["destination", "dates", "origin"]


# --- Dates ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "phrase,departure,return_date",
    [
        ("tomorrow", "2027-01-01", None),
        ("next Monday", "2027-01-04", None),
        ("this Friday", "2027-01-01", None),
        ("next Friday", "2027-01-08", None),
        ("this weekend", "2027-01-02", "2027-01-03"),
        ("next weekend", "2027-01-09", "2027-01-10"),
        ("in 2 weeks", "2027-01-14", None),
        ("5 to 12 March", "2027-03-05", "2027-03-12"),
        ("28 December to 3 January", "2027-12-28", "2028-01-03"),
    ],
)
def test_dates_are_resolved_to_iso(phrase, departure, return_date):
    result = normalize_trip_dates({"departure_date": phrase}, phrase, THURSDAY)
    assert (result["departure_date"], result["return_date"]) == (departure, return_date)


@pytest.mark.parametrize("phrase", ["2025-01-01", "March 5 2025", "05/03/2027", "31 February", "flexible"])
def test_past_ambiguous_or_invalid_dates_are_not_kept(phrase):
    result = normalize_trip_dates({"departure_date": phrase}, phrase, THURSDAY)
    assert result["departure_date"] is None
    assert result["travel_period"] is None


def test_approximate_period_is_not_turned_into_an_exact_date():
    result = normalize_trip_dates({"departure_date": "next month"}, "Goa next month", THURSDAY)
    assert result["departure_date"] is None
    assert result["travel_period"] == "January 2027"


def test_relative_wording_outranks_a_date_miscalculated_by_the_llm():
    wrong = normalize_trip_dates({"departure_date": "2027-01-05"}, "Goa next Monday", THURSDAY)
    assert wrong["departure_date"] == "2027-01-04"
    back = normalize_trip_dates({"return_date": "2027-01-01"}, "I must be back by next Friday", THURSDAY)
    assert (back["departure_date"], back["return_date"]) == (None, "2027-01-08")


def test_return_date_calculated_by_the_llm_is_not_kept():
    trip = {"departure_date": "2027-01-02", "return_date": "2027-01-09", "duration": "1 week"}
    result = normalize_trip_dates(trip, "the day after tomorrow for a week", THURSDAY)
    assert (result["departure_date"], result["return_date"]) == ("2027-01-02", None)


# --- Applying answers -----------------------------------------------------------


def _state(**constraints):
    return {"selected_agents": ["flight_agent", "itinerary_agent"], "trip_constraints": constraints}


def test_natural_language_answers_are_merged_without_losing_known_details():
    llm = _llm(TripConstraints(origin="Mumbai", departure_date="next Monday", duration="5 days", destination="Osaka"))
    answers = {"dates": "leaving next Monday for about 5 days", "origin": "I'm based in Mumbai"}
    result = apply_clarification(_state(destination="Tokyo"), {"answers": answers}, llm, THURSDAY)
    trip = result["trip_constraints"]
    assert (trip["origin"], trip["departure_date"], trip["duration"]) == ("Mumbai", "2027-01-04", "5 days")
    assert trip["destination"] == "Tokyo"
    assert result["clarification_required"] is False
    assert result["llm_calls"] == 1


def test_answers_are_still_understood_when_the_llm_fails():
    answers = {"destination": "to Tokyo", "dates": "next weekend", "origin": "Delhi", "travelers": "2 adults"}
    result = apply_clarification(_state(), {"answers": answers}, _broken_llm(), THURSDAY)
    trip = result["trip_constraints"]
    assert (trip["destination"], trip["origin"], trip["number_of_travelers"]) == ("Tokyo", "Delhi", 2)
    assert (trip["departure_date"], trip["return_date"]) == ("2027-01-09", "2027-01-10")


def test_whole_sentences_are_asked_again_instead_of_stored_when_the_llm_fails():
    answers = {"destination": "I was thinking Kyoto in Japan", "dates": "tomorrow", "origin": "we live in Pune"}
    result = apply_clarification(_state(), {"answers": answers}, _broken_llm(), THURSDAY)
    assert _fields(result["clarification_questions"]) == ["destination", "origin"]
    assert result["trip_constraints"]["origin"] is None


def test_null_special_requirements_from_the_llm_are_accepted():
    assert TripConstraints.model_validate({"special_requirements": None}).special_requirements == []


def test_unusable_required_answer_is_asked_once_more_then_planning_continues():
    state = _state(destination="Tokyo", origin="Delhi")
    first = apply_clarification(state, {"answers": {"dates": "not sure"}}, _broken_llm(), THURSDAY)
    assert _fields(first["clarification_questions"]) == ["dates"]
    second = apply_clarification({**state, **first}, {"answers": {"dates": "no idea"}}, _broken_llm(), THURSDAY)
    assert second["clarification_required"] is False
    assert second["trip_constraints"]["departure_date"] is None


# --- Full workflow --------------------------------------------------------------


@pytest.fixture
def workflow():
    """Run the real graph with mocked providers; the supervisor finds only a destination."""
    backend.set_travel_graph(backend.graph.compile(checkpointer=MemorySaver()))
    guardrail = {"guardrail_allowed": True, "agent_execution_status": {"input_guardrail": "completed"}, "llm_calls": 1}
    selected = ["flight_agent", "weather_agent", "itinerary_agent"]
    known = {"destination": "Tokyo"}
    supervisor = {
        "selected_agents": selected,
        "trip_constraints": known,
        "clarification_required": True,
        "clarification_questions": build_clarification_questions(known, selected),
        "agent_execution_status": {"supervisor": "completed"},
        "llm_calls": 1,
    }
    with (
        patch("backend.input_guardrail_node", return_value=guardrail),
        patch("backend.supervisor_node", return_value=supervisor) as supervisor_mock,
        patch("backend.search_link_for_trip", return_value=(None, [])) as flight_search,
        patch("backend.weather_mcp_search", return_value={"temperature_c": 9}) as weather,
        patch("backend.forecast_mcp_search", return_value={"forecast": []}),
        patch("backend.llm") as llm,
    ):
        llm.with_structured_output.side_effect = RuntimeError("use the offline parser")
        yield MagicMock(supervisor=supervisor_mock, flights=flight_search, weather=weather, llm=llm)
    backend.set_travel_graph(None)


ANSWERS = {"dates": "tomorrow for 5 days", "origin": "Delhi"}


def test_clarification_and_approval_are_separate_pauses(workflow):
    workflow.llm.invoke.side_effect = [AIMessage(content=text) for text in ("Flights", "Draft 1", "Draft 2", "Final")]

    asked = backend.run_travel_agent("Plan a trip to Tokyo")
    thread_id = asked["thread_id"]
    assert asked["pending_action"] == "clarification"
    assert asked["requires_approval"] is False
    assert _fields(asked["clarification_questions"]) == ["dates", "origin"]
    assert workflow.flights.call_count == workflow.weather.call_count == 0
    assert backend.get_thread_state(thread_id)["pending_action"] == "clarification"
    with pytest.raises(ValueError, match="not awaiting human approval"):
        backend.resume_travel_agent(thread_id, approved=True)
    with pytest.raises(ValueError, match="waiting for trip details"):
        backend.run_travel_agent("Another trip", thread_id=thread_id)

    draft = backend.submit_clarification(thread_id, ANSWERS)
    assert draft["thread_id"] == thread_id
    assert draft["pending_action"] == "approval"
    assert draft["requires_approval"] is True
    assert draft["user_query"] == "Plan a trip to Tokyo"
    assert draft["trip_constraints"]["origin"] == "Delhi"
    assert date.fromisoformat(draft["trip_constraints"]["departure_date"]) > date.today()
    assert "Delhi" in workflow.llm.invoke.call_args_list[0].args[0][1].content
    with pytest.raises(ValueError, match="not waiting for trip details"):
        backend.submit_clarification(thread_id, ANSWERS)

    revised = backend.resume_travel_agent(thread_id, approved=False, feedback="Cheaper")
    assert (revised["pending_action"], revised["itinerary"]) == ("approval", "Draft 2")
    final = backend.resume_travel_agent(thread_id, approved=True)
    assert (final["pending_action"], final["answer"]) == (None, "Final")

    # One supervisor run and one run per specialist across all four requests.
    assert workflow.supervisor.call_count == workflow.weather.call_count == 1
    assert workflow.flights.call_count == 1


def test_completed_agents_are_kept_when_a_step_after_clarification_fails(workflow):
    error = RateLimitError(
        "limit", response=httpx.Response(429, request=httpx.Request("POST", "https://api.groq.com")), body=None
    )
    workflow.llm.invoke.side_effect = [AIMessage(content="Flights"), error, AIMessage(content="Draft")]
    thread_id = backend.run_travel_agent("Plan a trip to Tokyo")["thread_id"]
    with pytest.raises(RateLimitError):
        backend.submit_clarification(thread_id, ANSWERS)
    assert backend.get_thread_state(thread_id)["pending_action"] == "retry"

    draft = backend.submit_clarification(thread_id, {})
    assert (draft["pending_action"], draft["itinerary"]) == ("approval", "Draft")
    assert draft["flight_results"] == "Flights"
    assert workflow.weather.call_count == 1
    assert workflow.flights.call_count == 1


def test_unusable_answer_pauses_for_a_second_round_and_skip_continues(workflow):
    workflow.llm.invoke.side_effect = [AIMessage(content="Flights"), AIMessage(content="Draft")]
    thread_id = backend.run_travel_agent("Plan a trip to Tokyo")["thread_id"]
    with pytest.raises(backend.InvalidClarificationError):
        backend.submit_clarification(thread_id, {"dates": "  "})

    again = backend.submit_clarification(thread_id, {"origin": "Delhi"})
    assert again["pending_action"] == "clarification"
    assert _fields(again["clarification_questions"]) == ["dates"]
    assert workflow.weather.call_count == 0

    draft = backend.submit_clarification(thread_id, {}, skip=True)
    assert draft["pending_action"] == "approval"
    assert draft["trip_constraints"]["origin"] == "Delhi"


# --- API ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body,outcome,status",
    [
        ({"answers": {"dates": "tomorrow"}}, {"return_value": {"thread_id": "t1", "pending_action": "approval"}}, 200),
        ({"answers": {}}, {"side_effect": backend.InvalidClarificationError("Please answer")}, 400),
        ({"answers": {}}, {"side_effect": ValueError("not waiting")}, 409),
        ({"answers": {}}, {"side_effect": RuntimeError("secret detail")}, 500),
        ({"answers": {"password": "x"}}, {}, 422),
        ({"answers": {"dates": "x" * 501}}, {}, 422),
    ],
)
def test_clarify_endpoint(body, outcome, status):
    with (
        patch("app.init_backend"),
        patch("app.shutdown_backend"),
        patch("app.submit_clarification", **outcome),
        TestClient(app.app) as client,
    ):
        response = client.post("/api/travel/clarify", json={"thread_id": "t1", **body})
    assert response.status_code == status
    assert "secret detail" not in response.text
