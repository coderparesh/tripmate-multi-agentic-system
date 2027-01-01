# TripMate AI — Master Project Instructions for Claude Code

## 1. Project Objective

Enhance the existing TripMate AI multi-agent travel planning application.

This is an enhancement project, NOT a complete rewrite.

The project improvements include:

1. Missing travel information clarification.
2. Weather intelligence and persistent caching.
3. Flight search and flight status integration.
4. Hotel search and availability discovery.
5. User authentication and session privacy.
6. Frontend integration, testing and documentation.

The objective is to improve the application's reliability, accuracy, security and usability while preserving its existing architecture and working functionality.

---

## 2. Strict Budget

The total development, testing and deployment budget must remain ₹0.

Rules:

- Use free APIs, genuinely free tiers and open-source libraries.
- Do not activate paid subscriptions or billing.
- Do not introduce pay-as-you-go services.
- Do not introduce paid infrastructure.
- Respect provider quotas and usage restrictions.
- Prefer existing dependencies and infrastructure.
- Do not assume a free trial is a permanent free tier.
- If a genuinely free production API is unavailable, implement a transparent fallback.
- Never fabricate prices, availability or provider responses.

Any external provider must be evaluated before integration.

---

## 3. Existing Architecture Preservation

Preserve the existing architecture wherever possible, including:

- Supervisor Agent.
- Flight Agent.
- Hotel Agent.
- Weather Agent.
- Budget Agent.
- Itinerary Agent.
- Final Response Agent, if present.
- Input Guardrails.
- LangGraph workflow.
- Shared TravelState and reducers.
- Parallel agent execution using LangGraph Send, if present.
- Existing MCP integrations.
- Existing HTTP client.
- PostgreSQL database and checkpointing.
- Existing Human-in-the-Loop approval and revision workflow.
- FastAPI backend.
- Existing frontend.
- PDF export functionality.

Do not replace the existing LangGraph architecture with a sequential workflow.

Do not unnecessarily rewrite existing agents.

Do not introduce duplicate implementations of existing functionality.

Do not introduce another caching mechanism.

Preserve existing database access patterns and HTTP client implementation.

---

## 4. Improvement Requirements

### Improvement 1: Missing Information Clarification

- Make the Supervisor identify essential missing travel details.
- Generate structured clarification questions.
- Display questions in the frontend.
- Collect natural-language user answers.
- Resume the existing workflow.
- Preserve completed agent results.
- Avoid unnecessarily rerunning completed agents.
- Distinguish clarification interrupts from itinerary approval interrupts.
- Resolve relative dates using the current date.
- Ask only essential questions.

### Improvement 2: Weather Intelligence and Persistent Cache

- Improve weather forecasts using Open-Meteo where suitable.
- Preserve the existing OpenWeather integration where appropriate.
- Reuse existing geocoding and coordinates.
- Support travel-date-aware forecasts within actual forecast coverage.
- Clearly distinguish actual forecasts from historical climate averages.
- Do not present historical averages as live forecasts.
- Implement persistent PostgreSQL weather caching.
- Use appropriate cache expiration.
- Support cache hit and cache miss handling.
- Do not introduce Redis or additional caching infrastructure.
- Provide provider attribution where required.

Investigate the existing weather MCP server lifecycle and avoid relying on in-memory caching if the process restarts between requests.

### Improvement 3: Flight Search and Flight Status

Implement a reliable flight search and tracking capability.

#### A. Flight search

- Validate origin and destination.
- Validate departure and return dates.
- Support one-way and round-trip searches.
- Reuse the existing Flight Agent.
- Introduce a provider abstraction only if necessary.
- Reuse the existing HTTP client.
- Normalize provider responses.
- Handle timeouts, quota exhaustion and provider errors.
- Provide Google Flights as an external search fallback.

#### B. Google Flights

- Generate external search URLs using origin, destination and travel dates.
- Redirect users to Google Flights when verified live inventory is unavailable.
- Clearly identify this as an external search.
- Do not claim Google Flights provides live fares inside TripMate.

#### C. Aviationstack

