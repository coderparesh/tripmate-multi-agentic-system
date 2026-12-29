let currentThreadId = localStorage.getItem("travel_thread_id") || null;
let latestAnswerMarkdown = "";
let waitingForApproval = false;

const AGENT_LABELS = {
  input_guardrail: "🛡️ Guardrail",
  supervisor: "🧭 Supervisor",
  flight_agent: "✈️ Flight Agent",
  hotel_agent: "🏨 Hotel Agent",
  weather_agent: "🌦️ Weather Agent",
  budget_agent: "💰 Budget Agent",
  itinerary_agent: "🗓️ Itinerary Agent",
  final_agent: "✅ Final Agent"
};

const ALL_AGENTS = [
  "input_guardrail",
  "supervisor",
  "flight_agent",
  "hotel_agent",
  "weather_agent",
  "budget_agent",
  "itinerary_agent",
  "final_agent"
];

const STATUS_LABELS = {
  pending: "Pending",
  running: "Running",
  completed: "Completed",
  failed: "Failed",
  skipped: "Skipped"
};

function setPrompt(text) {
  document.getElementById("userInput").value = text;
}

function setLoading(isLoading, mode = "draft") {
  const sendBtn = document.getElementById("sendBtn");
  const btnText = document.getElementById("btnText");
  const btnLoader = document.getElementById("btnLoader");
  const approveBtn = document.getElementById("approveBtn");
  const reviseBtn = document.getElementById("reviseBtn");

  sendBtn.disabled = isLoading;
  approveBtn.disabled = isLoading;
  reviseBtn.disabled = isLoading;

  if (isLoading && mode === "draft") {
    btnText.classList.add("hidden");
    btnLoader.classList.remove("hidden");
  } else {
    btnText.classList.remove("hidden");
    btnLoader.classList.add("hidden");
  }
}

function showError(message) {
  const errorBox = document.getElementById("errorBox");
  errorBox.textContent = message;
  errorBox.classList.remove("hidden");
  errorBox.scrollIntoView({ behavior: "smooth", block: "center" });
}

function hideError() {
  const errorBox = document.getElementById("errorBox");
  errorBox.classList.add("hidden");
  errorBox.textContent = "";
}

function renderMarkdown(element, markdown) {
  if (typeof marked !== "undefined") {
    const rawHtml = marked.parse(markdown || "");
    if (typeof DOMPurify !== "undefined") {
      element.innerHTML = DOMPurify.sanitize(rawHtml);
    } else {
      element.textContent = markdown || "";
    }
  } else {
    element.textContent = markdown || "";
  }
}

function startNewConversation() {
  hideError();
  hideApproval();
  currentThreadId = null;
  latestAnswerMarkdown = "";
  localStorage.removeItem("travel_thread_id");
  document.getElementById("userInput").value = "";
  document.getElementById("workflowSection").classList.add("hidden");
  document.getElementById("resultSection").classList.add("hidden");
  document.getElementById("agentDetails").classList.add("hidden");
  document.getElementById("agentDetails").innerHTML = "";
}

function renderPendingWorkflow() {
  const section = document.getElementById("workflowSection");
  const reasoning = document.getElementById("supervisorReasoning");
  const chips = document.getElementById("agentChips");
  const guardrailBadge = document.getElementById("guardrailBadge");

  reasoning.textContent = "Running guardrail, supervisor, and parallel specialist agents...";
  guardrailBadge.textContent = "Validating...";
  guardrailBadge.classList.remove("blocked");
  chips.innerHTML = "";

  ALL_AGENTS.forEach((agent) => {
    const chip = document.createElement("span");
    chip.className = "agent-chip status-running";
    chip.textContent = `${AGENT_LABELS[agent] || agent}: Running`;
    chips.appendChild(chip);
  });

  section.classList.remove("hidden");
}

function showFailedWorkflow() {
  document.getElementById("supervisorReasoning").textContent =
    "The workflow stopped before a draft was ready.";
  document.getElementById("guardrailBadge").textContent = "Not completed";
  document.getElementById("agentChips").innerHTML = "";
}

