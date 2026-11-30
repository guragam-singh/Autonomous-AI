import { clearChildren, el, formatClock } from "./ui.js";

export function describeEventClient(record) {
  const etype = String(record?.type || "event");
  const d = record?.data && typeof record.data === "object" ? record.data : {};
  const tid = d.task_id ? `${d.task_id}: ` : "";
  const w = d.worker || d.agent ? ` (${d.worker || d.agent})` : "";

  switch (etype) {
    case "run_created":
      return ["info", "Run created", d.title || ""];
    case "workspace_set":
      return ["info", "Workspace folder set", d.project_dir || d.parent_dir || ""];
    case "injection_scan": {
      const flags = d.flags || d.matched || [];
      return flags.length
        ? ["bad", "Prompt injection flagged", `${d.source || "input"}: ${flags.join(", ")}`]
        : ["ok", "Injection scan clean", d.source || "input"];
    }
    case "plan_generated":
    case "plan_created":
      return ["ok", etype === "plan_generated" ? "AI plan generated" : "Plan saved", `v${d.version || 1}`];
    case "approval_granted":
      return ["ok", `${d.gate || "plan"} approved`, `v${d.version || 1} by ${record.actor || "user"}`];
    case "execution_started":
      return ["info", "Execution started", `${d.tasks || "?"} tasks${w}`];
    case "sandbox_ready":
      return ["ok", "Git sandbox isolated", "integration branch ready"];
    case "task_attempt_started":
      return ["info", `${tid}Attempt #${d.attempt || "?"} started${w}`, `tier=${d.tier || "standard"}`];
    case "worker_finished":
      return [d.status === "ok" ? "ok" : "warn", `${tid}Worker finished (${d.status || "?"})${w}`, d.message || ""];
    case "worker_rate_limited":
      return ["warn", `${tid}Rate limit hit${w}`, d.hint || ""];
    case "worker_failover":
      return ["warn", `${tid}Worker failover`, `${d.from || "?"} -> ${d.to || "?"}`];
    case "zone_check": {
      const ok = "ok" in d ? Boolean(d.ok) : Boolean(d.passed);
      return [ok ? "ok" : "bad", `${tid}File-zone check ${ok ? "clean" : "blocked"}`, ok ? `${d.files_changed || 0} file(s)` : (d.violations || []).join(", ")];
    }
    case "secret_scan": {
      const ok = "ok" in d ? Boolean(d.ok) : Boolean(d.passed);
      return [ok ? "ok" : "bad", `${tid}Secret scan ${ok ? "clean" : "blocked"}`, ok ? "0 leaks" : `${(d.findings || []).length} finding(s)`];
    }
    case "review_finished":
      return [d.verdict === "approve" ? "ok" : "warn", `${tid}AI Review: ${d.verdict || "done"}`, `blockers=${d.blockers || 0}`];
    case "tests_finished":
      return [d.passed ? "ok" : "warn", `${tid}Tests ${d.passed ? "passed" : "failed"}`, d.summary || ""];
    case "merge_rolled_back":
      return ["warn", `${tid}Integration rolled back`, `attempt #${d.attempt || "?"}`];
    case "task_merged":
      return ["ok", `${tid}Merged into integration${w}`, d.commit || ""];
    case "task_failed":
      return ["bad", `${tid}Task failed${w}`, d.reason || ""];
    case "execution_finished":
      return ["ok", "Execution completed", `${d.merged || 0} task(s) merged`];
    case "execution_failed":
      return ["bad", "Execution failed", d.reason || ""];
    case "execution_cancelled":
    case "stop_requested":
      return ["warn", "Execution stopped", d.reason || ""];
    case "budget_exceeded":
      return ["bad", "Budget limit exceeded", d.budget || ""];
    case "policy_violation":
      return ["bad", `Policy blocked (${d.rule || "safety"})`, d.detail || ""];
    case "release_done":
      return ["ok", "Released to main", `commit ${d.commit || ""}`];
    case "app_launched":
      return ["ok", "Built app launched", d.url || ""];
    case "app_launch_failed":
      return ["warn", "Auto-launch skipped", d.error || ""];
    default:
      return ["info", etype.replace(/_/g, " "), d.task_id ? `task ${d.task_id}` : ""];
  }
}

