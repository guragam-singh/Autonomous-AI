import { api } from "./api.js";
import { clearChildren, confirmDialog, el, showToast, statusBadge, updateOptions } from "./ui.js";

const CHECKLIST_ITEMS = [
  "purpose",
  "users",
  "core_features",
  "tech_stack",
  "data",
  "demo_scope",
  "constraints",
];

export function renderPlannerView(
  container,
  { run, plan, chat, agents, settings, onRefresh, onDuplicateRun, onOpenTask }
) {
  clearChildren(container);
  if (!run) {
    container.appendChild(
      el("div", { className: "card muted" }, "Select or create a run to chat, plan, assign workers, and launch.")
    );
    return;
  }

  const runId = run.id;
  const agentNames = [
    "mock",
    ...(Array.isArray(agents) ? agents.filter((a) => a.found).map((a) => a.name) : []),
  ];

  // Header + Duplicate Run + Workspace summary
  const wsCard = el(
    "div",
    { className: "card row" },
    el(
      "div",
      { className: "stack" },
      el("strong", null, run.title || runId),
      el("span", { className: "muted mono" }, `Folder: ${run.project_dir || run.parent_dir || "(default data/runs)"}`)
    ),
    el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: () => onDuplicateRun && onDuplicateRun(run),
      },
      "Duplicate Run"
    )
  );
  container.appendChild(wsCard);

  // Left: Interview Chat + Readiness + Ask/Research
  const chatStream = el("div", { className: "chat-stream" });
  const msgs = Array.isArray(chat?.messages) ? chat.messages : [];
  if (!msgs.length) {
    chatStream.appendChild(
      el("div", { className: "muted" }, "Describe your project or refinements below to plan with AI.")
    );
  } else {
    for (const m of msgs) {
      chatStream.appendChild(
        el(
          "div",
          { className: `chat-msg ${m.role === "user" ? "user" : "assistant"}` },
          `${m.role === "user" ? "You" : "Planner"}: ${m.content}`
        )
      );
    }
  }

  const checklistGrid = el("div", { className: "checklist-grid" });
  const cl = chat?.checklist || {};
  for (const key of CHECKLIST_ITEMS) {
    const done = Boolean(cl[key]);
    checklistGrid.appendChild(
      el("div", { className: `badge ${done ? "badge-ok" : ""}` }, `${done ? "✓" : "○"} ${key}`)
    );
  }

  const chatInput = el("textarea", {
    className: "textarea",
    placeholder: "Tell the planner about goals, stack, APIs, tests…",
  });
  const sendChatBtn = el(
    "button",
    {
      className: "btn btn-primary btn-sm",
      type: "button",
      onClick: async () => {
        const msg = chatInput.value.trim();
        if (!msg) return;
        sendChatBtn.disabled = true;
        try {
          await api.postChat(runId, msg);
          chatInput.value = "";
          if (onRefresh) await onRefresh();
        } catch (err) {
          showToast(err.message, "bad");
        } finally {
          sendChatBtn.disabled = false;
        }
      },
    },
    "Send Message"
  );

  const genAiBtn = el(
    "button",
    {
      className: "btn btn-ok btn-sm",
      type: "button",
      onClick: async () => {
        genAiBtn.disabled = true;
        try {
          await api.generatePlan(runId, true);
          showToast("AI plan generated", "ok");
          if (onRefresh) await onRefresh();
        } catch (err) {
          showToast(err.message, "bad");
        } finally {
          genAiBtn.disabled = false;
        }
      },
    },
    "Plan with AI"
  );

  const mockPlanBtn = el(
    "button",
    {
      className: "btn btn-sm",
      type: "button",
      onClick: async () => {
        mockPlanBtn.disabled = true;
        try {
          await api.createMockPlan(runId);
          showToast("Demo 3-task plan created", "ok");
          if (onRefresh) await onRefresh();
        } catch (err) {
          showToast(err.message, "bad");
        } finally {
          mockPlanBtn.disabled = false;
        }
      },
    },
    "Create Mock Plan"
  );

  const researchInput = el("input", {
    className: "input",
    type: "text",
    placeholder: "Ask or research project codebase…",
  });
  const researchOut = el("div", { className: "muted" });
  const researchBtn = el(
    "button",
    {
      className: "btn btn-sm",
      type: "button",
      onClick: async () => {
        const q = researchInput.value.trim();
        if (!q) return;
        researchBtn.disabled = true;
        try {
          const res = await api.research(runId, q);
          researchOut.textContent = res.answer || res.summary || JSON.stringify(res);
        } catch (err) {
          showToast(err.message, "bad");
        } finally {
          researchBtn.disabled = false;
        }
      },
    },
    "Research"
  );

  const leftCol = el(
    "div",
    { className: "card stack" },
    el("div", { className: "card-header" }, el("h3", { className: "card-title" }, "Planner Chat"), statusBadge(chat?.ready ? "completed" : "planned")),
    checklistGrid,
    chatStream,
    chatInput,
    el("div", { className: "row" }, sendChatBtn, genAiBtn, mockPlanBtn),
    el("div", { className: "row" }, researchInput, researchBtn),
    researchOut
  );

  // Right: Plan Tasks, Agent Assignment, Extend, Execute Controls
  const tasksCard = el("div", { className: "card stack" });
  tasksCard.appendChild(
    el(
      "div",
      { className: "card-header" },
      el("h3", { className: "card-title" }, plan ? `Plan v${plan.version} (${plan.tasks.length} tasks)` : "Plan Tasks"),
      plan?.flags?.length
        ? el("span", { className: "badge badge-bad" }, `Flags: ${plan.flags.join(", ")}`)
        : plan
        ? el("span", { className: "badge badge-ok" }, "Injection scan clean")
        : null
    )
  );

  const workerSelect = el("select", { className: "select" });
  updateOptions(workerSelect, agentNames, settings?.brain?.startsWith("cli:") ? settings.brain.slice(4) : "mock");

  if (!plan) {
    tasksCard.appendChild(el("div", { className: "muted" }, "Generate an AI plan or mock plan on the left to unlock task assignment & execution."));
  } else {
    const previewBtn = el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          try {
            const res = await api.assignmentPreview(runId, { default_worker: workerSelect.value || "mock" });
            const entries = Object.entries(res.assignment || {});
            for (const [tid, ag] of entries) {
              await api.setTaskAgent(runId, tid, ag);
            }
            showToast(`Assigned ${entries.length} task(s) automatically`, "ok");
            if (onRefresh) await onRefresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Auto-Assign Agents"
    );
    tasksCard.appendChild(el("div", { className: "row" }, previewBtn));

    const table = el("table", { className: "data-table" });
    table.appendChild(
      el(
        "thead",
        null,
        el("tr", null, el("th", null, "Task"), el("th", null, "Tier"), el("th", null, "Agent"), el("th", null, "Deps"), el("th", null, "Status"))
      )
    );
    const tbody = el("tbody");
    for (const t of plan.tasks) {
      const pinSelect = el("select", { className: "select" });
      updateOptions(
        pinSelect,
        [{ value: "", label: "(auto)" }, ...agentNames.map((n) => ({ value: n, label: n }))],
        t.agent || ""
      );
      pinSelect.disabled = run.status === "running";
      pinSelect.addEventListener("change", async () => {
        try {
          await api.setTaskAgent(runId, t.id, pinSelect.value || null);
          showToast(`${t.id} agent -> ${pinSelect.value || "auto"}`, "ok");
          if (onRefresh) await onRefresh();
        } catch (err) {
          showToast(err.message, "bad");
        }
      });

      tbody.appendChild(
        el(
          "tr",
          null,
          el(
            "td",
            null,
            el(
              "button",
              {
                className: "btn btn-sm",
                type: "button",
                onClick: () => onOpenTask && onOpenTask(t.id),
              },
              `${t.id}: ${t.title}`
            ),
            el("div", { className: "muted mono" }, (t.zone || []).join(", "))
          ),
          el("td", null, el("span", { className: "badge" }, t.tier || "standard")),
          el("td", null, pinSelect),
          el("td", { className: "muted" }, (t.depends_on || []).join(", ") || "-"),
          el("td", null, statusBadge(t.status))
        )
      );
    }
    table.appendChild(tbody);
    tasksCard.appendChild(table);

    // Extend plan (change request)
    const extendInput = el("input", {
      className: "input",
      type: "text",
      placeholder: "Add feature / change request (appends tasks at boundary)…",
    });
    const extendBtn = el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          const req = extendInput.value.trim();
          if (!req) return;
          extendBtn.disabled = true;
          try {
            await api.extendPlan(runId, req);
            extendInput.value = "";
            showToast("Plan extended", "ok");
            if (onRefresh) await onRefresh();
          } catch (err) {
            showToast(err.message, "bad");
          } finally {
            extendBtn.disabled = false;
          }
        },
      },
      "Add Feature"
    );
    tasksCard.appendChild(el("div", { className: "row" }, extendInput, extendBtn));

    // Launch controls bar
    const parallelSelect = el("select", { className: "select" });
    updateOptions(
      parallelSelect,
      [
        { value: "1", label: "Sequential (1x)" },
        { value: "2", label: "Parallel (2x)" },
        { value: "3", label: "Parallel (3x)" },
        { value: "4", label: "Parallel (4x)" },
      ],
      String(settings?.max_parallel || 1)
    );

    const scenarioSelect = el("select", { className: "select" });
    updateOptions(
      scenarioSelect,
      ["clean", "test_failure", "scope_violation", "secret_leak", "ask_question", "rate_limit"],
      "clean"
    );

    const reviewChk = el("input", { type: "checkbox" });
    const autoApproveChk = el("input", { type: "checkbox", checked: true });

    const approveBtn = el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          try {
            await api.approve(runId, "plan");
            showToast("Plan approved", "ok");
            if (onRefresh) await onRefresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Approve Plan"
    );

    const runBtn = el(
      "button",
      {
        className: "btn btn-primary",
        type: "button",
        disabled: run.status === "running",
        onClick: async () => {
          if (plan.flags?.length && autoApproveChk.checked) {
            const ok = await confirmDialog(
              "Safety Warning",
              `Plan has injection flags (${plan.flags.join(", ")}). Approve manually first before running.`
            );
            if (!ok) return;
          }
          runBtn.disabled = true;
          try {
            await api.execute(runId, {
              worker: workerSelect.value || "mock",
              scenario: workerSelect.value === "mock" ? scenarioSelect.value : "clean",
              auto_approve: Boolean(autoApproveChk.checked),
              review: Boolean(reviewChk.checked),
              max_parallel: Number(parallelSelect.value || 1),
              auto_assign: true,
            });
            showToast("Execution started", "ok");
            if (onRefresh) await onRefresh();
          } catch (err) {
            showToast(err.message, "bad");
          } finally {
            runBtn.disabled = false;
          }
        },
      },
      run.status === "running" ? "Running…" : "Start Execution"
    );

    const advDetails = el(
      "details",
      null,
      el("summary", { className: "muted" }, "Advanced mock testing scenario & options"),
      el("div", { className: "row" }, el("span", { className: "muted" }, "Scenario:"), scenarioSelect, el("label", { className: "row muted" }, reviewChk, "AI Diff Review"))
    );

    tasksCard.appendChild(
      el(
        "div",
        { className: "card stack" },
        el("div", { className: "row" }, el("span", { className: "muted" }, "Primary Worker:"), workerSelect, el("span", { className: "muted" }, "Parallelism:"), parallelSelect),
        el("div", { className: "row" }, el("label", { className: "row muted" }, autoApproveChk, "Auto-approve clean plan"), approveBtn, runBtn),
        advDetails
      )
    );
  }

  container.appendChild(el("div", { className: "planner-grid" }, leftCol, tasksCard));
}
