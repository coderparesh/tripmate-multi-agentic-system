"""Pydantic models for trip constraints, input guardrail, and supervisor routing."""

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from raw LLM text, stripping optional markdown fences."""
    cleaned = text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end < start:
            raise ValueError("Model response did not contain a JSON object.")
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


KNOWN_AGENTS: frozenset[str] = frozenset(
    {
        "flight_agent",
        "hotel_agent",
        "weather_agent",
        "budget_agent",
        "itinerary_agent",
    }
)

AGENT_ORDER: list[str] = [
    "flight_agent",
    "hotel_agent",
    "weather_agent",
    "budget_agent",
    "itinerary_agent",
]


class TripDetails(BaseModel):
    """Core trip details, all of which can be given in a clarification answer."""

    origin: str | None = None
    destination: str | None = None
    departure_date: str | None = None
    return_date: str | None = None
    # Approximate timing such as "March 2027", used when no exact date is known.
    travel_period: str | None = None
    duration: str | None = None
    number_of_travelers: int | None = Field(default=None, ge=1)
    budget: str | None = None
    currency: str | None = None


class TripConstraints(TripDetails):
    """Structured travel constraints extracted from the user request without fabrication."""

    travel_style: str | None = None
    accommodation_preferences: str | None = None
    special_requirements: list[str] = Field(default_factory=list)

    @field_validator("special_requirements", mode="before")
    @classmethod
    def null_means_no_requirements(cls, value: Any) -> Any:
        """LLMs often send null instead of an empty list."""
        return [] if value is None else value


ClarificationField = Literal["destination", "dates", "origin", "travelers", "budget"]


class ClarificationQuestion(BaseModel):
    """One question asked before the specialist agents run."""

    field: ClarificationField
    question: str
    required: bool = True
    placeholder: str = ""


class GuardrailDecision(BaseModel):
    """Structured decision from the input guardrail."""

    allowed: bool
    reason: str = ""
    category: Literal["travel", "unrelated", "unsafe", "invalid_input", "error"] = "travel"


class SupervisorDecision(BaseModel):
    """Validated routing decision produced by the Supervisor Agent."""

    selected_agents: list[str] = Field(min_length=1)
    trip_constraints: TripConstraints = Field(default_factory=TripConstraints)
    reasoning: str = ""
    clarification_required: bool = False
    clarification_questions: list[str] = Field(default_factory=list)

    @field_validator("selected_agents")
    @classmethod
    def validate_selected_agents(cls, agents: list[str]) -> list[str]:
        """Reject unknown agent names and preserve canonical execution order."""
        invalid = [name for name in agents if name not in KNOWN_AGENTS]
        if invalid:
            raise ValueError(f"Invalid agent name(s) selected: {', '.join(invalid)}")

        deduped = [name for name in AGENT_ORDER if name in agents]
        if not deduped:
            raise ValueError("Supervisor must select at least one valid specialist agent.")
        return deduped
