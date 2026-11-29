import { agentChip, clearChildren, el } from "./ui.js";

function formatCooldownRemaining(isoTs) {
  if (!isoTs) return "";
  const ms = Date.parse(isoTs) - Date.now();
  if (Number.isNaN(ms) || ms <= 0) return "";
  const mins = Math.ceil(ms / 60000);
  if (mins >= 60) {
    const hrs = Math.floor(mins / 60);
    const rem = mins % 60;
    return rem ? `${hrs}h ${rem}m` : `${hrs}h`;
  }
  return `${mins}m`;
}

export function renderAgentsLimits(container, agentsList, usageData) {
  clearChildren(container);
  const installed = (Array.isArray(agentsList) ? agentsList : []).filter((a) => a.found);
  const usageAgents = usageData?.agents || {};

  if (!installed.length) {
    container.appendChild(
      el("div", { className: "muted" }, "No coding-agent CLIs detected. Open Setup & Agents to configure.")
    );
    return;
  }

  const stack = el("div", { className: "stack" });
  for (const ag of installed) {
    const u = usageAgents[ag.name] || {};
    const cooling = Boolean(u.cooling_down);
    const lastTest = ag.last_test;

    let badgeText = "Untested";
    let badgeCls = "badge";
    if (cooling) {
      const rem = formatCooldownRemaining(u.retry_after_until);
      badgeText = rem ? `Cooldown (${rem})` : "Rate limited";
      badgeCls = "badge badge-warn";
    } else if (lastTest && typeof lastTest === "object") {
      if (lastTest.ok) {
        badgeText = "Ready";
        badgeCls = "badge badge-ok";
      } else if (lastTest.reason === "rate_limited") {
        badgeText = "Rate limited";
        badgeCls = "badge badge-warn";
      } else {
        badgeText = lastTest.reason ? String(lastTest.reason).replace(/_/g, " ") : "Needs attention";
        badgeCls = "badge badge-bad";
      }
    }

    const stats = [];
    const okTasks = u.tasks_ok || 0;
    const failTasks = u.tasks_fail || 0;
    const brainCalls = u.brain_calls || 0;
    if (okTasks || failTasks) {
      stats.push(failTasks ? `${okTasks} tasks ok (${failTasks} failed)` : `${okTasks} tasks ok`);
    }
    if (brainCalls) {
      stats.push(`${brainCalls} planner calls`);
    }
    if (cooling && u.rate_limits) {
      stats.push(`${u.rate_limits} limit hit(s)`);
    }

    stack.appendChild(
      el(
        "div",
        { className: "banner" },
        el("div", { className: "row" }, agentChip(ag.name), el("span", { className: badgeCls }, badgeText)),
        el("span", { className: "muted" }, stats.length ? stats.join(" • ") : "No recent activity")
      )
    );
  }
  container.appendChild(stack);
}
