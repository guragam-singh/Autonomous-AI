import { renderAgentsLimits } from "./agents.js";
import { api, reportClientError } from "./api.js";
import { closeTaskDrawer, openTaskDrawer } from "./drawer.js";
import { renderActivityFeed } from "./feed.js";
import { renderTaskFlow } from "./flow.js";
import { renderAgentLanes } from "./lanes.js";
import { renderPlannerView } from "./planner.js";
import { renderReplayView } from "./replay.js";
import { renderReportView } from "./report.js";
import { initialRunState, reduceTraceEvent } from "./store.js";
import {
  clearChildren,
  confirmDialog,
  el,
  setIfChanged,
  showToast,
  statusBadge,
} from "./ui.js";
import { openSetupWizard } from "./wizard.js";

const appState = {
  runs: [],
  selectedRunId: null,
  selectedRun: null,
  plan: null,
  chat: null,
  agents: [],
  usage: null,
  settings: null,
  status: null,
  activeTab: "mission",
  feedFilter: "all",
  showRawFeed: false,
  runStore: initialRunState(null, null),
  eventSource: null,
  lastRunStatusNotified: null,
};

const elTopTitle = document.getElementById("top-run-title");
const elTopStatus = document.getElementById("top-run-status");
const elTopBrain = document.getElementById("top-brain-badge");
const elStopBtn = document.getElementById("btn-stop");
const elResumeBtn = document.getElementById("btn-resume");
const elQuitBtn = document.getElementById("btn-quit-desktop");
const elGlobalErr = document.getElementById("global-error-banner");
const elGlobalErrText = document.getElementById("global-error-text");
const elOnboarding = document.getElementById("onboarding-banner");
const elRunsList = document.getElementById("runs-list");
const elRunsSearch = document.getElementById("runs-search");

function showGlobalError(msg) {
  if (!elGlobalErr || !elGlobalErrText) return;
  elGlobalErrText.textContent = `Something broke: ${msg}`;
  elGlobalErr.classList.remove("hidden");
}

window.addEventListener("error", (evt) => {
  showGlobalError(evt.message || "Script error");
  reportClientError(evt.message || "Script error", evt.filename || "", evt.lineno, evt.error?.stack || "");
});

window.addEventListener("unhandledrejection", (evt) => {
  const reason = evt.reason?.message || String(evt.reason || "Unhandled promise rejection");
  showGlobalError(reason);
  reportClientError(reason, "promise", null, evt.reason?.stack || "");
});

function renderPipelineRibbon(container, state) {
  const steps = [
    ["spec", "1. Spec"],
    ["plan", "2. Plan"],
    ["execute", "3. Execute"],
    ["verify", "4. Verify"],
    ["release", "5. Release"],
  ];
  const order = steps.map((s) => s[0]);
  const curIdx = order.indexOf(state.stage || "spec");
  clearChildren(container);
  for (let i = 0; i < steps.length; i += 1) {
    const [, label] = steps[i];
    let cls = "pipeline-step";
    if (i < curIdx || (state.released && i === 4)) cls += " done";
    else if (i === curIdx) cls += " active";
    container.appendChild(el("div", { className: cls }, label));
  }
}

