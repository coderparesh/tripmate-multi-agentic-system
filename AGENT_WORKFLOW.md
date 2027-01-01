# Agent Workflow & Human-in-the-Loop

```mermaid
flowchart TD
    START((START)) --> input_guardrail["input_guardrail (Fail-closed)"]
    input_guardrail -->|allowed = false| guardrail_blocked["guardrail_blocked"] --> END1((END))
    input_guardrail -->|allowed = true| supervisor["supervisor (Pydantic routing)"]

    supervisor -->|essential details missing| clarification["clarification (interrupt)"]
    clarification -->|still missing, one more round| clarification
    clarification -->|same routing as supervisor| specialists["selected specialists"]

    supervisor -->|Send API parallel fan-out| flight["flight_agent"]
    supervisor -->|Send API parallel fan-out| hotel["hotel_agent"]
    supervisor -->|Send API parallel fan-out| weather["weather_agent"]
    supervisor -->|if no specialists selected| aggregate["aggregate_results"]

    flight --> aggregate
    hotel --> aggregate
    weather --> aggregate

    aggregate -->|budget_agent selected| budget["budget_agent"] --> itinerary["itinerary_agent"]
    aggregate -->|budget_agent skipped| itinerary

    itinerary --> hitl["human_approval (interrupt)"]
    hitl -->|approved = true or revision >= MAX_REVISIONS| final["final_agent"] --> END2((END))
    hitl -->|approved = false and revision < MAX_REVISIONS| itinerary
```

## Agent Responsibilities
1. **Input Guardrail**: Validates travel intent; rejects empty, unrelated, or unsafe queries and fails closed on LLM/parsing errors.
2. **Supervisor Agent**: Extracts `TripConstraints` without inventing missing fields and selects the minimal set of specialist agents.
   - **Clarification**: when a trip has no destination, no dates or duration, or no departure city for flights, the graph pauses before any specialist runs. Budget and traveller count are optional and are only asked alongside a required question.
   - **Dates**: `services/trip_dates.py` resolves relative dates from the server's current date. "Next Friday" means Friday of the following Monday-Sunday week. Approximate timing is kept in `travel_period`, never turned into an exact date.
3. **Flight Agent**: Gives general route and booking guidance from the LLM, labelled `UNAVAILABLE` for fares. Lines quoting money amounts are removed, and an external Google Flights link is built from the trip details (`services/flight_search.py`). It makes no AviationStack calls. A missing return date is derived from the trip length, and this is stated in the limitations. A question about a numbered flight's status (for example "Is AI306 delayed?") is looked up in Aviationstack (`services/flight_status.py`). If that is the whole request, no LLM writes the answer and the workflow ends after this agent, with no itinerary or approval step.
4. **Hotel Agent**: Uses StayingAPI when a live key is set, otherwise Tavily web search (`services/hotel_search.py`). From web results it lists only hotel names that appear in the source page, with no prices or ratings, and adds an external Google Hotels link.
5. **Weather Agent**: Reuses Supervisor-extracted destination (falling back to `extract_destination` only if needed) and retrieves live metric weather + forecast with timestamps.
6. **Budget Agent**: Runs after `aggregate_results` to assess cost feasibility using specialist outputs and constraints.
7. **Itinerary Agent**: Synthesizes the draft itinerary and incorporates `human_feedback` on revision loops while maintaining `itinerary_drafts`.
8. **Final Agent**: Polishes the approved plan into the final response.
