"use strict";

(() => {
  const statusPill = document.getElementById("global-status-pill");
  const resumeBtn = document.getElementById("resume-btn");
  const stopBtn = document.getElementById("stop-btn");

  const newRunForm = document.getElementById("new-run-form");
  const runTitleInput = document.getElementById("run-title");
  const runSpecInput = document.getElementById("run-spec");
  const formError = document.getElementById("form-error");

  const runsList = document.getElementById("runs-list");
  const runsEmpty = document.getElementById("runs-empty");

  const noSelection = document.getElementById("no-selection");
  const runDetail = document.getElementById("run-detail");
  const detailTitle = document.getElementById("detail-title");
  const detailId = document.getElementById("detail-id");
  const detailStatus = document.getElementById("detail-status");
  const detailSpec = document.getElementById("detail-spec");
  const selftestBtn = document.getElementById("selftest-btn");
  const verifyBtn = document.getElementById("verify-btn");
  const verifyResult = document.getElementById("verify-result");
  const actionError = document.getElementById("action-error");

  const sseIndicator = document.getElementById("sse-indicator");
  const eventStream = document.getElementById("event-stream");

  let stopActive = false;
  let selectedRunId = null;
  let selectedRun = null;
  let eventSource = null;
  let seenSeqs = new Set();

  function showError(el, message) {
    if (!message) {
      el.textContent = "";
      el.classList.add("hidden");
      return;
    }
    el.textContent = message;
    el.classList.remove("hidden");
  }

  function extractErrorMessage(payload, fallback) {
    if (!payload) {
      return fallback;
    }
    if (typeof payload.detail === "string") {
      return payload.detail;
    }
    if (Array.isArray(payload.detail) && payload.detail.length > 0) {
      return payload.detail
        .map((item) => {
          const loc = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : "";
          return loc ? `${loc}: ${item.msg}` : item.msg;
        })
        .join("; ");
    }
    return fallback;
  }

  function formatTimeHMS(isoTs) {
    const d = new Date(isoTs);
    if (Number.isNaN(d.getTime())) {
      return typeof isoTs === "string" && isoTs.length >= 19 ? isoTs.slice(11, 19) : "--:--:--";
    }
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    return `${hh}:${mm}:${ss}`;
  }

  function formatCreatedTime(isoTs) {
    const d = new Date(isoTs);
    if (Number.isNaN(d.getTime())) {
      return isoTs || "";
    }
    return d.toLocaleString();
  }

  function applyStatusBadge(el, status) {
    el.textContent = status;
    el.className = `badge badge-${status}`;
  }

  function updateSelftestButtonState() {
    if (!selectedRun) {
      selftestBtn.disabled = true;
      return;
    }
    const allowedStatus =
      selectedRun.status === "created" ||
      selectedRun.status === "completed" ||
      selectedRun.status === "stopped";
    selftestBtn.disabled = stopActive || !allowedStatus;
  }

  function updateGlobalStatusUI(state) {
    stopActive = Boolean(state.stop_requested);
    if (stopActive) {
      const reason = state.reason ? `STOPPED (${state.reason})` : "STOPPED";
      statusPill.textContent = reason;
      statusPill.className = "status-pill status-stopped";
      resumeBtn.classList.remove("hidden");
    } else {
      statusPill.textContent = "READY";
      statusPill.className = "status-pill status-ready";
      resumeBtn.classList.add("hidden");
    }
    updateSelftestButtonState();
  }

  async function refreshGlobalStatus() {
    try {
      const resp = await fetch("/api/status");
      if (!resp.ok) {
        return;
      }
      const data = await resp.json();
      updateGlobalStatusUI(data);
    } catch (_err) {
      // Ignore transient polling failures
    }
  }

  function renderRunsList(runs) {
    runsList.replaceChildren();
    if (!runs || runs.length === 0) {
      runsEmpty.classList.remove("hidden");
      return;
    }
    runsEmpty.classList.add("hidden");

    for (const run of runs) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "run-item-btn";
      if (run.id === selectedRunId) {
        btn.classList.add("selected");
      }

      const top = document.createElement("div");
      top.className = "run-item-top";

      const titleSpan = document.createElement("span");
      titleSpan.className = "run-item-title";
      titleSpan.textContent = run.title;

      const badge = document.createElement("span");
      applyStatusBadge(badge, run.status);

      top.appendChild(titleSpan);
      top.appendChild(badge);

      const timeDiv = document.createElement("div");
      timeDiv.className = "run-item-time";
      timeDiv.textContent = formatCreatedTime(run.created_at);

      btn.appendChild(top);
      btn.appendChild(timeDiv);
      btn.addEventListener("click", () => {
        selectRun(run.id);
      });

      li.appendChild(btn);
      runsList.appendChild(li);
    }
  }

  async function refreshRunsList() {
    try {
      const resp = await fetch("/api/runs");
      if (!resp.ok) {
        return;
      }
      const runs = await resp.json();
      renderRunsList(runs);

      if (selectedRunId) {
        const match = runs.find((r) => r.id === selectedRunId);
        if (match && selectedRun && match.status !== selectedRun.status) {
          selectedRun.status = match.status;
          applyStatusBadge(detailStatus, selectedRun.status);
          updateSelftestButtonState();
        }
      }
    } catch (_err) {
      // Ignore transient polling failures
    }
  }

  function setSseState(connected) {
    if (connected) {
      sseIndicator.textContent = "connected";
      sseIndicator.className = "sse-indicator sse-connected";
    } else {
      sseIndicator.textContent = "reconnecting";
      sseIndicator.className = "sse-indicator sse-reconnecting";
    }
  }

  function appendEventRow(record) {
    if (typeof record.seq === "number") {
      if (seenSeqs.has(record.seq)) {
        return;
      }
      seenSeqs.add(record.seq);
    }

    const distanceFromBottom =
      eventStream.scrollHeight - eventStream.clientHeight - eventStream.scrollTop;
    const wasAtBottom = distanceFromBottom <= 24;

    const row = document.createElement("div");
    row.className = "event-row";

    const timeEl = document.createElement("span");
    timeEl.className = "event-time";
    timeEl.textContent = formatTimeHMS(record.ts);

    const typeEl = document.createElement("span");
    typeEl.className = "event-type";
    typeEl.textContent = String(record.type ?? "");

    const actorEl = document.createElement("span");
    actorEl.className = "event-actor";
    actorEl.textContent = String(record.actor ?? "");

    const dataEl = document.createElement("span");
    dataEl.className = "event-data";
    const jsonStr = JSON.stringify(record.data ?? {});
    dataEl.textContent =
      jsonStr.length > 200 ? jsonStr.slice(0, 197) + "..." : jsonStr;

    row.appendChild(timeEl);
    row.appendChild(typeEl);
    row.appendChild(actorEl);
    row.appendChild(dataEl);
    eventStream.appendChild(row);

    if (wasAtBottom) {
      eventStream.scrollTop = eventStream.scrollHeight;
    }
  }

  function connectEventStream(runId) {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    seenSeqs = new Set();
    eventStream.replaceChildren();
    setSseState(false);

    const es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`);
    eventSource = es;

    es.onopen = () => {
      setSseState(true);
    };

    es.onerror = () => {
      setSseState(false);
    };

    es.onmessage = (evt) => {
      setSseState(true);
      try {
        const record = JSON.parse(evt.data);
        appendEventRow(record);
        if (
          record.type === "selftest_started" ||
          record.type === "selftest_finished" ||
          record.type === "selftest_cancelled" ||
          record.type === "stop_requested" ||
          record.type === "run_interrupted"
        ) {
          refreshRunDetail(runId);
          refreshRunsList();
        }
      } catch (_err) {
        // Ignore malformed event line
      }
    };
  }

  async function refreshRunDetail(runId) {
    const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
    if (!resp.ok) {
      return;
    }
    const run = await resp.json();
    if (selectedRunId !== runId) {
      return;
    }
    selectedRun = run;
    detailTitle.textContent = run.title;
    detailId.textContent = run.id;
    detailSpec.textContent = run.spec;
    applyStatusBadge(detailStatus, run.status);
    updateSelftestButtonState();
  }

  async function selectRun(runId) {
    selectedRunId = runId;
    verifyResult.textContent = "";
    verifyResult.className = "verify-result";
    showError(actionError, "");

    noSelection.classList.add("hidden");
    runDetail.classList.remove("hidden");

    await refreshRunDetail(runId);
    await refreshRunsList();
    connectEventStream(runId);
  }

  newRunForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    showError(formError, "");

    const title = runTitleInput.value;
    const spec = runSpecInput.value;

    try {
      const resp = await fetch("/api/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title, spec }),
      });
      const data = await resp.json().catch(() => null);
      if (!resp.ok) {
        showError(formError, extractErrorMessage(data, "Failed to create run."));
        return;
      }
      runTitleInput.value = "";
      runSpecInput.value = "";
      await selectRun(data.id);
    } catch (_err) {
      showError(formError, "Network error while creating run.");
    }
  });

  selftestBtn.addEventListener("click", async () => {
    if (!selectedRunId) {
      return;
    }
    showError(actionError, "");
    try {
      const resp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/selftest`,
        { method: "POST" }
      );
      const data = await resp.json().catch(() => null);
      if (!resp.ok) {
        showError(actionError, extractErrorMessage(data, "Could not start self-test."));
        return;
      }
      await refreshRunDetail(selectedRunId);
      await refreshRunsList();
    } catch (_err) {
      showError(actionError, "Network error while starting self-test.");
    }
  });

  verifyBtn.addEventListener("click", async () => {
    if (!selectedRunId) {
      return;
    }
    showError(actionError, "");
    try {
      const resp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/trace/verify`
      );
      const data = await resp.json().catch(() => null);
      if (!resp.ok || !data) {
        verifyResult.textContent = extractErrorMessage(data, "Verification failed.");
        verifyResult.className = "verify-result verify-fail";
        return;
      }
      if (data.valid) {
        verifyResult.textContent = `Chain valid - ${data.records} records`;
        verifyResult.className = "verify-result verify-ok";
      } else {
        verifyResult.textContent = data.error || "Invalid trace";
        verifyResult.className = "verify-result verify-fail";
      }
    } catch (_err) {
      verifyResult.textContent = "Network error while verifying trace.";
      verifyResult.className = "verify-result verify-fail";
    }
  });

  stopBtn.addEventListener("click", async () => {
    try {
      await fetch("/api/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "Stop button" }),
      });
      await refreshGlobalStatus();
      await refreshRunsList();
      if (selectedRunId) {
        await refreshRunDetail(selectedRunId);
      }
    } catch (_err) {
      // Status poll will reflect state if server is unreachable
    }
  });

  resumeBtn.addEventListener("click", async () => {
    try {
      const resp = await fetch("/api/resume", { method: "POST" });
      if (resp.ok) {
        const data = await resp.json();
        updateGlobalStatusUI(data);
      }
      await refreshRunsList();
      if (selectedRunId) {
        await refreshRunDetail(selectedRunId);
      }
    } catch (_err) {
      // Status poll will reflect state
    }
  });

  refreshGlobalStatus();
  refreshRunsList();
  setInterval(refreshGlobalStatus, 2000);
  setInterval(refreshRunsList, 5000);
})();
