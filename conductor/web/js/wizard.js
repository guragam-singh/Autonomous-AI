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
    const autoStatusEl = el("div", { className: "muted" }, "");
    let autoPollTimer = null;
    const stopAutoPoll = () => {
      if (autoPollTimer) {
        clearInterval(autoPollTimer);
        autoPollTimer = null;
      }
    };
    const renderAutoSteps = (st) => {
      const steps = Array.isArray(st?.steps) ? st.steps : [];
      if (!steps.length) {
        autoStatusEl.textContent = st?.running ? "Analyzing CLIs and models..." : "";
        return;
      }
      const summary = steps
        .filter((s) => s.status !== "pending")
        .map((s) => `${s.agent || "brain"}:${s.step}=${s.status}${s.detail ? ` (${s.detail})` : ""}`)
        .join(" • ");
      autoStatusEl.textContent = summary || "Analyzing CLIs and models...";
    };
    const autoBtn = el(
      "button",
      {
        className: "btn btn-primary btn-sm",
        type: "button",
        onClick: async () => {
          autoBtn.disabled = true;
          autoStatusEl.textContent = "Analyzing CLIs and discovering available models...";
          try {
            await api.startAutoSetup();
            showToast("Analyzing CLIs & models...", "info");
            stopAutoPoll();
            autoPollTimer = setInterval(async () => {
              if (!document.body.contains(body)) {
                stopAutoPoll();
                return;
              }
              try {
                const st = await api.autoSetupStatus();
                renderAutoSteps(st);
                if (!st.running) {
                  stopAutoPoll();
                  showToast("Auto-setup complete — select your preferred CLI models below", "ok");
                  if (onChanged) await onChanged();
                  openSetupWizard(onChanged);
                }
              } catch {
                stopAutoPoll();
                autoBtn.disabled = false;
              }
            }, 1200);
          } catch (err) {
            autoBtn.disabled = false;
            showToast(err.message, "bad");
          }
        },
      },
      "Run Auto-Setup"
    );
    body.appendChild(el("div", { className: "card stack" }, el("strong", null, "System Readiness"), checkList, el("div", { className: "row" }, autoBtn), autoStatusEl));

    // 2. Brain, Parallelism, Efficient Mode, Default Workspace
    const brainOpts = [
      "auto",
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

    // 3. Agents Registry + Live Model Selection + Smoke Test
    const modelProfiles = settingsRes.model_profiles || {};
    const agentsCard = el("div", { className: "card stack" }, el("strong", null, "Coding Agent CLIs & Model Selection"));
    for (const ag of agentsRes) {
      const testOut = el("span", { className: "muted" }, ag.last_test ? `${ag.last_test.ok ? "OK" : ag.last_test.reason || "FAIL"} (${ag.last_test.seconds}s)` : "not tested");
      const modelsOut = el("span", { className: "muted" }, "");

      const existingProf = modelProfiles[ag.name] || {};
      let selectedModel =
        existingProf.standard?.model ||
        existingProf.strong?.model ||
        existingProf.cheap?.model ||
        "";

      const modelSel = el("select", {
        className: "select",
        disabled: !ag.found,
        onChange: async () => {
          customModelInput.value = modelSel.value || "";
          await saveAgentModel(modelSel.value);
        },
      });

      const populateModelOptions = (modelsList) => {
        clearChildren(modelSel);
        modelSel.appendChild(el("option", { value: "" }, "Auto / CLI Default"));
        const seen = new Set([""]);
        const items = Array.isArray(modelsList) ? modelsList : [];
        for (const m of items) {
          const mId = typeof m === "string" ? m : m?.id || m?.name || "";
          if (!mId || seen.has(mId)) continue;
          seen.add(mId);
          const mLabel = typeof m === "object" && m?.label && m.label !== mId ? `${m.label} (${mId})` : mId;
          modelSel.appendChild(el("option", { value: mId }, mLabel));
        }
        if (selectedModel && !seen.has(selectedModel)) {
          modelSel.appendChild(el("option", { value: selectedModel }, selectedModel));
        }
        modelSel.value = selectedModel || "";
      };

      const saveAgentModel = async (chosenRaw) => {
        const chosen = chosenRaw ? String(chosenRaw).trim() : null;
        selectedModel = chosen || "";
        const prevEff = existingProf.standard?.effort ?? null;
        try {
          await api.updateSettings({
            model_profiles: {
              [ag.name]: {
                cheap: { model: chosen, effort: existingProf.cheap?.effort ?? prevEff },
                standard: { model: chosen, effort: prevEff },
                strong: { model: chosen, effort: existingProf.strong?.effort ?? prevEff },
              },
            },
          });
          showToast(`${ag.name} model set to ${chosen || "CLI Default"}`, "ok");
          if (onChanged) await onChanged();
        } catch (err) {
          showToast(err.message, "bad");
        }
      };

      const customModelInput = el("input", {
        className: "input",
        type: "text",
        value: selectedModel,
        placeholder: "Or type custom model ID…",
      });
      const saveCustomBtn = el(
        "button",
        {
          className: "btn btn-sm",
          type: "button",
          disabled: !ag.found,
          onClick: async () => {
            await saveAgentModel(customModelInput.value);
            populateModelOptions(lastModelsList);
          },
        },
        "Use Model"
      );
      let lastModelsList = [];

      populateModelOptions([]);
      if (ag.found) {
        modelsOut.textContent = "Loading available models…";
        api
          .agentModels(ag.name, false)
          .then((cat) => {
            lastModelsList = cat?.models || [];
            populateModelOptions(lastModelsList);
            if (lastModelsList.length) {
              modelsOut.textContent = `${lastModelsList.length} available model(s)`;
            } else {
              modelsOut.textContent = cat?.error || "No model list reported — you can type a custom model ID below";
            }
          })
          .catch((err) => {
            modelsOut.textContent = err?.message || "Failed to load models";
          });
      }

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
            modelsOut.textContent = "scanning models…";
            try {
              const cat = await api.agentModels(ag.name, true);
              lastModelsList = cat?.models || [];
              populateModelOptions(lastModelsList);
              modelsOut.textContent = lastModelsList.length
                ? `${lastModelsList.length} live model(s) found`
                : cat?.error || "No model list reported by CLI";
            } catch (err) {
              modelsOut.textContent = err.message;
            }
          },
        },
        "Refresh Models"
      );
      const modelRow = ag.found
        ? el(
            "div",
            { className: "stack" },
            el("div", { className: "row" }, el("span", { className: "muted" }, "Model:"), modelSel),
            el("div", { className: "row" }, customModelInput, saveCustomBtn)
          )
        : null;
      agentsCard.appendChild(
        el(
          "div",
          { className: "banner" },
          el(
            "div",
            { className: "stack" },
            el("div", { className: "row" }, agentChip(ag.name), statusBadge(ag.found ? "completed" : "stopped"), testOut),
            modelRow,
            modelsOut
          ),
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