- Preserve existing Aviationstack integration.
- Evaluate flight status retrieval using its accessible endpoints.
- Store the API key securely in environment variables.
- Respect request quotas and subscription restrictions.
- Respect personal/non-commercial usage terms.
- Do not assume airport or airline directory endpoints are accessible.
- Do not represent flight status information as ticket pricing or inventory.

Previous requests for `list_airports` and `list_airlines` returned `function_access_restricted` under the existing account. Verify current access before depending on those functions.

#### D. Skyscanner

- Investigate API eligibility and access requirements.
- Do not depend on approval.
- Do not build core functionality around an unapproved API.

Do not use the discontinued Amadeus Self-Service API.

#### E. Flight data transparency

Use these labels consistently:

- LIVE_API
- TEST_DATA
- ESTIMATE
- UNAVAILABLE

Never fabricate flight fares, schedules or provider responses.

Use deterministic mock data only for development and testing, clearly identified as TEST_DATA.

### Improvement 4: Hotel Search and Availability

Improve the existing Hotel Agent and hotel search functionality.

#### A. Search inputs

Support:

- Destination.
- Check-in date.
- Check-out date.
- Number of guests.
- Number of rooms, if supported.
- Optional budget.
- Optional preferences.

#### B. Existing search integration

- Preserve existing Tavily-based hotel search where appropriate.
- Improve search queries using travel dates, destination, guest count and preferences.
- Deduplicate results.
- Filter irrelevant results.
- Extract structured hotel information.
- Preserve source URLs.

#### C. StayingAPI

Evaluate StayingAPI before integration.

Verify:

- Free credits and usage limits.
- Sandbox versus production access.
- Live inventory availability.
- Search and availability endpoints.
- Authentication requirements.
- Pricing and currency fields.
- Provider terms and commercial usage restrictions.

Use the existing HTTP client.

Do not assume sandbox results represent real hotel availability.

#### D. Google Hotels fallback

- Provide an external Google Hotels search link.
- Include destination and dates where supported.
- Clearly identify the link as an external search.
- Do not claim that external search results are verified reservations.

#### E. Hotel data transparency

Use:

- LIVE_API
- SANDBOX
- WEB_SEARCH
- ESTIMATE
- VERIFIED_API
- UNAVAILABLE

Never fabricate:

- Hotel prices.
- Room availability.
- Ratings.
- Discounts.
- Hotel addresses.

Only display information supported by the provider or source.

### Improvement 5: User Authentication and Session Privacy

- Introduce user registration and login.
- Use secure password hashing.
- Implement secure authentication and session handling.
- Store user and session ownership information in PostgreSQL.
- Enforce ownership on backend endpoints.
- Ensure users can access only their own conversations and travel sessions.
- Never trust frontend-supplied user IDs or thread IDs.
- Keep application tables separate from LangGraph checkpoint tables.
- Store secrets in environment variables.
- Protect existing conversation history from cross-user access.

Do not introduce paid authentication services.

### Improvement 6: Frontend, Integration and Regression Testing

#### Frontend

- Preserve the existing frontend design and structure.
- Reuse existing HTML, CSS and JavaScript.
- Add flight search results.
- Add flight status display.
- Add hotel result cards.
- Display provider information.
- Display currency and retrieval timestamps.
- Display appropriate data-source labels.
- Add external Google Flights and Google Hotels links.
- Add loading, error and empty-result states.
- Ensure responsive desktop and mobile layouts.

Do not introduce another frontend framework.

#### Integration and regression testing

- Test all six improvements.
- Test LangGraph routing.
- Test parallel agent execution.
- Test clarification workflow.
- Test Human-in-the-Loop approval and revision.
- Test persistent PostgreSQL weather caching.
- Test flight provider failures and fallbacks.
- Test hotel provider failures and fallbacks.
- Test user session isolation.
- Test frontend-to-backend integration.
- Test PDF export.
- Preserve existing functionality.

---

## 5. Coding Rules

- Inspect existing code before editing.
- Reuse existing functions and modules wherever practical.
- Avoid unnecessary abstractions.
- Avoid duplicate implementations.
- Follow existing project naming and formatting conventions.
- Use Pydantic models for structured data where appropriate.
- Use the existing HTTP client.
- Use existing PostgreSQL infrastructure.
- Handle API failures, timeouts and invalid responses.
- Add meaningful logging.
- Never hardcode API keys, passwords or secrets.
- Do not expose secrets in frontend code or logs.
- Do not fabricate test results or performance metrics.
- Do not claim an API is live unless actual live access is verified.

