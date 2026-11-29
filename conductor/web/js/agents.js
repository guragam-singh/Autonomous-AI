import { agentChip, clearChildren, el, statusBadge } from "./ui.js";

export function renderAgentsLimits(container, agentsList, usageData) {
  clearChildren(container);
  const agents = Array.isArray(agentsList) ? agentsList : [];
  const usageAgents = usageData?.agents || {};

  if (!agents.length) {
    container.appendChild(el("div", { className: "muted" }, "No coding-agent metadata loaded yet."));
    return;
  }

  const stack = el("div", { className: "stack" });
  for (const ag of agents) {
    const u = usageAgents[ag.name] || {};
    const cooling = Boolean(u.cooling_down);
    const lastTest = ag.last_test;
    let healthLabel = ag.found ? "installed" : "missing";
    let healthClass = ag.found ? "info" : "warn";

    if (cooling) {
      healthLabel = "rate_limited";
      healthClass = "warn";
    } else if (lastTest && typeof lastTest === "object") {
      healthLabel = lastTest.ok ? "ready" : lastTest.reason || "test failed";
      healthClass = lastTest.ok ? "ok" : "bad";
    }

    const row = el(
      "div",
      { className: "banner" },
      el(
        "div",
        { className: "stack" },
        el("div", { className: "row" }, agentChip(ag.name), statusBadge(healthClass === "ok" ? "merged" : healthClass === "bad" ? "failed" : "review"), el("span", { className: "muted" }, healthLabel)),
        el(
          "div",
          { className: "muted" },
          `14d: ${u.tasks_ok || 0} ok / ${u.tasks_fail || 0} fail • ${u.brain_calls || 0} brain • ${u.rate_limits || 0} rate-limits` +
            (u.retry_after_until ? ` • cooldown until ${u.retry_after_until}` : "")
        )
      ),
      el("span", { className: "muted mono" }, ag.version ? String(ag.version).slice(0, 18) : "-")
    );
    stack.appendChild(row);
  }
  container.appendChild(stack);
}
