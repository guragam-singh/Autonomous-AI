import { api } from "./api.js";
import { agentChip, clearChildren, el, showToast, statusBadge } from "./ui.js";

export async function openSetupWizard(onChanged) {
  const root = document.getElementById("modal-root");
  if (!root) return;

  const close = () => {
    clearChildren(root);
    root.classList.add("hidden");
  };

  clearChildren(root);
  root.appendChild(
    el(
      "div",
      { className: "modal-card stack" },
      el("div", { className: "card-header" }, el("h3", { className: "card-title" }, "Setup Wizard & Agent Registry"), el("button", { className: "btn btn-sm", type: "button", onClick: close }, "Close")),
      el("div", { className: "skeleton" }),
      el("div", { className: "skeleton" })
    )
  );
  root.classList.remove("hidden");

  try {
    const [sysRes, agentsRes, settingsRes, keysRes] = await Promise.all([
      api.systemCheck(),
      api.agents(),
      api.settings(),
      api.keys(),
    ]);

    const body = el("div", { className: "modal-card stack" });
    body.appendChild(
      el(
        "div",
        { className: "card-header" },
        el("h3", { className: "card-title" }, "Setup Wizard, Agents & Settings"),
        el("button", { className: "btn btn-sm", type: "button", onClick: close }, "Close")
      )
    );

    // 1. System Readiness & Auto-Setup
    const checkList = el(
      "div",
      { className: "row" },
      (sysRes.checks || []).map((c) =>
        el("span", { className: `badge ${c.ok ? "badge-ok" : "badge-bad"}`, title: c.detail }, `${c.ok ? "✓" : "✗"} ${c.label}`)
      )
    );
    const autoBtn = el(
      "button",
      {
        className: "btn btn-primary btn-sm",
        type: "button",
        onClick: async () => {
          try {
            await api.startAutoSetup();
            showToast("Auto-setup started in background", "info");
            if (onChanged) await onChanged();
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Run Auto-Setup"
    );
    body.appendChild(el("div", { className: "card stack" }, el("strong", null, "System Readiness"), checkList, el("div", { className: "row" }, autoBtn)));

    // 2. Brain, Parallelism, Efficient Mode, Default Workspace
    const brainOpts = [
      "auto",
      "mock",
      "api",
      ...agentsRes.filter((a) => a.found).map((a) => `cli:${a.name}`),
    ];
    const brainSel = el("select", { className: "select" });
    brainOpts.forEach((b) => brainSel.appendChild(el("option", { value: b, selected: settingsRes.brain === b }, b)));

    const parallelSel = el("select", { className: "select" });
    [1, 2, 3, 4].forEach((n) =>
      parallelSel.appendChild(el("option", { value: String(n), selected: (settingsRes.max_parallel || 1) === n }, `${n} concurrent lane(s)`))
    );

    const effChk = el("input", { type: "checkbox", checked: Boolean(settingsRes.efficient_mode) });
    const parentInput = el("input", {
      className: "input",
      type: "text",
      value: settingsRes.default_parent_dir || "",
      placeholder: "Optional default parent directory for projects…",
    });
    const pickDirBtn = el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          try {
            const res = await api.pickFolder();
            if (res.path) parentInput.value = res.path;
          } catch (err) {
            showToast(err.message, "warn");
          }
        },
      },
      "Browse"
    );
    const saveSettingsBtn = el(
      "button",
      {
        className: "btn btn-ok btn-sm",
        type: "button",
        onClick: async () => {
          try {
            await api.updateSettings({
              setup_complete: true,
              brain: brainSel.value,
              max_parallel: Number(parallelSel.value),
              efficient_mode: Boolean(effChk.checked),
              default_parent_dir: parentInput.value.trim() || null,
            });
            showToast("Settings saved", "ok");
            if (onChanged) await onChanged();
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Save Settings"
    );

    body.appendChild(
      el(
        "div",
        { className: "card stack" },
        el("strong", null, "AI Brain & Execution Settings"),
        el("div", { className: "row" }, el("span", { className: "muted" }, "Brain:"), brainSel, el("span", { className: "muted" }, "Max Parallel:"), parallelSel),
        el("div", { className: "row" }, el("label", { className: "row muted" }, effChk, "Efficient Tier Models")),
        el("div", { className: "row" }, parentInput, pickDirBtn, saveSettingsBtn)
      )
    );

    // 3. Agents Registry + Live Model Refresh + Smoke Test
    const agentsCard = el("div", { className: "card stack" }, el("strong", null, "Coding Agent CLIs & Smoke Tests"));
    for (const ag of agentsRes) {
      const testOut = el("span", { className: "muted" }, ag.last_test ? `${ag.last_test.ok ? "OK" : ag.last_test.reason || "FAIL"} (${ag.last_test.seconds}s)` : "not tested");
      const modelsOut = el("span", { className: "muted" }, "");
      const testBtn = el(
        "button",
        {
          className: "btn btn-sm",
          type: "button",
          disabled: !ag.found,
          onClick: async () => {
            testBtn.disabled = true;
            testOut.textContent = "running live test…";
            try {
              const res = await api.testAgent(ag.name, { background: false, use_profile: false, brain: true });
              testOut.textContent = res.ok ? `OK (${res.seconds}s)` : `${res.reason}: ${res.hint || ""}`;
              if (onChanged) await onChanged();
            } catch (err) {
              testOut.textContent = err.message;
            } finally {
              testBtn.disabled = false;
            }
          },
        },
        "Test Agent"
      );
      const modelsBtn = el(
        "button",
        {
          className: "btn btn-sm",
          type: "button",
          disabled: !ag.found,
          onClick: async () => {
            modelsOut.textContent = "loading…";
            try {
              const cat = await api.agentModels(ag.name, true);
              modelsOut.textContent = `${(cat.models || []).length} live models`;
            } catch (err) {
              modelsOut.textContent = err.message;
            }
          },
        },
        "Models"
      );
      agentsCard.appendChild(
        el(
          "div",
          { className: "banner" },
          el("div", { className: "stack" }, el("div", { className: "row" }, agentChip(ag.name), statusBadge(ag.found ? "completed" : "stopped"), testOut), modelsOut),
          el("div", { className: "row" }, modelsBtn, testBtn)
        )
      );
    }
    body.appendChild(agentsCard);

    // 4. API Keys Pool
    const providerSel = el("select", { className: "select" });
    ["gemini", "groq", "openrouter", "cerebras"].forEach((p) => providerSel.appendChild(el("option", { value: p }, p)));
    const keyInput = el("input", { className: "input", type: "password", placeholder: "Paste API key (stored in data/keys.json)…" });
    const addKeyBtn = el(
      "button",
      {
        className: "btn btn-sm btn-primary",
        type: "button",
        onClick: async () => {
          const val = keyInput.value.trim();
          if (!val) return;
          try {
            await api.addKey({ provider: providerSel.value, api_key: val });
            keyInput.value = "";
            showToast("API key added", "ok");
            openSetupWizard(onChanged);
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Add Key"
    );
    const keysList = el("div", { className: "stack" });
    for (const k of keysRes || []) {
      keysList.appendChild(
        el(
          "div",
          { className: "banner" },
          el("span", null, `${k.provider} (${k.key_hint}) — ${k.state}`),
          k.source !== "env"
            ? el(
                "button",
                {
                  className: "btn btn-sm btn-danger",
                  type: "button",
                  onClick: async () => {
                    await api.deleteKey(k.id);
                    openSetupWizard(onChanged);
                  },
                },
                "Delete"
              )
            : el("span", { className: "muted" }, "env")
        )
      );
    }
    body.appendChild(el("div", { className: "card stack" }, el("strong", null, "Optional API Key Pool"), el("div", { className: "row" }, providerSel, keyInput, addKeyBtn), keysList));

    clearChildren(root);
    root.appendChild(body);
  } catch (err) {
    clearChildren(root);
    root.appendChild(
      el(
        "div",
        { className: "modal-card stack" },
        el("div", { className: "banner banner-bad" }, err.message),
        el("button", { className: "btn btn-sm", type: "button", onClick: close }, "Close")
      )
    );
  }
}
