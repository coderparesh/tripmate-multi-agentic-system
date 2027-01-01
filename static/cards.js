// Result cards and search forms for flights, flight status, hotels and weather.
// Provider text is only ever set with textContent, and links must be https.

const SOURCE_LABELS = {
  LIVE_API: "Returned by a provider API at the time shown. Confirm before booking.",
  VERIFIED_API: "Availability confirmed by a provider API.",
  WEB_SEARCH: "Found by web search. Prices and availability were not checked.",
  SANDBOX: "Test sample from a provider. Not real availability.",
  TEST_DATA: "Made-up data for testing only.",
  ESTIMATE: "An estimate or historical average, not a quote or a forecast.",
  UNAVAILABLE: "No trustworthy data. Nothing has been filled in.",
  ERROR: "The provider request failed."
};

const OUTCOME_TITLES = {
  missing_credentials: "Missing API credentials",
  quota_exhausted: "Quota exhausted",
  restricted: "Not included in the provider plan",
  timeout: "Provider timed out",
  api_error: "API error",
  malformed_response: "API error",
  no_match: "No results",
  no_results: "No results",
  sandbox_only: "Only sandbox access is configured"
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function safeLink(url, text) {
  if (!String(url || "").startsWith("https://")) return null;
  const link = el("a", "card-link", text);
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function sourceBadge(label) {
  const known = SOURCE_LABELS[label] ? label : "UNAVAILABLE";
  const badge = el("span", `source-badge source-${known}`, known);
  badge.title = SOURCE_LABELS[known];
  return badge;
}

function formatWhen(value) {
  const parsed = new Date(value);
  return value && !Number.isNaN(parsed.getTime()) ? parsed.toLocaleString() : "not recorded";
}

function stateBox(title, message) {
  const box = el("div", "state-box");
  box.append(el("strong", "", title), el("p", "", message));
  return box;
}

// rows: [label, value]. Missing values are shown as missing, never filled in.
function dataCard(title, label, rows, { provider, retrievedAt } = {}) {
  const card = el("article", "data-card");
  const head = el("div", "data-card-head");
  head.append(el("h4", "", title), sourceBadge(label));
  const list = el("dl", "data-list");
  rows.forEach(([name, value]) => {
    const missing = value === undefined || value === null || value === "";
    list.append(el("dt", "", name), el("dd", missing ? "muted-text" : "", missing ? "Not provided" : value));
  });
  card.append(head, list);
  if (provider || retrievedAt) {
    card.append(el("p", "card-meta", `Provider: ${provider || "none"} · Retrieved: ${formatWhen(retrievedAt)}`));
  }
  return card;
}

function cardGrid(cards) {
  const grid = el("div", "card-grid");
  grid.append(...cards);
  return grid;
}

// --- Flights ----------------------------------------------------------------

function flightOfferCard(offer, label) {
  const price = offer.price && offer.currency ? `${offer.currency} ${offer.price}` : "";
  const card = dataCard(
    [offer.airline, offer.flight_number].filter(Boolean).join(" "),
    label,
    [
      ["Departs", [offer.departure_airport, offer.departure_time].filter(Boolean).join(" · ")],
      ["Arrives", [offer.arrival_airport, offer.arrival_time].filter(Boolean).join(" · ")],
      ["Duration", offer.duration_minutes ? `${Math.floor(offer.duration_minutes / 60)}h ${offer.duration_minutes % 60}m` : ""],
      ["Stops", offer.stops],
      ["Price", price]
    ],
    { provider: offer.provider, retrievedAt: offer.retrieved_at }
  );
  const link = safeLink(offer.source_url, "View source");
  if (link) card.append(link);
  return card;
}

function renderFlightSearch(container, data) {
  container.replaceChildren();
  if (data.offers?.length) {
    container.append(cardGrid(data.offers.map((offer) => flightOfferCard(offer, data.data_label))));
  } else {
    const box = stateBox(data.provider ? "Provider unavailable" : "No fare provider configured", data.message);
    box.prepend(sourceBadge("UNAVAILABLE"));
    container.append(box);
  }
  (data.notes || []).forEach((note) => container.append(el("p", "card-meta", note)));
  const link = safeLink(data.google_flights_url, "External search: open on Google Flights (not verified by TripMate)");
  if (link) container.append(link);
}

function statusTime(value) {
  return value ? `${value} (as reported)` : "";
}

function renderFlightStatus(container, data) {
  container.replaceChildren();
  if (!data.records?.length) {
    const box = stateBox(OUTCOME_TITLES[data.outcome] || "No results", data.message);
    box.prepend(sourceBadge(data.data_label));
    container.append(box);
    return;
  }
  const cards = data.records.map((r) => dataCard(
    [r.airline, r.flight_number, r.flight_date].filter(Boolean).join(" · "),
    data.data_label,
    [
      ["Status", r.status],
      ["From", [r.departure_airport, r.departure_iata && `(${r.departure_iata})`].filter(Boolean).join(" ")],
      ["Scheduled departure", statusTime(r.scheduled_departure)],
      ["Estimated departure", statusTime(r.estimated_departure)],
      ["Actual departure", statusTime(r.actual_departure)],
      ["To", [r.arrival_airport, r.arrival_iata && `(${r.arrival_iata})`].filter(Boolean).join(" ")],
      ["Scheduled arrival", statusTime(r.scheduled_arrival)],
      ["Estimated arrival", statusTime(r.estimated_arrival)],
      ["Actual arrival", statusTime(r.actual_arrival)]
    ],
    { provider: data.provider, retrievedAt: data.retrieved_at }
  ));
  container.append(cardGrid(cards));
  container.append(el("p", "card-meta",
    "Times are shown as Aviationstack sends them. Their time zone is not verified. This is not fare or seat information."));
}

// --- Hotels -----------------------------------------------------------------

function hotelCard(hotel) {
  const sample = hotel.data_label === "SANDBOX";
  const priced = hotel.currency && (hotel.nightly_price || hotel.total_price);
  const price = priced
    ? [hotel.nightly_price && `${hotel.currency} ${hotel.nightly_price} per night`,
       hotel.total_price && `${hotel.currency} ${hotel.total_price} total`].filter(Boolean).join(", ")
    : "";
  const card = dataCard(
    hotel.hotel_name,
    hotel.data_label,
    [
      ["Location", [hotel.address, hotel.location].filter(Boolean)[0]],
      ["Rating", hotel.rating],
      [sample ? "Sample price" : "Price", price],
      ["Rooms", hotel.room_details],
      ["Availability", "Not verified"]
    ],
    { provider: hotel.provider, retrievedAt: hotel.retrieved_at }
  );
  // Sandbox images and links are fixtures, so they are not shown.
  if (!sample) {
    if (String(hotel.image_url || "").startsWith("https://")) {
      const image = el("img", "card-image");
      image.src = hotel.image_url;
      image.alt = hotel.hotel_name;
      image.referrerPolicy = "no-referrer";
      image.loading = "lazy";
      image.onerror = () => image.remove();
      card.prepend(image);
    }
    const link = safeLink(hotel.source_url, "View source");
    if (link) card.append(link);
  }
  return card;
}

function renderHotels(container, data) {
  container.replaceChildren();
  const provider = data.provider_status;
  if (provider && provider.outcome !== "found") {
    const title = OUTCOME_TITLES[provider.outcome] || "Provider unavailable";
    container.append(el("p", "card-meta", `StayingAPI: ${title}. ${provider.message}`));
  }
  (data.messages || []).forEach((message) => container.append(el("p", "card-meta", message)));

  if (data.hotels?.length) {
    container.append(cardGrid(data.hotels.map(hotelCard)));
  } else {
    const box = stateBox(data.failed ? "Provider unavailable" : "No hotels to list",
      "No hotel details could be confirmed. Use the pages below or the external search.");
    box.prepend(sourceBadge("UNAVAILABLE"));
    container.append(box);
  }

  if (data.guides?.length) {
    const list = el("ul", "guide-list");
    data.guides.forEach((guide) => {
      const link = safeLink(guide.url, guide.title);
      if (!link) return;
      const item = el("li");
      item.append(link);
      list.append(item);
    });
    container.append(el("h4", "", "Pages to compare (web search)"), list);
  }
  if (data.sandbox_samples?.length) {
    container.append(
      el("h4", "", "Sandbox samples: not hotels at your destination"),
      cardGrid(data.sandbox_samples.map(hotelCard))
    );
  }
  const link = safeLink(data.google_hotels_url,
    "External search: open on Google Hotels (not verified by TripMate, not a booking)");
  if (link) container.append(link);
}

// --- Weather ----------------------------------------------------------------

function renderWeather(container, weather) {
  container.replaceChildren();
  if (!weather.search_status || weather.search_status === "unavailable") {
    const box = stateBox("Weather unavailable", "No weather provider returned data.");
    box.prepend(sourceBadge("UNAVAILABLE"));
    container.append(box);
    return;
  }
  const temperature = (value) => (value === undefined || value === null ? "" : `${Math.round(value)} °C`);
  const current = weather.current_conditions || {};
  const cards = [];
  if (current.temperature_c !== undefined) {
    cards.push(dataCard("Now (not the trip dates)", "LIVE_API",
      [["Temperature", temperature(current.temperature_c)], ["Conditions", current.condition]],
      { provider: weather.current_provider, retrievedAt: current.timestamp }));
  }
  (weather.forecast || []).forEach((day) => {
    const rain = day.precipitation_probability;
    cards.push(dataCard(`Forecast · ${day.date}`, "LIVE_API",
      [["Conditions", day.condition],
       ["Low / high", `${temperature(day.temp_min_c)} / ${temperature(day.temp_max_c)}`],
       ["Rain probability", rain === null || rain === undefined ? "" : `${rain}%`]],
      { provider: weather.forecast_provider, retrievedAt: weather.forecast_retrieved_at }));
  });
  const climate = weather.climate_estimate;
  if (climate) {
    cards.push(dataCard(`Historical average, not a forecast · ${climate.start_date} to ${climate.end_date}`, "ESTIMATE",
      [["Typical low / high", `${temperature(climate.mean_min_c)} / ${temperature(climate.mean_max_c)}`],
       ["Days with rain", climate.rainy_day_share === undefined ? "" : `about ${Math.round(climate.rainy_day_share * 100)}%`],
       ["Years used", climate.years?.length ? `${Math.min(...climate.years)}-${Math.max(...climate.years)}` : ""]],
      { provider: "Open-Meteo", retrievedAt: climate.timestamp }));
  }
  container.append(cardGrid(cards));
  const missing = weather.missing_dates || [];
  if (missing.length) {
    container.append(el("p", "card-meta",
      `No forecast for ${missing.length} day(s), ${missing[0]} to ${missing[missing.length - 1]}.`));
  }
  (weather.attribution || []).forEach((item) => {
    const link = safeLink(item.url, item.text);
    if (link) container.append(link);
  });
}

// --- Plan results -----------------------------------------------------------

function renderTripData(data) {
  const section = document.getElementById("tripDataSection");
  const body = document.getElementById("tripData");
  body.replaceChildren();
  const outputs = data.agent_outputs || {};
  const block = (title) => {
    const wrapper = el("div", "data-block");
    const content = el("div");
    wrapper.append(el("h3", "", title), content);
    body.append(wrapper);
    return content;
  };

  const flight = outputs.flight_agent;
  if (flight?.flight_status) {
    renderFlightStatus(block("Flight status"), flight.flight_status);
  }
  if (flight && flight.search_status !== "flight_status") {
    renderFlightSearch(block("Flights"), {
      offers: [],
      message: "No live fares or schedules were retrieved. The flight notes are general AI guidance.",
      google_flights_url: flight.google_flights_url
    });
  }
  const hotel = outputs.hotel_agent;
  if (hotel) {
    renderHotels(block("Hotels"), {
      hotels: hotel.hotels,
      guides: hotel.guides,
      messages: hotel.limitations,
      failed: hotel.search_status === "unavailable",
      google_hotels_url: hotel.google_hotels_url
    });
  }
  if (outputs.weather_agent) {
    renderWeather(block("Weather"), outputs.weather_agent);
  }
  if (outputs.budget_agent) {
    const budget = block("Budget");
    budget.append(sourceBadge("ESTIMATE"),
      el("p", "card-meta", "The budget analysis is written by AI. Its costs are estimates, not quotes."));
  }
  section.classList.toggle("hidden", body.children.length === 0);
}

// --- Search forms -----------------------------------------------------------

async function runSearch(form, url, render) {
  const output = form.parentElement.querySelector(".search-output");
  const button = form.querySelector("button[type=submit]");
  const payload = {};
  new FormData(form).forEach((value, key) => {
    const text = String(value).trim();
    if (text) payload[key] = form.elements[key].type === "number" ? Number(text) : text;
  });
  button.disabled = true;
  output.replaceChildren(el("p", "loading-text", "Searching…"));
  try {
    const response = await apiFetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) {
      const title = response.status === 429 ? "Quota exhausted"
        : response.status === 400 ? "Check your details" : "API error";
      output.replaceChildren(stateBox(title, data.error || "The request failed."));
      return;
    }
    render(output, data);
  } catch {
    output.replaceChildren(stateBox("API error", "The server could not be reached."));
  } finally {
    button.disabled = false;
  }
}

function setUpSearchForms() {
  const today = new Date().toLocaleDateString("en-CA"); // YYYY-MM-DD in local time
  document.querySelectorAll("#searchSection input[data-future]").forEach((input) => { input.min = today; });

  const flightForm = document.getElementById("flightSearchForm");
  const returnDate = flightForm.elements.return_date;
  const tripType = flightForm.elements.trip_type;
  tripType.addEventListener("change", () => {
    returnDate.disabled = tripType.value === "one_way";
    if (returnDate.disabled) returnDate.value = "";
  });

  [["flightSearchForm", "/api/flights/search", renderFlightSearch],
   ["flightStatusForm", "/api/flights/status", renderFlightStatus],
   ["hotelSearchForm", "/api/hotels/search", renderHotels]].forEach(([id, url, render]) => {
    const form = document.getElementById(id);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      runSearch(form, url, render);
    });
  });
}

function setUpLegend() {
  const list = document.getElementById("sourceLegend");
  Object.entries(SOURCE_LABELS).forEach(([label, meaning]) => {
    const item = el("li");
    item.append(sourceBadge(label), el("span", "", ` ${meaning}`));
    list.append(item);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  setUpSearchForms();
  setUpLegend();
});
