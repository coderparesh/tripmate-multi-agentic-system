# Agent Workflow & Human-in-the-Loop

```mermaid
flowchart TD
    START((START)) --> input_guardrail["input_guardrail (Fail-closed)"]
    input_guardrail -->|allowed = false| guardrail_blocked["guardrail_blocked"] --> END1((END))
    input_guardrail -->|allowed = true| supervisor["supervisor (Pydantic routing)"]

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
3. **Flight Agent**: Queries AviationStack MCP (`list_airports`, `list_airlines`) and generates route/booking guidance, explicitly labeling directory data vs. live pricing.
4. **Hotel Agent**: Queries Tavily MCP, parses/validates `http(s)` URLs into `HotelResult`.
5. **Weather Agent**: Reuses Supervisor-extracted destination (falling back to `extract_destination` only if needed) and retrieves live metric weather + forecast with timestamps.
6. **Budget Agent**: Runs after `aggregate_results` to assess cost feasibility using specialist outputs and constraints.
7. **Itinerary Agent**: Synthesizes the draft itinerary and incorporates `human_feedback` on revision loops while maintaining `itinerary_drafts`.
8. **Final Agent**: Polishes the approved plan into the final response.