---

## 6. File Modification Rules

Before modifying any files:

1. Identify relevant existing files.
2. Explain what needs to change.
3. Explain why each modification is necessary.
4. Identify possible impacts on other components.
5. Identify reusable existing functionality.
6. Identify any new dependency and justify why it is necessary.

Do not modify unrelated files.

Do not delete existing functionality.

Do not overwrite user changes without checking them first.

Do not perform destructive Git operations.

Do not create duplicate agents, HTTP clients, database connections or caching systems.

---

## 7. Testing Rules

- Run relevant existing tests before and after changes.
- Preserve existing tests.
- Add tests for new functionality.
- Test actual API responses only when credentials and access are available.
- Use mocks for deterministic offline tests.
- Clearly distinguish mocked tests from live provider tests.
- Test API timeout and quota exhaustion.
- Test missing credentials.
- Test invalid responses.
- Test external fallback URL generation.
- Test that no fabricated prices or availability are displayed.
- Fix regressions before proceeding.
- Report actual test results.
- Never claim a feature works without testing it.

---

## 8. Implementation Workflow

Implement the improvements in the following order.

### Phase 0: Repository Audit and Baseline

- Inspect the entire relevant project structure.
- Identify existing agents and integrations.
- Identify existing HTTP client and PostgreSQL architecture.
- Identify existing frontend components.
- Identify current tests and baseline results.
- Prepare an architecture and file-change report.

No file modifications without approval.

### Phase 1: Supervisor Clarification Workflow

- Implement structured clarification questions.
- Display questions in the frontend.
- Collect answers.
- Resume the LangGraph workflow.
- Preserve existing state.
- Resolve relative dates.
- Test clarification and approval interrupts separately.

### Phase 2: Weather Intelligence and Persistent Caching

- Improve travel-date weather support.
- Evaluate Open-Meteo.
- Fix actual forecast coverage issues.
- Implement PostgreSQL persistent caching.
- Test cache expiration and provider failure.

### Phase 3: Flight Search and Flight Status

Subphase 3A:
- Flight search validation.
- Provider abstraction.
- Live provider feasibility.
- Google Flights fallback.
- Response normalization.

Subphase 3B:
- Aviationstack flight status.
- Secure configuration.
- Quota and subscription handling.

Test each subphase independently.

### Phase 4: Hotel Search and Availability

Subphase 4A:
- Improve existing hotel search.
- Add structured extraction.
- Add deduplication and filtering.

Subphase 4B:
- Evaluate and integrate StayingAPI if genuinely usable.
- Identify sandbox and live results.
- Add Google Hotels fallback.

Test each subphase independently.

### Phase 5: User Authentication and Session Privacy

- Implement secure registration and login.
- Implement PostgreSQL ownership.
- Protect backend endpoints.
- Test session isolation.
- Protect existing conversation history.

### Phase 6: Frontend Integration, Regression Testing and Documentation

- Integrate flight and hotel search results into the existing frontend.
- Add external search links.
- Add source and retrieval-time indicators.
- Test all existing and new functionality.
- Run complete regression tests.
- Update project documentation.
- Report all remaining limitations.

Do not begin a subsequent phase until the current phase has been reviewed and its tests have passed, or its remaining issues have been explicitly documented and approved.

---

## 9. Communication and Approval

For every phase, provide:

- Files inspected.
- Files modified.
- Reason for each modification.
- Architecture impact.
- Dependencies introduced.
- Tests executed.
- Actual test results.
- Known limitations.
- Next recommended action.

Before each phase:

1. Explain the implementation approach.
2. List the exact files proposed for modification.
3. Explain the expected changes.
4. Wait for explicit approval.

After implementation:

1. Report actual modified files.
2. Explain what was implemented.
3. Report tests and actual results.
4. Identify incomplete work.
5. Wait for approval before starting the next phase.

If an architectural decision is unclear, ask before implementing it.

**The existing architecture, zero-cost requirement, data accuracy and preservation of working functionality take priority over introducing new technologies or unnecessary complexity.**