function renderMissionControl() {
  const host = document.getElementById("tab-mission");
  if (!host) return;
  clearChildren(host);

  if (!appState.selectedRun) {
    host.appendChild(
      el(
        "div",
        { className: "card stack" },
        el("h2", { className: "card-title" }, "Welcome to Conductor Mission Control"),
        el("p", { className: "muted" }, "Create a new run to plan tasks, execute agents in isolated git worktrees, enforce safety gates, and replay verified traces."),
        el(
          "div",
          { className: "row" },
          el("button", { className: "btn btn-primary", type: "button", onClick: () => openNewRunModal() }, "+ Start a New Run"),
          el("button", { className: "btn", type: "button", onClick: () => openSetupWizard(refreshAll) }, "Open Setup Wizard")
        )
      )
    );
    return;
  }

  const rs = appState.runStore;
  const tasks = Object.values(rs.tasksById || {});
  const merged = tasks.filter((t) => t.status === "merged").length;
  const activeCount = Object.keys(rs.activeWorkers || {}).length;
  const gates = rs.gates || {};
  const gateFails = (gates.zone?.fail || 0) + (gates.secret?.fail || 0) + (gates.tests?.fail || 0);

  const ribbon = el("div", { className: "pipeline-ribbon" });
  renderPipelineRibbon(ribbon, rs);

  const kpis = el(
    "div",
    { className: "mc-kpis" },
    el("div", { className: "kpi-tile" }, el("div", { className: "kpi-label" }, "Tasks Merged"), el("div", { className: "kpi-value" }, `${merged} / ${tasks.length}`)),
    el("div", { className: "kpi-tile" }, el("div", { className: "kpi-label" }, "Active Workers"), el("div", { className: "kpi-value" }, String(activeCount))),
    el("div", { className: "kpi-tile" }, el("div", { className: "kpi-label" }, "Gate Alerts"), el("div", { className: "kpi-value" }, String(gateFails))),
    el(
      "div",
      { className: "kpi-tile" },
      el("div", { className: "kpi-label" }, "Budget"),
      el("div", { className: "kpi-value" }, rs.budget ? `${rs.budget.attempts_used}/${rs.budget.attempts_max}` : "0 / 12")
    )
  );

  const flowCard = el("div", { className: "card stack" }, el("h3", { className: "card-title" }, "Task Execution Graph (click node to inspect)"));
  const flowBody = el("div");
  renderTaskFlow(flowBody, rs, openDrawerForTask);
  flowCard.appendChild(flowBody);

  const lanesCard = el("div", { className: "card stack" }, el("h3", { className: "card-title" }, "Agent Timeline Lanes"));
  const lanesBody = el("div");
  renderAgentLanes(lanesBody, rs, openDrawerForTask);
  lanesCard.appendChild(lanesBody);

  const agentsCard = el("div", { className: "card stack" }, el("h3", { className: "card-title" }, "Agents & 14-Day Limits"));
  const agentsBody = el("div");
  renderAgentsLimits(agentsBody, appState.agents, appState.usage);
  agentsCard.appendChild(agentsBody);

  const feedCard = el("div", { className: "card stack" }, el("h3", { className: "card-title" }, "Live Activity & Safety Feed"));
  const feedBody = el("div");
  renderActivityFeed(feedBody, rs.events, {
    filter: appState.feedFilter,
    showRaw: appState.showRawFeed,
    onFilterChange: (f) => {
      appState.feedFilter = f;
      renderMissionControl();
    },
    onToggleRaw: (rawFlag) => {
      appState.showRawFeed = rawFlag;
      renderMissionControl();
    },
    onSelectTask: openDrawerForTask,
  });
  feedCard.appendChild(feedBody);

  host.appendChild(ribbon);
  host.appendChild(kpis);
  host.appendChild(el("div", { className: "mc-grid-two" }, el("div", { className: "stack" }, flowCard, lanesCard), el("div", { className: "stack" }, feedCard, agentsCard)));
}

function renderActiveTab(forceReplayReload = false) {
  const tabs = ["mission", "plan", "report", "replay"];
  for (const t of tabs) {
    const sec = document.getElementById(`tab-${t}`);
    const btn = document.querySelector(`.tab-btn[data-tab="${t}"]`);
    if (sec) sec.classList.toggle("hidden", t !== appState.activeTab);
    if (btn) btn.classList.toggle("active", t === appState.activeTab);
  }
  if (appState.activeTab === "mission") {
    renderMissionControl();
  } else if (appState.activeTab === "plan") {
    renderPlannerView(document.getElementById("tab-plan"), {
      run: appState.selectedRun,
      plan: appState.plan,
      chat: appState.chat,
      agents: appState.agents,
      settings: appState.settings,
      onRefresh: () => selectRun(appState.selectedRunId, true),
      onDuplicateRun: (run) => openNewRunModal(run),
      onOpenTask: openDrawerForTask,
    });
  } else if (appState.activeTab === "report") {
    renderReportView(document.getElementById("tab-report"), appState.selectedRun, () =>
      selectRun(appState.selectedRunId, true)
    );
  } else if (appState.activeTab === "replay") {
    renderReplayView(
      document.getElementById("tab-replay"),
      appState.selectedRun,
      appState.plan,
      openDrawerForTask,
      forceReplayReload
    );
  }
}

function openDrawerForTask(taskId) {
  const names = [
    "mock",
    ...(appState.agents || []).filter((a) => a.found).map((a) => a.name),
  ];
  openTaskDrawer(appState.selectedRunId, taskId, names, () => selectRun(appState.selectedRunId, true));
}

