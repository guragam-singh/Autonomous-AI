import { agentHueClass, clearChildren, el, svgEl } from "./ui.js";

function computeDepths(tasks) {
  const byId = new Map(tasks.map((t) => [t.id, t]));
  const memo = new Map();

  function depth(id, visiting = new Set()) {
    if (memo.has(id)) return memo.get(id);
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const task = byId.get(id);
    if (!task || !Array.isArray(task.depends_on) || !task.depends_on.length) {
      memo.set(id, 0);
      return 0;
    }
    const maxDep = Math.max(
      ...task.depends_on.map((dep) => depth(dep, visiting) + 1)
    );
    memo.set(id, maxDep);
    return maxDep;
  }

  for (const t of tasks) depth(t.id);
  return memo;
}

export function renderTaskFlow(container, state, onSelectTask) {
  clearChildren(container);
  const tasks = Object.values(state?.tasksById || {});
  if (!tasks.length) {
    container.appendChild(
      el("div", { className: "muted" }, "No plan generated yet. Switch to Plan & Interview to generate tasks.")
    );
    return;
  }

  const depths = computeDepths(tasks);
  const columns = new Map();
  for (const t of tasks) {
    const col = depths.get(t.id) || 0;
    if (!columns.has(col)) columns.set(col, []);
    columns.get(col).push(t);
  }

  const nodeW = 196;
  const nodeH = 74;
  const gapX = 56;
  const gapY = 20;
  const pad = 16;

  const colCount = Math.max(...columns.keys()) + 1;
  const maxRows = Math.max(...Array.from(columns.values()).map((c) => c.length));
  const width = pad * 2 + colCount * nodeW + Math.max(0, colCount - 1) * gapX;
  const height = pad * 2 + maxRows * nodeH + Math.max(0, maxRows - 1) * gapY;

  const coords = new Map();
  for (const [colIdx, colTasks] of columns.entries()) {
    colTasks.forEach((t, rowIdx) => {
      coords.set(t.id, {
        x: pad + colIdx * (nodeW + gapX),
        y: pad + rowIdx * (nodeH + gapY),
      });
    });
  }

  const svg = svgEl("svg", {
    class: "dag-svg",
    viewBox: `0 0 ${width} ${height}`,
    width: String(width),
    height: String(height),
    role: "img",
    "aria-label": "Task dependency graph",
  });

  // Edges first
  for (const t of tasks) {
    const dst = coords.get(t.id);
    if (!dst) continue;
    for (const depId of t.depends_on || []) {
      const src = coords.get(depId);
      if (!src) continue;
      const x1 = src.x + nodeW;
      const y1 = src.y + nodeH / 2;
      const x2 = dst.x;
      const y2 = dst.y + nodeH / 2;
      const cx = (x1 + x2) / 2;
      svg.appendChild(
        svgEl("path", {
          class: "dag-edge",
          d: `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`,
        })
      );
    }
  }

  // Nodes
  for (const t of tasks) {
    const pos = coords.get(t.id);
    if (!pos) continue;
    const status = String(t.status || "planned").toLowerCase();
    const agent = t.agent || "auto";
    const g = svgEl("g", {
      class: `dag-node state-${status} ${agentHueClass(agent)}`,
      transform: `translate(${pos.x}, ${pos.y})`,
      tabindex: "0",
      role: "button",
      "aria-label": `${t.id} ${t.title} (${status})`,
    });
    g.addEventListener("click", () => onSelectTask && onSelectTask(t.id));
    g.addEventListener("keydown", (evt) => {
      if (evt.key === "Enter" || evt.key === " ") {
        evt.preventDefault();
        if (onSelectTask) onSelectTask(t.id);
      }
    });

    const titleText = t.title.length > 22 ? `${t.title.slice(0, 21)}…` : t.title;
    g.appendChild(svgEl("rect", { class: "dag-node-box", width: nodeW, height: nodeH }));
    g.appendChild(
      svgEl("circle", {
        cx: 16,
        cy: 18,
        r: 5,
        fill: `hsl(var(--agent-hue) 76% 56%)`,
      })
    );
    g.appendChild(
      svgEl("text", { class: "dag-node-title", x: 28, y: 22 }, `${t.id} ${titleText}`)
    );
    g.appendChild(
      svgEl("text", { class: "dag-node-meta", x: 14, y: 43 }, `${t.role} • ${t.tier || "standard"}`)
    );
    g.appendChild(
      svgEl(
        "text",
        { class: "dag-node-meta", x: 14, y: 61 },
        `${status} | ${agent} | att:${t.attempts || 0}`
      )
    );
    svg.appendChild(g);
  }

  const wrap = el("div", { className: "dag-wrap" }, svg);
  container.appendChild(wrap);
}
