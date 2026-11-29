// Pure DOM helpers, formatting, stability utilities, toasts, and accessible modals.
// All text content and markup built exclusively via createElement, createElementNS, and textContent.

export function clearChildren(node) {
  while (node && node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, val] of Object.entries(attrs)) {
      if (val === null || val === undefined || val === false) continue;
      if (key === "className") {
        node.className = String(val);
      } else if (key === "dataset" && typeof val === "object") {
        for (const [dk, dv] of Object.entries(val)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
      } else if (key.startsWith("on") && typeof val === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), val);
      } else if (key === "checked" || key === "disabled" || key === "selected") {
        node[key] = Boolean(val);
      } else if (key === "value") {
        node.value = String(val);
      } else {
        node.setAttribute(key, val === true ? "" : String(val));
      }
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    if (child instanceof Node) {
      node.appendChild(child);
    } else {
      node.appendChild(document.createTextNode(String(child)));
    }
  }
  return node;
}

export function svgEl(tag, attrs, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== null && v !== undefined) node.setAttribute(k, String(v));
    }
  }
  for (const child of children.flat()) {
    if (child instanceof Node) {
      node.appendChild(child);
    } else if (child !== null && child !== undefined) {
      node.appendChild(document.createTextNode(String(child)));
    }
  }
  return node;
}

// Required DOM stability helpers: avoid breaking focused controls on polling updates.
export function setIfChanged(node, text) {
  if (!node) return;
  const next = String(text ?? "");
  if (node.textContent !== next) {
    node.textContent = next;
  }
}

export function updateOptions(selectEl, items, selectedValue) {
  if (!selectEl || document.activeElement === selectEl) {
    return;
  }
  const normalized = items.map((item) =>
    typeof item === "string"
      ? { value: item, label: item }
      : { value: String(item.value ?? ""), label: String(item.label ?? item.value ?? "") }
  );
  const current = Array.from(selectEl.options).map((o) => `${o.value}::${o.textContent}`);
  const desired = normalized.map((o) => `${o.value}::${o.label}`);
  const needsRebuild =
    current.length !== desired.length || current.some((v, idx) => v !== desired[idx]);
  if (needsRebuild) {
    clearChildren(selectEl);
    for (const item of normalized) {
      selectEl.appendChild(el("option", { value: item.value }, item.label));
    }
  }
  if (selectedValue !== undefined && selectEl.value !== String(selectedValue)) {
    selectEl.value = String(selectedValue);
  }
}

export function agentHueClass(name) {
  const s = String(name || "auto");
  let hash = 0;
  for (let i = 0; i < s.length; i += 1) {
    hash = (hash * 31 + s.charCodeAt(i)) >>> 0;
  }
  return `agent-hue-${hash % 8}`;
}

export function agentChip(name) {
  const label = name || "auto";
  return el(
    "span",
    { className: `agent-chip ${agentHueClass(label)}` },
    el("span", { className: "agent-dot" }),
    label
  );
}

export function statusBadge(status) {
  const clean = String(status || "unknown").toLowerCase();
  return el("span", { className: `badge badge-${clean}` }, clean);
}

export function formatClock(isoTs) {
  if (!isoTs || !String(isoTs).includes("T")) return "--:--:--";
  return String(isoTs).split("T")[1].replace("Z", "").split(".")[0].slice(0, 8);
}

export function showToast(message, kind = "info") {
  const stack = document.getElementById("toast-stack");
  if (!stack) return;
  const item = el("div", { className: `toast ${kind}` }, String(message));
  stack.appendChild(item);
  setTimeout(() => {
    item.remove();
  }, 4200);
}

export function confirmDialog(title, message, confirmLabel = "Confirm", danger = false) {
  const root = document.getElementById("modal-root");
  if (!root) return Promise.resolve(false);
  return new Promise((resolve) => {
    const close = (result) => {
      clearChildren(root);
      root.classList.add("hidden");
      resolve(result);
    };
    clearChildren(root);
    root.appendChild(
      el(
        "div",
        { className: "modal-card" },
        el("div", { className: "card-header" }, el("h3", { className: "card-title" }, title)),
        el("p", null, message),
        el(
          "div",
          { className: "row" },
          el(
            "button",
            {
              className: danger ? "btn btn-danger" : "btn btn-primary",
              type: "button",
              onClick: () => close(true),
            },
            confirmLabel
          ),
          el(
            "button",
            { className: "btn", type: "button", onClick: () => close(false) },
            "Cancel"
          )
        )
      )
    );
    root.classList.remove("hidden");
  });
}

export function renderSafeMarkdown(container, markdown) {
  clearChildren(container);
  const lines = String(markdown || "").replace(/\r\n/g, "\n").split("\n");
  let listNode = null;
  let codeLines = null;
  let tableRows = null;

  const flushList = () => {
    if (listNode) {
      container.appendChild(listNode);
      listNode = null;
    }
  };
  const flushTable = () => {
    if (!tableRows || !tableRows.length) return;
    const table = el("table", { className: "data-table" });
    tableRows.forEach((cells, idx) => {
      if (idx === 1 && cells.every((c) => /^[-:\s]+$/.test(c))) return;
      const tr = el(
        "tr",
        null,
        cells.map((c) => el(idx === 0 ? "th" : "td", null, c.trim()))
      );
      table.appendChild(tr);
    });
    container.appendChild(table);
    tableRows = null;
  };

  for (const raw of lines) {
    if (raw.trim().startsWith("```")) {
      flushList();
      flushTable();
      if (codeLines === null) {
        codeLines = [];
      } else {
        container.appendChild(el("pre", { className: "raw-log" }, codeLines.join("\n")));
        codeLines = null;
      }
      continue;
    }
    if (codeLines !== null) {
      codeLines.push(raw);
      continue;
    }
    const trimmed = raw.trim();
    if (!trimmed) {
      flushList();
      flushTable();
      continue;
    }
    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      flushList();
      if (!tableRows) tableRows = [];
      tableRows.push(trimmed.slice(1, -1).split("|"));
      continue;
    }
    flushTable();
    if (trimmed.startsWith("### ")) {
      flushList();
      container.appendChild(el("h4", null, trimmed.slice(4)));
    } else if (trimmed.startsWith("## ")) {
      flushList();
      container.appendChild(el("h3", null, trimmed.slice(3)));
    } else if (trimmed.startsWith("# ")) {
      flushList();
      container.appendChild(el("h2", null, trimmed.slice(2)));
    } else if (trimmed.startsWith("- ") || trimmed.startsWith("* ")) {
      if (!listNode) listNode = el("ul");
      listNode.appendChild(el("li", null, trimmed.slice(2)));
    } else {
      flushList();
      container.appendChild(el("p", null, raw));
    }
  }
  flushList();
  flushTable();
  if (codeLines !== null) {
    container.appendChild(el("pre", { className: "raw-log" }, codeLines.join("\n")));
  }
}