function showWorkflow(data) {
  const section = document.getElementById("workflowSection");
  const reasoning = document.getElementById("supervisorReasoning");
  const chips = document.getElementById("agentChips");
  const guardrailBadge = document.getElementById("guardrailBadge");
  const detailsContainer = document.getElementById("agentDetails");

  reasoning.textContent = data.supervisor_reasoning || "Supervisor routing completed.";
  chips.innerHTML = "";

  const statuses = data.agent_execution_status || {};
  const selected = new Set(data.selected_agents || []);

  ALL_AGENTS.forEach((agent) => {
    let status = statuses[agent];
    if (!status) {
      if (data.guardrail_allowed === false) {
        status = agent === "input_guardrail" ? "completed" : "skipped";
      } else if (["input_guardrail", "supervisor"].includes(agent)) {
        status = "completed";
      } else if (agent === "final_agent") {
        status = data.requires_approval ? "pending" : "completed";
      } else {
        status = selected.has(agent) ? "pending" : "skipped";
      }
    }

    const chip = document.createElement("span");
    chip.className = `agent-chip status-${status}`;
    chip.textContent = `${AGENT_LABELS[agent] || agent}: ${STATUS_LABELS[status] || status}`;
    chips.appendChild(chip);
  });

  if (data.guardrail_allowed === false) {
    guardrailBadge.textContent = "Guardrail blocked";
    guardrailBadge.classList.add("blocked");
  } else {
    guardrailBadge.textContent = "Guardrail passed";
    guardrailBadge.classList.remove("blocked");
  }

  // Render specialist output summaries safely
  detailsContainer.innerHTML = "";
  const outputs = data.agent_outputs || {};
  const specialistKeys = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent"];
  let hasDetails = false;

  specialistKeys.forEach((key) => {
    const out = outputs[key];
    if (!out) return;
    hasDetails = true;
    const card = document.createElement("details");
    card.className = "agent-detail-card";
    const summary = document.createElement("summary");
    let badgeLabel = "Estimated / Directory";
    if (out.search_status === "live" || out.search_status === "live_search") {
      badgeLabel = "Live";
    } else if (out.search_status === "unavailable") {
      badgeLabel = "Unavailable";
    }
    summary.textContent = `${AGENT_LABELS[key] || key} (${badgeLabel})`;
    card.appendChild(summary);

    const body = document.createElement("div");
    body.className = "agent-detail-body";
    const text = out.summary || JSON.stringify(out, null, 2);
    body.textContent = text;
    if (out.data_timestamp) {
      const ts = document.createElement("div");
      ts.className = "muted-text";
      ts.textContent = `Timestamp: ${out.data_timestamp} (${out.units || "metric"})`;
      card.appendChild(ts);
    }
    card.appendChild(body);
    detailsContainer.appendChild(card);
  });

  if (hasDetails) {
    detailsContainer.classList.remove("hidden");
  } else {
    detailsContainer.classList.add("hidden");
  }

  section.classList.remove("hidden");
}

function showResult(answer, threadId, isDraft = false) {
  latestAnswerMarkdown = answer || "";

  const resultSection = document.getElementById("resultSection");
  const resultBox = document.getElementById("resultBox");
  const threadInfo = document.getElementById("threadInfo");
  const resultTitle = document.getElementById("resultTitle");

  renderMarkdown(resultBox, latestAnswerMarkdown);
  threadInfo.textContent = `Thread ID: ${threadId}`;
  resultTitle.textContent = isDraft ? "Draft Travel Plan" : "Your Final AI Travel Plan";
  resultSection.classList.remove("hidden");

  resultSection.scrollIntoView({
    behavior: "smooth",
    block: "start"
  });
}

function showApproval(data) {
  waitingForApproval = true;
  const section = document.getElementById("approvalSection");
  const approvalRequest = document.getElementById("approvalRequest");
  const revisionBadge = document.getElementById("revisionBadge");
  const revisionHistory = document.getElementById("revisionHistory");

  const rev = data.revision_count || 0;
  const maxRev = data.max_revisions || 3;
  revisionBadge.textContent = `Revision ${rev} / ${maxRev}`;

  approvalRequest.textContent = data.approval_request ||
    "Approve the draft or provide feedback before the final plan is generated.";

  const drafts = data.itinerary_drafts || [];
  revisionHistory.innerHTML = "";
  if (drafts.length > 1) {
    const title = document.createElement("p");
    title.className = "muted-text";
    title.textContent = `Previous drafts (${drafts.length - 1}):`;
    revisionHistory.appendChild(title);
    drafts.slice(0, -1).forEach((item) => {
      const entry = document.createElement("div");
      entry.className = "revision-entry";
      entry.textContent = `Revision ${item.revision}: ${item.feedback_applied ? "Feedback: " + item.feedback_applied : "Initial draft"}`;
      revisionHistory.appendChild(entry);
    });
    revisionHistory.classList.remove("hidden");
  } else {
    revisionHistory.classList.add("hidden");
  }

  section.classList.remove("hidden");
}

async function loadHistory() {
  const list = document.getElementById("historyList");
  if (!list) return;
  try {
    const res = await fetch("/api/history");
    const data = await res.json();
    const items = data.history || [];
    list.innerHTML = "";
    if (!items.length) {
      const p = document.createElement("p");
      p.className = "muted-text";
      p.textContent = "No recent sessions yet.";
      list.appendChild(p);
      return;
    }
    items.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "history-item";
      const statusText = item.requires_approval ? "Awaiting Review" : "Completed";
      btn.textContent = `${(item.user_query || item.thread_id).slice(0, 70)} — [${statusText}]`;
      btn.onclick = () => loadThread(item.thread_id);
      list.appendChild(btn);
    });
  } catch {
    // Ignore history fetch errors silently
  }
}

async function restoreSession() {
  // A draft may still be waiting for review from before the page was reloaded.
  if (!currentThreadId) return;
  try {
    const res = await fetch(`/api/travel/${encodeURIComponent(currentThreadId)}`);
    if (res.ok) {
      await loadThread(currentThreadId);
    } else if (res.status === 404) {
      currentThreadId = null;
      localStorage.removeItem("travel_thread_id");
    }
  } catch {
    // The server is unreachable; keep the saved thread for the next load.
  }
}