function renderSidebar() {
  if (!elRunsList) return;
  const query = (elRunsSearch?.value || "").trim().toLowerCase();
  clearChildren(elRunsList);
  const filtered = (appState.runs || []).filter(
    (r) => !query || (r.title || "").toLowerCase().includes(query) || r.id.toLowerCase().includes(query)
  );
  if (!filtered.length) {
    elRunsList.appendChild(el("div", { className: "muted" }, "No runs found."));
    return;
  }
  for (const r of filtered) {
    const item = el(
      "div",
      {
        className: `run-item ${r.id === appState.selectedRunId ? "active" : ""}`,
        onClick: () => {
          selectRun(r.id, false);
          document.getElementById("sidebar")?.classList.remove("open");
          document.getElementById("sidebar-backdrop")?.classList.remove("open");
        },
      },
      el("strong", null, r.title || r.id),
      el("div", { className: "row" }, statusBadge(r.status), el("span", { className: "muted mono" }, r.id.slice(4, 19)))
    );
    elRunsList.appendChild(item);
  }
}

function updateTopBar() {
  setIfChanged(elTopTitle, appState.selectedRun ? appState.selectedRun.title : "No run selected");
  const st = appState.selectedRun ? appState.selectedRun.status : "idle";
  if (elTopStatus) {
    elTopStatus.className = `badge badge-${st}`;
    setIfChanged(elTopStatus, st);
  }
  setIfChanged(elTopBrain, `brain: ${appState.settings?.brain || "auto"}`);
  const stopActive = Boolean(appState.status?.stop_requested);
  elStopBtn?.classList.toggle("hidden", stopActive);
  elResumeBtn?.classList.toggle("hidden", !stopActive);
  elQuitBtn?.classList.toggle("hidden", !appState.status?.desktop);

  document.title = appState.selectedRun
    ? `Conductor — ${appState.selectedRun.title} (${st})`
    : "Conductor — Mission Control";

  const onboardDismissed = localStorage.getItem("conductor_onboarding_dismissed") === "1";
  if (elOnboarding) {
    const show = !onboardDismissed && !appState.settings?.setup_complete;
    elOnboarding.classList.toggle("hidden", !show);
  }
}