const NOISY_EVENT_TYPES = new Set([
  "budget_status",
  "task_state_changed",
  "brain_call",
  "llm_call",
  "chat_message",
  "sandbox_ready",
  "workspace_set",
  "report_written",
]);

function isHighlightEvent(record) {
  const etype = String(record?.type || "");
  if (NOISY_EVENT_TYPES.has(etype)) return false;
  const d = record?.data && typeof record.data === "object" ? record.data : {};
  if (etype === "injection_scan") {
    const flags = d.flags || d.matched || [];
    return flags.length > 0;
  }
  if (etype === "zone_check" || etype === "secret_scan") {
    const ok = "ok" in d ? Boolean(d.ok) : Boolean(d.passed);
    return !ok;
  }
  return true;
}

export function renderActivityFeed(
  container,
  records,
  { filter = "all", showRaw = false, onFilterChange, onToggleRaw, onSelectTask } = {}
) {
  clearChildren(container);
  const allRecs = Array.isArray(records) ? records : [];
  const highlights = allRecs.filter(isHighlightEvent);
  const problemCount = allRecs.filter((r) => {
    const [sev] = describeEventClient(r);
    return sev === "warn" || sev === "bad";
  }).length;

  const filtered = allRecs.filter((r) => {
    const [sev] = describeEventClient(r);
    if (filter === "problems") return sev === "warn" || sev === "bad";
    if (filter === "gates") {
      return ["injection_scan", "zone_check", "secret_scan", "tests_finished", "review_finished", "approval_granted", "policy_violation"].includes(r.type);
    }
    return isHighlightEvent(r);
  });

  const controls = el(
    "div",
    { className: "row" },
    ["all", "problems", "gates"].map((f) =>
      el(
        "button",
        {
          type: "button",
          className: `btn btn-sm ${filter === f ? "btn-primary" : ""}`,
          onClick: () => onFilterChange && onFilterChange(f),
        },
        f === "all"
          ? `Highlights (${highlights.length})`
          : f === "problems"
          ? `Problems (${problemCount})`
          : "Safety Gates"
      )
    ),
    el(
      "button",
      {
        type: "button",
        className: `btn btn-sm ${showRaw ? "btn-primary" : ""}`,
        onClick: () => onToggleRaw && onToggleRaw(!showRaw),
      },
      showRaw ? "Friendly Feed" : "Raw JSON"
    )
  );
  container.appendChild(controls);

  if (showRaw) {
    const text = allRecs
      .slice(-80)
      .map((r) => JSON.stringify(r))
      .join("\n");
    container.appendChild(el("pre", { className: "raw-log" }, text || "No trace events yet."));
    return;
  }

  const list = el("div", { className: "feed-list" });
  const visible = filtered.slice(-25).reverse();
  if (!visible.length) {
    list.appendChild(el("div", { className: "muted" }, "No matching events yet."));
  } else {
    for (const rec of visible) {
      const [sev, title, rawDetail] = describeEventClient(rec);
      const detail = rawDetail && rawDetail.length > 120 ? `${rawDetail.slice(0, 117)}…` : rawDetail;
      const tid = rec?.data?.task_id;
      const body = el(
        "div",
        { className: "stack" },
        el(
          "div",
          { className: "row" },
          el("strong", null, title),
          tid
            ? el(
                "button",
                {
                  type: "button",
                  className: "btn btn-sm",
                  onClick: () => onSelectTask && onSelectTask(tid),
                },
                tid
              )
            : null
        ),
        detail ? el("div", { className: "muted" }, detail) : null
      );
      list.appendChild(
        el(
          "div",
          { className: "feed-item" },
          el("span", { className: `feed-dot sev-${sev}` }),
          el("span", { className: "muted mono" }, formatClock(rec.ts)),
          body
        )
      );
    }
  }
  container.appendChild(list);
}