async function loadThread(threadId) {
  hideError();
  try {
    const res = await fetch(`/api/travel/${encodeURIComponent(threadId)}`);
    const data = await res.json();
    if (!res.ok || !data.success) {
      throw new Error(data.error || "Could not load thread.");
    }
    currentThreadId = data.thread_id;
    localStorage.setItem("travel_thread_id", currentThreadId);
    showWorkflow(data);
    if (data.requires_approval) {
      showResult(data.itinerary || data.answer, data.thread_id, true);
      showApproval(data);
    } else {
      hideApproval();
      showResult(data.answer, data.thread_id, false);
    }
  } catch (err) {
    showError(err.message);
  }
}

function hideApproval() {
  waitingForApproval = false;
  document.getElementById("approvalSection").classList.add("hidden");
  document.getElementById("approvalFeedback").value = "";
}

async function sendMessage() {
  hideError();

  if (waitingForApproval) {
    showError("Please approve or revise the current draft before starting another plan.");
    return;
  }

  const input = document.getElementById("userInput");
  const message = input.value.trim();

  if (!message) {
    showError("Please enter your travel request first.");
    return;
  }

  setLoading(true, "draft");
  renderPendingWorkflow();

  try {
    const response = await fetch("/api/travel", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        message: message,
        thread_id: currentThreadId
      })
    });

    const data = await response.json();

    if (!response.ok || !data.success) {
      throw new Error(data.error || "Something went wrong.");
    }

    currentThreadId = data.thread_id;
    localStorage.setItem("travel_thread_id", currentThreadId);

    showWorkflow(data);

    if (data.requires_approval) {
      showResult(data.itinerary || data.answer, data.thread_id, true);
      showApproval(data);
    } else {
      hideApproval();
      showResult(data.answer, data.thread_id, false);
    }
    loadHistory();
  } catch (error) {
    showFailedWorkflow();
    showError(error.message);
  } finally {
    setLoading(false, "draft");
  }
}

async function submitApproval(approved) {
  hideError();

  if (!currentThreadId || !waitingForApproval) {
    showError("There is no draft waiting for approval.");
    return;
  }

  const feedbackInput = document.getElementById("approvalFeedback");
  const feedback = feedbackInput.value.trim();

  if (!approved && !feedback) {
    showError("Please enter revision feedback before requesting changes.");
    feedbackInput.focus();
    return;
  }

  setLoading(true, "approval");

  try {
    const response = await fetch("/api/travel/approve", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        thread_id: currentThreadId,
        approved: approved,
        feedback: feedback
      })
    });

    const data = await response.json();

    if (!response.ok || !data.success) {
      throw new Error(data.error || "Could not resume the travel workflow.");
    }

    showWorkflow(data);
    if (data.requires_approval) {
      document.getElementById("approvalFeedback").value = "";
      showResult(data.itinerary || data.answer, data.thread_id, true);
      showApproval(data);
    } else {
      hideApproval();
      showResult(data.answer, data.thread_id, false);
    }
    loadHistory();
  } catch (error) {
    showError(error.message);
  } finally {
    setLoading(false, "approval");
  }
}

function copyResult() {
  const resultBox = document.getElementById("resultBox");
  const text = resultBox.innerText;

  if (!text) {
    return;
  }

  navigator.clipboard.writeText(text)
    .then(() => {
      const copyBtn = document.querySelector(".copy-btn");
      const oldText = copyBtn.textContent;
      copyBtn.textContent = "Copied!";

      setTimeout(() => {
        copyBtn.textContent = oldText;
      }, 1400);
    })
    .catch(() => {
      showError("Could not copy result.");
    });
}

function downloadPDF() {
  const pdfContent = document.getElementById("pdfContent");

  if (!latestAnswerMarkdown || !pdfContent) {
    showError("No travel plan available to download.");
    return;
  }

  const downloadBtn = document.querySelector(".download-btn");
  const oldText = downloadBtn.textContent;
  downloadBtn.textContent = "Preparing PDF...";
  downloadBtn.disabled = true;

  const options = {
    margin: 0.5,
    filename: "ai-travel-plan.pdf",
    image: {
      type: "jpeg",
      quality: 0.98
    },
    html2canvas: {
      scale: 2,
      useCORS: true,
      backgroundColor: "#ffffff"
    },
    jsPDF: {
      unit: "in",
      format: "a4",
      orientation: "portrait"
    },
    pagebreak: {
      mode: ["avoid-all", "css", "legacy"]
    }
  };

  html2pdf()
    .set(options)
    .from(pdfContent)
    .save()
    .then(() => {
      downloadBtn.textContent = oldText;
      downloadBtn.disabled = false;
    })
    .catch(() => {
      downloadBtn.textContent = oldText;
      downloadBtn.disabled = false;
      showError("Could not download PDF.");
    });
}

document.addEventListener("keydown", function(event) {
  if (event.ctrlKey && event.key === "Enter") {
    sendMessage();
  }
});

document.addEventListener("DOMContentLoaded", function() {
  loadHistory();
  restoreSession();
});