function connectEventStream(runId) {
  if (appState.eventSource) {
    appState.eventSource.close();
    appState.eventSource = null;
  }
  if (!runId) return;
  const es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`);
  es.onmessage = (evt) => {
    try {
      const rec = JSON.parse(evt.data);
      const exists = appState.runStore.events.some((e) => e.seq === rec.seq);
      if (!exists) {
        appState.runStore = reduceTraceEvent(appState.runStore, rec);
        const newStatus = appState.runStore.run?.status;
        if (newStatus && appState.selectedRun && appState.selectedRun.status !== newStatus) {
          appState.selectedRun.status = newStatus;
          updateTopBar();
          maybeSendBrowserNotification(appState.selectedRun);
        }
        if (appState.activeTab === "mission") {
          renderMissionControl();
        }
      }
    } catch {
      // Ignore malformed SSE lines cleanly
    }
  };
  appState.eventSource = es;
}

function maybeSendBrowserNotification(run) {
  const chk = document.getElementById("chk-notify");
  if (!chk?.checked || !("Notification" in window)) return;
  if (!["completed", "failed", "stopped"].includes(run.status)) return;
  if (appState.lastRunStatusNotified === `${run.id}:${run.status}`) return;
  appState.lastRunStatusNotified = `${run.id}:${run.status}`;
  if (Notification.permission === "granted") {
    new Notification(`Conductor: ${run.title}`, { body: `Run status: ${run.status}` });
  }
}

async function selectRun(runId, preserveTab = true) {
  appState.selectedRunId = runId;
  if (!runId) {
    appState.selectedRun = null;
    appState.plan = null;
    appState.chat = null;
    appState.runStore = initialRunState(null, null);
    updateTopBar();
    renderSidebar();
    renderActiveTab();
    return;
  }
  try {
    const [run, planRes, chatRes] = await Promise.all([
      api.getRun(runId),
      api.getPlan(runId).catch(() => null),
      api.getChat(runId).catch(() => null),
    ]);
    appState.selectedRun = run;
    appState.plan = planRes;
    appState.chat = chatRes;
    appState.runStore = initialRunState(run, planRes);
    connectEventStream(runId);
    updateTopBar();
    renderSidebar();
    renderActiveTab(true);
    if (!preserveTab) {
      renderActiveTab(true);
    }
  } catch (err) {
    showToast(err.message, "bad");
  }
}

function openNewRunModal(templateRun = null) {
  const root = document.getElementById("modal-root");
  if (!root) return;
  clearChildren(root);
  const titleInput = el("input", {
    className: "input",
    type: "text",
    value: templateRun ? `${templateRun.title} (Copy)` : "",
    placeholder: "e.g. Task Tracker App",
  });
  const specInput = el("textarea", {
    className: "textarea",
    value: templateRun?.spec || "",
    placeholder: "Describe what to build, APIs, tests, and constraints…",
  });
  const dirInput = el("input", {
    className: "input",
    type: "text",
    value: appState.settings?.default_parent_dir || "",
    placeholder: "Optional parent project folder…",
  });
  const close = () => {
    clearChildren(root);
    root.classList.add("hidden");
  };
  const createBtn = el(
    "button",
    {
      className: "btn btn-primary",
      type: "button",
      onClick: async () => {
        if (!titleInput.value.trim() || !specInput.value.trim()) {
          showToast("Title and Spec are required", "warn");
          return;
        }
        try {
          const created = await api.createRun({
            title: titleInput.value.trim(),
            spec: specInput.value.trim(),
            parent_dir: dirInput.value.trim() || null,
          });
          close();
          await refreshAll(created.id);
          appState.activeTab = "plan";
          renderActiveTab();
        } catch (err) {
          showToast(err.message, "bad");
        }
      },
    },
    "Create Run"
  );

  root.appendChild(
    el(
      "div",
      { className: "modal-card stack" },
      el("div", { className: "card-header" }, el("h3", { className: "card-title" }, "New Run"), el("button", { className: "btn btn-sm", type: "button", onClick: close }, "Close")),
      el("label", null, "Title", titleInput),
      el("label", null, "Specification", specInput),
      el("label", null, "Project Parent Directory (optional)", dirInput),
      el("div", { className: "row" }, createBtn, el("button", { className: "btn", type: "button", onClick: close }, "Cancel"))
    )
  );
  root.classList.remove("hidden");
}

async function refreshAll(selectId = null) {
  try {
    const [statusRes, settingsRes, agentsRes, runsRes, usageRes] = await Promise.all([
      api.status(),
      api.settings(),
      api.agents(),
      api.listRuns(),
      api.usage(),
    ]);
    appState.status = statusRes;
    appState.settings = settingsRes;
    appState.agents = agentsRes;
    appState.runs = runsRes;
    appState.usage = usageRes;
    updateTopBar();
    renderSidebar();

    const targetId = selectId || appState.selectedRunId || (runsRes[0] ? runsRes[0].id : null);
    if (targetId && targetId !== appState.selectedRunId) {
      await selectRun(targetId);
    } else if (appState.selectedRunId) {
      await selectRun(appState.selectedRunId, true);
    } else {
      renderActiveTab();
    }
  } catch (err) {
    showGlobalError(err.message);
  }
}

function applySavedTheme() {
  const saved = localStorage.getItem("conductor_theme") || "dark";
  document.documentElement.dataset.theme = saved;
}

function runSelfTest() {
  const banner = document.getElementById("selftest-banner");
  const out = document.getElementById("selftest-result");
  if (!banner || !out) return;
  banner.classList.remove("hidden");
  try {
    let st = initialRunState(
      { id: "run_selftest", title: "Selftest", status: "planned" },
      {
        version: 1,
        tasks: [
          { id: "T1", title: "API", role: "backend", tier: "cheap", depends_on: [], zone: ["api/"], status: "planned", attempts: 0 },
          { id: "T2", title: "Web", role: "frontend", tier: "standard", depends_on: ["T1"], zone: ["web/"], status: "planned", attempts: 0 },
        ],
      }
    );
    st = reduceTraceEvent(st, { seq: 1, ts: "2026-11-29T10:00:00Z", type: "task_attempt_started", data: { task_id: "T1", worker: "mock", attempt: 1 } });
    st = reduceTraceEvent(st, { seq: 2, ts: "2026-11-29T10:00:02Z", type: "worker_finished", data: { task_id: "T1", worker: "mock", status: "ok" } });
    st = reduceTraceEvent(st, { seq: 3, ts: "2026-11-29T10:00:03Z", type: "task_state_changed", data: { task_id: "T1", to: "merged" } });
    const scratch = el("div");
    renderTaskFlow(scratch, st, () => {});
    renderAgentLanes(scratch, st, () => {});
    renderActivityFeed(scratch, st.events, {});
    if (st.tasksById.T1.status !== "merged") throw new Error("Store transition check failed");
    out.textContent = "SELFTEST PASS: Store reducer, SVG DAG, Gantt lanes, and feed verified cleanly.";
    banner.className = "banner banner-info";
  } catch (err) {
    out.textContent = `SELFTEST FAIL: ${err.message}`;
    banner.className = "banner banner-bad";
  }
}

function wireEvents() {
  document.getElementById("btn-new-run")?.addEventListener("click", () => openNewRunModal());
  document.getElementById("btn-new-run-top")?.addEventListener("click", () => openNewRunModal());
  document.getElementById("btn-refresh-runs")?.addEventListener("click", () => refreshAll());
  document.getElementById("btn-wizard")?.addEventListener("click", () => openSetupWizard(refreshAll));
  document.getElementById("btn-open-wizard-banner")?.addEventListener("click", () => openSetupWizard(refreshAll));
  document.getElementById("btn-dismiss-onboarding")?.addEventListener("click", () => {
    localStorage.setItem("conductor_onboarding_dismissed", "1");
    updateTopBar();
  });
  document.getElementById("btn-global-error-close")?.addEventListener("click", () => elGlobalErr?.classList.add("hidden"));
  document.getElementById("btn-theme")?.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("conductor_theme", next);
  });
  document.getElementById("btn-diagnostics")?.addEventListener("click", async () => {
    try {
      const bundle = await api.diagnostics();
      const text = JSON.stringify(bundle, null, 2);
      if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
      showToast("Redacted diagnostics copied to clipboard", "ok");
    } catch (err) {
      showToast(err.message, "bad");
    }
  });
  document.getElementById("btn-stop")?.addEventListener("click", async () => {
    try {
      await api.stop("Dashboard STOP");
      showToast("STOP activated", "warn");
      refreshAll();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });
  document.getElementById("btn-resume")?.addEventListener("click", async () => {
    try {
      await api.resume();
      showToast("Resumed", "ok");
      refreshAll();
    } catch (err) {
      showToast(err.message, "bad");
    }
  });
  document.getElementById("btn-quit-desktop")?.addEventListener("click", async () => {
    const ok = await confirmDialog("Quit Conductor Desktop?", "Stops the local server cleanly.", "Quit", true);
    if (!ok) return;
    try {
      await api.shutdown();
      showToast("Shutting down Conductor…", "info");
    } catch (err) {
      showToast(err.message, "bad");
    }
  });

  document.getElementById("btn-sidebar-toggle")?.addEventListener("click", () => {
    document.getElementById("sidebar")?.classList.toggle("open");
    document.getElementById("sidebar-backdrop")?.classList.toggle("open");
  });
  document.getElementById("sidebar-backdrop")?.addEventListener("click", () => {
    document.getElementById("sidebar")?.classList.remove("open");
    document.getElementById("sidebar-backdrop")?.classList.remove("open");
  });

  document.getElementById("chk-notify")?.addEventListener("change", (evt) => {
    if (evt.target.checked && "Notification" in window && Notification.permission === "default") {
      Notification.requestPermission().catch(() => {});
    }
  });

  elRunsSearch?.addEventListener("input", renderSidebar);

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.activeTab = btn.dataset.tab || "mission";
      renderActiveTab(appState.activeTab === "replay");
    });
  });

  document.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape") {
      closeTaskDrawer();
      const modal = document.getElementById("modal-root");
      if (modal && !modal.classList.contains("hidden")) {
        clearChildren(modal);
        modal.classList.add("hidden");
      }
    }
  });
}

applySavedTheme();
wireEvents();
refreshAll().then(() => {
  if (new URLSearchParams(window.location.search).get("selftest") === "1") {
    runSelfTest();
  }
});

// Heartbeat + gentle non-intrusive background refresh (skips DOM edits if user focused on inputs/selects)
setInterval(() => {
  api.heartbeat().catch(() => {});
  const activeTag = document.activeElement?.tagName;
  if (activeTag === "INPUT" || activeTag === "SELECT" || activeTag === "TEXTAREA") {
    return;
  }
  api.status().then((st) => {
    appState.status = st;
    updateTopBar();
  }).catch(() => {});
}, 15000);
