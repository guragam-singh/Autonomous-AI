import { agentChip, agentHueClass, clearChildren, el } from "./ui.js";

function parseMs(ts) {
  if (!ts) return null;
  const n = Date.parse(ts);
  return Number.isNaN(n) ? null : n;
}

export function renderAgentLanes(container, state, onSelectTask) {
  clearChildren(container);
  const spans = Array.isArray(state?.spans) ? state.spans : [];
  if (!spans.length) {
    container.appendChild(
      el("div", { className: "muted" }, "Agent timeline lanes appear once task execution starts.")
    );
    return;
  }

  const times = spans
    .flatMap((s) => [parseMs(s.startTs), parseMs(s.endTs)])
    .filter((v) => v !== null);
  const minTs = times.length ? Math.min(...times) : Date.now();
  const maxTs = Math.max(minTs + 1000, ...(times.length ? times : [minTs + 1000]));
  const totalSpan = Math.max(1000, maxTs - minTs);

  const byAgent = new Map();
  for (const s of spans) {
    const ag = s.agent || "worker";
    if (!byAgent.has(ag)) byAgent.set(ag, []);
    byAgent.get(ag).push(s);
  }

  const list = el("div", { className: "lanes-list" });
  for (const [agentName, items] of byAgent.entries()) {
    const track = el("div", { className: "lane-track" });
    for (const sp of items) {
      const sMs = parseMs(sp.startTs) ?? minTs;
      const eMs = parseMs(sp.endTs) ?? maxTs;
      const leftPct = Math.max(0, Math.min(96, ((sMs - minTs) / totalSpan) * 100));
      const widthPct = Math.max(4, Math.min(100 - leftPct, ((eMs - sMs) / totalSpan) * 100));
      const bar = el(
        "button",
        {
          type: "button",
          className: `lane-bar ${agentHueClass(agentName)} status-${sp.status || "ok"}`,
          title: `${sp.taskId} attempt #${sp.attempt} (${sp.status})`,
          onClick: () => onSelectTask && onSelectTask(sp.taskId),
        },
        `${sp.taskId} #${sp.attempt}`
      );
      bar.style.setProperty("--bar-left", `${leftPct.toFixed(1)}%`);
      bar.style.setProperty("--bar-width", `${widthPct.toFixed(1)}%`);
      track.appendChild(bar);
    }
    list.appendChild(
      el(
        "div",
        { className: "lane-row" },
        el("div", null, agentChip(agentName)),
        track
      )
    );
  }
  container.appendChild(list);
}
