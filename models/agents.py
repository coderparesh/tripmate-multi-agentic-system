"""Structured Pydantic output models for all specialist and synthesis agents."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class FlightResult(BaseModel):
    """Structured output for the Flight Agent."""

    search_status: str = "unavailable"
    origin: str | None = None
    destination: str | None = None
    airline_information: list[str] = Field(default_factory=list)
    flight_availability_status: str = "not_live_checked"
    price_information: str = "Unavailable: no live fare provider is configured."
    data_label: str = "UNAVAILABLE"
    google_flights_url: str | None = None
    # A FlightStatusResponse, only when the user asked about a numbered flight.
    flight_status: dict | None = None
    sources: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    summary: str = ""


class HotelItem(BaseModel):
    """Individual hotel recommendation extracted from search results."""

    hotel_name: str
    location: str = ""
    description: str = ""
    price_information: str = "Check provider for live pricing"
    rating: str | None = None
    source_url: str = ""
    availability_status: str = "unverified"
    # Filled only from a provider's own fields; None means it was not supplied.
    address: str | None = None
    image_url: str | None = None
    room_details: str | None = None
    nightly_price: float | None = None
    total_price: float | None = None
    currency: str | None = None
    provider: str = ""
    data_label: str = "UNAVAILABLE"
    retrieved_at: datetime | None = None
    source_urls: list[str] = Field(default_factory=list)


class HotelGuide(BaseModel):
    """A web page to read; not a hotel."""

    title: str
    url: str
    snippet: str = ""


class HotelResult(BaseModel):
    """Structured output for the Hotel Agent."""

    search_status: str = "unavailable"
    data_label: str = "UNAVAILABLE"
    google_hotels_url: str | None = None
    hotels: list[HotelItem] = Field(default_factory=list)
    guides: list[HotelGuide] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    summary: str = ""


class WeatherResult(BaseModel):
    """Structured output for the Weather Agent."""

    search_status: str = "unavailable"
    destination: str = ""
    current_conditions: dict[str, Any] = Field(default_factory=dict)
    forecast: list[dict[str, Any]] = Field(default_factory=list)
    temperature: str = ""
    weather_warnings: list[str] = Field(default_factory=list)
    data_timestamp: str = ""
    units: str = "metric"
    current_provider: str = ""
    forecast_provider: str = ""
    # When the provider was called, which for a cached response is earlier than now.
    forecast_retrieved_at: str = ""
    missing_dates: list[str] = Field(default_factory=list)
    location: dict[str, Any] = Field(default_factory=dict)
    # Past averages for dates beyond the forecast horizon. Never a forecast.
    climate_estimate: dict[str, Any] | None = None
    attribution: list[dict[str, str]] = Field(default_factory=list)
    summary: str = ""


class BudgetResult(BaseModel):
    """Structured output for the Budget Agent."""

    estimated_flight_cost: str = "Approximate"
    estimated_accommodation_cost: str = "Approximate"
    transportation: str = "Approximate"
    food: str = "Approximate"
    activities: str = "Approximate"
    total_estimated_cost: str = "Approximate"
    currency: str = "USD"
    budget_feasibility: str = ""
    limitations: list[str] = Field(default_factory=list)
    summary: str = ""


class ItineraryDay(BaseModel):
    """Single day in a structured travel itinerary."""

    day: int = Field(ge=1)
    date: str | None = None
    activities: list[str] = Field(default_factory=list)
    location: str = ""
    transportation_suggestions: str = ""
    estimated_cost: str = ""
    relevant_sources: list[str] = Field(default_factory=list)


class ItineraryResult(BaseModel):
    """Structured output for the Itinerary Agent."""

    days: list[ItineraryDay] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    summary: str = ""
