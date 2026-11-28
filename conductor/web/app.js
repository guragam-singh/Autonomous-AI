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
  const createPlanBtn = document.getElementById("create-plan-btn");
  const approvePlanBtn = document.getElementById("approve-plan-btn");
  const approvalStatusEl = document.getElementById("approval-status");
  const workerSelect = document.getElementById("worker-select");
  const scenarioSelect = document.getElementById("scenario-select");
  const autoApproveCheckbox = document.getElementById("auto-approve-checkbox");
  const executeBtn = document.getElementById("execute-btn");
  const releaseBtn = document.getElementById("release-btn");
  const releaseStatusEl = document.getElementById("release-status");
  const verifyBtn = document.getElementById("verify-btn");
  const verifyResult = document.getElementById("verify-result");
  const workerNote = document.getElementById("worker-note");
  const actionError = document.getElementById("action-error");

  const planVersion = document.getElementById("plan-version");
  const planFlagsEl = document.getElementById("plan-flags");
  const budgetLineEl = document.getElementById("budget-line");
  const planEmpty = document.getElementById("plan-empty");
  const planTableWrap = document.getElementById("plan-table-wrap");
  const planTbody = document.getElementById("plan-tbody");

  const showReportBtn = document.getElementById("show-report-btn");
  const reportBody = document.getElementById("report-body");

  const sseIndicator = document.getElementById("sse-indicator");
  const eventStream = document.getElementById("event-stream");

  let stopActive = false;
  let selectedRunId = null;
  let selectedRun = null;
  let currentPlan = null;
  let approvedPlanVersion = null;
  let releasedCommit = null;
  let eventSource = null;
  let seenSeqs = new Set();

  const REFRESH_EVENT_PREFIXES = [
    "plan_",
    "task_",
    "execution_",
    "sandbox_",
    "zone_",
    "merge_",
    "tests_",
    "report_",
    "approval_",
    "secret_",
    "budget_",
    "worker_",
    "release_",
    "injection_",
  ];

  function showError(el, message) {
    if (!message) {
      el.textContent = "";
      el.classList.add("hidden");
      return;
    }
    el.textContent = message;
    el.classList.remove("hidden");
  }

  function clearReportPanel() {
    reportBody.textContent = "";
    reportBody.classList.add("hidden");
  }

  function formatMMSS(totalSeconds) {
    const secs = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    const mm = String(Math.floor(secs / 60)).padStart(2, "0");
    const ss = String(secs % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  }

  function renderBudget(snapshot) {
    if (!snapshot) {
      budgetLineEl.textContent = "Budget: n/a";
      return;
    }
    const usedA = snapshot.attempts_used ?? 0;
    const maxA = snapshot.attempts_max ?? 0;
    const usedT = formatMMSS(snapshot.seconds_used ?? 0);
    const maxT = formatMMSS(snapshot.seconds_max ?? 0);
    budgetLineEl.textContent = `Budget: attempts ${usedA}/${maxA} - time ${usedT}/${maxT}`;
  }

  function extractErrorMessage(payload, fallback) {
    if (!payload) {
      return fallback;
    }
    if (typeof payload.detail === "string") {
      return payload.detail;
    }
    if (payload.detail && typeof payload.detail === "object" && !Array.isArray(payload.detail)) {
      const errs = Array.isArray(payload.detail.errors) ? payload.detail.errors : [];
      if (errs.length > 0) {
        return errs.join("; ");
      }
      if (typeof payload.detail.message === "string") {
        return payload.detail.message;
      }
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

  function updateWorkerControls() {
    const isMock = workerSelect.value === "mock";
    scenarioSelect.disabled = !isMock;
    if (isMock) {
      workerNote.textContent = "Worker: mock (no AI)";
    } else {
      const selectedOption = workerSelect.options[workerSelect.selectedIndex];
      const label = selectedOption ? selectedOption.textContent : workerSelect.value;
      workerNote.textContent = `Worker: ${label}`;
    }
  }

  function updateActionButtonsState() {
    if (!selectedRun) {
      createPlanBtn.disabled = true;
      approvePlanBtn.disabled = true;
      executeBtn.disabled = true;
      releaseBtn.disabled = true;
      showReportBtn.disabled = true;
      approvalStatusEl.textContent = "";
      releaseStatusEl.textContent = "";
      return;
    }

    const canPlan =
      selectedRun.status === "created" ||
      selectedRun.status === "planned" ||
      selectedRun.status === "completed" ||
      selectedRun.status === "stopped" ||
      selectedRun.status === "failed";
    const canExecute =
      selectedRun.status === "planned" ||
      selectedRun.status === "stopped";
    const canReport =
      selectedRun.status === "completed" ||
      selectedRun.status === "failed";

    const hasPlan = Boolean(currentPlan);
    const planApprovedForVersion =
      hasPlan && approvedPlanVersion === currentPlan.version;
    const canApprovePlan =
      hasPlan &&
      (selectedRun.status === "planned" || selectedRun.status === "stopped") &&
      !planApprovedForVersion;

    if (!hasPlan) {
      approvalStatusEl.textContent = "";
      approvalStatusEl.className = "approval-status muted-text";
    } else if (planApprovedForVersion) {
      approvalStatusEl.textContent = `Plan approved (v${currentPlan.version})`;
      approvalStatusEl.className = "approval-status approval-ok";
    } else {
      approvalStatusEl.textContent = "Plan not approved";
      approvalStatusEl.className = "approval-status muted-text";
    }

    const canRelease = selectedRun.status === "completed" && !releasedCommit;
    if (releasedCommit) {
      releaseStatusEl.textContent = `Released to main (${releasedCommit})`;
      releaseStatusEl.className = "release-status release-ok";
    } else {
      releaseStatusEl.textContent = "";
      releaseStatusEl.className = "release-status";
    }

    createPlanBtn.disabled = stopActive || !canPlan;
    approvePlanBtn.disabled = !canApprovePlan;
    executeBtn.disabled = stopActive || !canExecute;
    releaseBtn.disabled = !canRelease;
    showReportBtn.disabled = !canReport;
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
    updateActionButtonsState();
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

  async function refreshAgentsDropdown() {
    const prevValue = workerSelect.value || "mock";
    try {
      const resp = await fetch("/api/agents");
      if (!resp.ok) {
        return;
      }
      const agents = await resp.json();
      workerSelect.replaceChildren();

      const mockOpt = document.createElement("option");
      mockOpt.value = "mock";
      mockOpt.textContent = "Mock (no AI)";
      workerSelect.appendChild(mockOpt);

      for (const agent of agents) {
        const opt = document.createElement("option");
        opt.value = agent.name;
        if (agent.found) {
          opt.textContent = `${agent.name} (${agent.version || "unknown"})`;
        } else {
          opt.textContent = `${agent.name} (not found)`;
          opt.disabled = true;
        }
        workerSelect.appendChild(opt);
      }

      const matching = Array.from(workerSelect.options).find(
        (opt) => opt.value === prevValue && !opt.disabled
      );
      workerSelect.value = matching ? prevValue : "mock";
      updateWorkerControls();
    } catch (_err) {
      // Ignore transient failures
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
          updateActionButtonsState();
        }
      }
    } catch (_err) {
      // Ignore transient polling failures
    }
  }

  function renderPlan(plan) {
    currentPlan = plan || null;
    planTbody.replaceChildren();
    if (!plan) {
      planVersion.textContent = "";
      showError(planFlagsEl, "");
      planTableWrap.classList.add("hidden");
      planEmpty.classList.remove("hidden");
      updateActionButtonsState();
      return;
    }

    planVersion.textContent = `Version ${plan.version}`;
    if (Array.isArray(plan.flags) && plan.flags.length > 0) {
      showError(planFlagsEl, `Injection scan flagged: ${plan.flags.join(", ")}`);
    } else {
      showError(planFlagsEl, "");
    }
    planEmpty.classList.add("hidden");
    planTableWrap.classList.remove("hidden");

    for (const task of plan.tasks || []) {
      const tr = document.createElement("tr");

      const idTd = document.createElement("td");
      idTd.className = "task-id-cell";
      idTd.textContent = task.id;

      const titleTd = document.createElement("td");
      titleTd.textContent = task.title;

      const roleTd = document.createElement("td");
      roleTd.textContent = task.role;

      const depsTd = document.createElement("td");
      depsTd.textContent =
        Array.isArray(task.depends_on) && task.depends_on.length > 0
          ? task.depends_on.join(", ")
          : "-";

      const zoneTd = document.createElement("td");
      zoneTd.className = "task-zone-cell";
      zoneTd.textContent = Array.isArray(task.zone) ? task.zone.join(", ") : "";

      const statusTd = document.createElement("td");
      const pill = document.createElement("span");
      const taskStatus = String(task.status || "planned");
      pill.className = `task-pill task-pill-${taskStatus}`;
      pill.textContent = taskStatus;
      statusTd.appendChild(pill);

      const attemptsTd = document.createElement("td");
      attemptsTd.textContent = String(task.attempts ?? 0);

      tr.appendChild(idTd);
      tr.appendChild(titleTd);
      tr.appendChild(roleTd);
      tr.appendChild(depsTd);
      tr.appendChild(zoneTd);
      tr.appendChild(statusTd);
      tr.appendChild(attemptsTd);
      planTbody.appendChild(tr);
    }

    updateActionButtonsState();
  }

  async function refreshPlan(runId) {
    try {
      const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}/plan`);
      if (selectedRunId !== runId) {
        return;
      }
      if (resp.status === 404) {
        renderPlan(null);
        return;
      }
      if (!resp.ok) {
        return;
      }
      const plan = await resp.json();
      if (selectedRunId !== runId) {
        return;
      }
      renderPlan(plan);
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

  function handleStreamStateEvents(record) {
    const eventType = String(record.type ?? "");
    const data = record.data || {};

    if (eventType === "plan_created") {
      approvedPlanVersion = null;
      releasedCommit = null;
      renderBudget(null);
      updateActionButtonsState();
    } else if (eventType === "approval_granted" && data.gate === "plan") {
      approvedPlanVersion = data.version ?? null;
      updateActionButtonsState();
    } else if (eventType === "budget_status") {
      renderBudget(data);
    } else if (eventType === "release_done") {
      releasedCommit = data.commit || "released";
      updateActionButtonsState();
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
        handleStreamStateEvents(record);

        const eventType = String(record.type ?? "");
        const shouldRefreshPlan = REFRESH_EVENT_PREFIXES.some((prefix) =>
          eventType.startsWith(prefix)
        );

        if (
          shouldRefreshPlan ||
          eventType === "stop_requested" ||
          eventType === "run_interrupted"
        ) {
          refreshRunDetail(runId);
          refreshRunsList();
          if (shouldRefreshPlan) {
            refreshPlan(runId);
          }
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
    updateActionButtonsState();
  }

  async function selectRun(runId) {
    selectedRunId = runId;
    approvedPlanVersion = null;
    releasedCommit = null;
    currentPlan = null;
    renderBudget(null);
    verifyResult.textContent = "";
    verifyResult.className = "verify-result";
    showError(actionError, "");
    clearReportPanel();

    noSelection.classList.add("hidden");
    runDetail.classList.remove("hidden");

    await Promise.all([
      refreshRunDetail(runId),
      refreshPlan(runId),
      refreshRunsList(),
      refreshAgentsDropdown(),
    ]);
    connectEventStream(runId);
  }

  workerSelect.addEventListener("change", () => {
    updateWorkerControls();
  });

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

  createPlanBtn.addEventListener("click", async () => {
    if (!selectedRunId) {
      return;
    }
    showError(actionError, "");
    clearReportPanel();
    approvedPlanVersion = null;
    releasedCommit = null;
    renderBudget(null);
    try {
      const resp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/plan`,
        { method: "POST" }
      );
      const data = await resp.json().catch(() => null);
      if (!resp.ok) {
        showError(actionError, extractErrorMessage(data, "Could not create plan."));
        return;
      }
      await Promise.all([
        refreshRunDetail(selectedRunId),
        refreshPlan(selectedRunId),
        refreshRunsList(),
      ]);
    } catch (_err) {
      showError(actionError, "Network error while creating plan.");
    }
  });

  approvePlanBtn.addEventListener("click", async () => {
    if (!selectedRunId) {
      return;
    }
    showError(actionError, "");
    try {
      const resp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/approve`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ gate: "plan" }),
        }
      );
      const data = await resp.json().catch(() => null);
      if (!resp.ok) {
        showError(actionError, extractErrorMessage(data, "Could not approve plan."));
        return;
      }
      if (data && typeof data.version === "number") {
        approvedPlanVersion = data.version;
      }
      updateActionButtonsState();
    } catch (_err) {
      showError(actionError, "Network error while approving plan.");
    }
  });

  executeBtn.addEventListener("click", async () => {
    if (!selectedRunId) {
      return;
    }
    showError(actionError, "");
    try {
      const resp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/execute`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            worker: workerSelect.value,
            scenario: scenarioSelect.value,
            auto_approve: autoApproveCheckbox.checked,
          }),
        }
      );
      const data = await resp.json().catch(() => null);
      if (!resp.ok) {
        showError(actionError, extractErrorMessage(data, "Could not start execution."));
        return;
      }
      await Promise.all([
        refreshRunDetail(selectedRunId),
        refreshPlan(selectedRunId),
        refreshRunsList(),
      ]);
    } catch (_err) {
      showError(actionError, "Network error while starting execution.");
    }
  });

  releaseBtn.addEventListener("click", async () => {
    if (!selectedRunId) {
      return;
    }
    const confirmed = window.confirm(
      "Merge the integration branch into main? This cannot be undone from the dashboard."
    );
    if (!confirmed) {
      return;
    }
    showError(actionError, "");
    try {
      const approveResp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/approve`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ gate: "release" }),
        }
      );
      const approveData = await approveResp.json().catch(() => null);
      if (!approveResp.ok) {
        showError(
          actionError,
          extractErrorMessage(approveData, "Could not approve release.")
        );
        return;
      }

      const relResp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/release`,
        { method: "POST" }
      );
      const relData = await relResp.json().catch(() => null);
      if (!relResp.ok) {
        showError(
          actionError,
          extractErrorMessage(relData, "Could not release to main.")
        );
        return;
      }
      if (relData && relData.commit) {
        releasedCommit = relData.commit;
      }
      updateActionButtonsState();
    } catch (_err) {
      showError(actionError, "Network error while releasing to main.");
    }
  });

  showReportBtn.addEventListener("click", async () => {
    if (!selectedRunId) {
      return;
    }
    showError(actionError, "");
    try {
      const resp = await fetch(
        `/api/runs/${encodeURIComponent(selectedRunId)}/report`
      );
      const data = await resp.json().catch(() => null);
      if (!resp.ok || !data) {
        showError(actionError, extractErrorMessage(data, "Could not load report."));
        return;
      }
      reportBody.textContent = data.markdown || "";
      reportBody.classList.remove("hidden");
    } catch (_err) {
      showError(actionError, "Network error while loading report.");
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
        await Promise.all([
          refreshRunDetail(selectedRunId),
          refreshPlan(selectedRunId),
        ]);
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
        await Promise.all([
          refreshRunDetail(selectedRunId),
          refreshPlan(selectedRunId),
        ]);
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
