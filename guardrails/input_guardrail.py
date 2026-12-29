"""Input guardrail validation separated from Supervisor routing."""

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from models.travel import GuardrailDecision, extract_json_object

GUARDRAIL_SYSTEM_PROMPT = (
    "You are the input guardrail for TripMate AI, a travel-planning assistant. "
    "Evaluate whether the user's request is a legitimate travel-planning or "
    "travel-information query."
)

GUARDRAIL_USER_TEMPLATE = """Determine whether the following request belongs to travel planning or travel information.
Valid requests include destinations, flights, airports, airlines, hotels, accommodation,
weather, forecasts, budgets, visas, local transportation, sightseeing, food, packing,
or itineraries.

Rules:
1. Allow valid travel questions even when details (origin, dates, budget) are incomplete.
2. Block clearly unrelated requests (e.g. coding, math homework, general trivia, politics).
3. Block harmful, dangerous, or illegal instructions.
4. Provide a clear, concise reason when blocking.

User request:
{query}"""


def evaluate_input_guardrail(query: str, llm: Any) -> tuple[GuardrailDecision, int]:
    """Validate a user query against travel-domain guardrails.

    Never fails open: LLM or parsing errors return ``allowed=False`` with an
    explicit error reason.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return (
            GuardrailDecision(
                allowed=False,
                reason="Please enter a travel-related question or trip request.",
                category="invalid_input",
            ),
            0,
        )

    user_prompt = GUARDRAIL_USER_TEMPLATE.format(query=cleaned_query)

    try:
        structured_llm = llm.with_structured_output(GuardrailDecision)
        decision = structured_llm.invoke(
            [
                SystemMessage(content=GUARDRAIL_SYSTEM_PROMPT),
                HumanMessage(content=user_prompt),
            ]
        )
        if not isinstance(decision, GuardrailDecision):
            decision = GuardrailDecision.model_validate(decision)
        return decision, 1
    except Exception as structured_exc:
        # Attempt one raw-JSON parse fallback only if structured output adapter failed
        # on formatting, still failing closed if parsing or LLM invocation fails.
        try:
            raw_msg = llm.invoke(
                [
                    SystemMessage(
                        content=GUARDRAIL_SYSTEM_PROMPT + " Return strict JSON only."
                    ),
                    HumanMessage(
                        content=user_prompt
                        + '\n\nReturn strict JSON: {"allowed": true|false, "reason": "...", "category": "travel|unrelated|unsafe"}'
                    ),
                ]
            )
            parsed = extract_json_object(str(raw_msg.content))
            decision = GuardrailDecision.model_validate(parsed)
            return decision, 1
        except Exception as fallback_exc:
            return (
                GuardrailDecision(
                    allowed=False,
                    reason=(
                        "Unable to validate your request right now due to a "
                        "guardrail service error. Please try again."
                    ),
                    category="error",
                ),
                1,
            )


def input_guardrail_node(state: dict[str, Any], llm: Any) -> dict[str, Any]:
    """LangGraph node that enforces the input guardrail before Supervisor routing."""
    query = state.get("user_query", "")

    decision, calls_made = evaluate_input_guardrail(query, llm)

    if not decision.allowed:
        reason = decision.reason.strip() or (
            "TripMate AI can only assist with travel-planning requests. "
            "Please ask about destinations, flights, hotels, weather, budgets, or itineraries."
        )
        return {
            "guardrail_allowed": False,
            "guardrail_reason": reason,
            "guardrail_error": decision.category == "error",
            "selected_agents": [],
            "final_response": reason,
            "agent_execution_status": {
                "input_guardrail": "failed" if decision.category == "error" else "completed"
            },
            "messages": [AIMessage(content=f"Guardrail blocked request: {reason}")],
            "llm_calls": calls_made,
        }

    return {
        "guardrail_allowed": True,
        "guardrail_reason": decision.reason.strip(),
        "guardrail_error": False,
        "agent_execution_status": {"input_guardrail": "completed"},
        "llm_calls": calls_made,
    }
