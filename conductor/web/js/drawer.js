import { api } from "./api.js";
import { describeEventClient } from "./feed.js";
import { agentChip, clearChildren, el, formatClock, showToast, statusBadge } from "./ui.js";

export async function openTaskDrawer(runId, taskId, agentNames = [], onUpdated = null) {
  const root = document.getElementById("drawer-root");
  if (!root || !runId || !taskId) return;

  clearChildren(root);
  root.appendChild(
    el(
      "div",
      { className: "drawer-panel" },
      el(
        "div",
        { className: "card-header" },
        el("h3", { className: "card-title" }, `Inspecting ${taskId}…`),
        el("button", { className: "btn btn-sm", type: "button", onClick: closeTaskDrawer }, "Close")
      ),
      el("div", { className: "skeleton" }),
      el("div", { className: "skeleton" })
    )
  );
  root.classList.remove("hidden");

  try {
    const detail = await api.getTaskDetail(runId, taskId);
    const task = detail.task;
    const select = el(
      "select",
      { className: "select" },
      el("option", { value: "" }, "(auto)"),
      ...agentNames.map((n) => el("option", { value: n, selected: task.agent === n }, n))
    );
    const saveAgentBtn = el(
      "button",
      {
        className: "btn btn-sm btn-primary",
        type: "button",
        onClick: async () => {
          try {
            await api.setTaskAgent(runId, taskId, select.value || null);
            showToast(`Updated ${taskId} agent`, "ok");
            if (onUpdated) onUpdated();
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Pin Agent"
    );

    const eventsList = el("div", { className: "feed-list" });
    for (const ev of detail.events || []) {
      const [sev, title, msg] = describeEventClient(ev);
      eventsList.appendChild(
        el(
          "div",
          { className: "feed-item" },
          el("span", { className: `feed-dot sev-${sev}` }),
          el("span", { className: "muted mono" }, formatClock(ev.ts)),
          el("div", null, el("strong", null, title), msg ? el("div", { className: "muted" }, msg) : null)
        )
      );
    }

    clearChildren(root);
    root.appendChild(
      el(
        "div",
        { className: "drawer-panel" },
        el(
          "div",
          { className: "card-header" },
          el("div", { className: "row" }, el("h3", { className: "card-title" }, `${task.id}: ${task.title}`), statusBadge(task.status)),
          el("button", { className: "btn btn-sm", type: "button", onClick: closeTaskDrawer }, "Close")
        ),
        el("div", { className: "row" }, agentChip(task.agent || "auto"), el("span", { className: "badge" }, `role: ${task.role}`), el("span", { className: "badge" }, `tier: ${task.tier}`), el("span", { className: "badge" }, `attempts: ${task.attempts}`)),
        el("div", { className: "card stack" }, el("strong", null, "Assign Worker Override"), el("div", { className: "row" }, select, saveAgentBtn)),
        el("div", { className: "card stack" }, el("strong", null, "Allowed Zone Paths"), el("div", { className: "mono muted" }, (task.zone || []).join(", "))),
        el("div", { className: "card stack" }, el("strong", null, "Definition of Done"), el("ul", null, (task.definition_of_done || []).map((d) => el("li", null, d)))),
        el("div", { className: "card stack" }, el("strong", null, `Changed Files on branch agent/${task.id}`), detail.diff_files?.length ? el("pre", { className: "raw-log" }, detail.diff_files.join("\n")) : el("div", { className: "muted" }, "No diff commits yet.")),
        el("div", { className: "card stack" }, el("strong", null, "Task Trace Events"), eventsList),
        detail.log_tail ? el("div", { className: "card stack" }, el("strong", null, "Redacted Worker Log Tail"), el("pre", { className: "raw-log" }, detail.log_tail)) : null
      )
    );
  } catch (err) {
    clearChildren(root);
    root.appendChild(
      el(
        "div",
        { className: "drawer-panel" },
        el("div", { className: "card-header" }, el("h3", { className: "card-title" }, `Task ${taskId}`), el("button", { className: "btn btn-sm", type: "button", onClick: closeTaskDrawer }, "Close")),
        el("div", { className: "banner banner-bad" }, err.message)
      )
    );
  }
}

export function closeTaskDrawer() {
  const root = document.getElementById("drawer-root");
  if (!root) return;
  clearChildren(root);
  root.classList.add("hidden");
}
