import { api } from "./api.js";
import { clearChildren, confirmDialog, el, renderSafeMarkdown, showToast, statusBadge } from "./ui.js";

export async function renderReportView(container, run, onRefresh) {
  clearChildren(container);
  if (!run) {
    container.appendChild(el("div", { className: "card muted" }, "Select a run to inspect report, files, trace export, and release."));
    return;
  }

  const runId = run.id;
  const actionsCard = el(
    "div",
    { className: "card row" },
    el("strong", null, `${run.title || runId}`),
    statusBadge(run.status),
    el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          try {
            const res = await api.openFolder(runId);
            showToast(`Folder: ${res.path}`, "info");
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Open Project Folder"
    ),
    el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          try {
            const res = await api.verifyTrace(runId);
            showToast(
              res.valid ? `Trace verified (${res.records} records)` : `Invalid: ${res.error}`,
              res.valid ? "ok" : "bad"
            );
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Verify Trace"
    ),
    el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          try {
            const res = await api.exportTrace(runId);
            showToast(`Exported -> ${res.path}`, "ok");
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Export Trace Bundle"
    ),
    el(
      "button",
      {
        className: "btn btn-ok btn-sm",
        type: "button",
        disabled: run.status !== "completed",
        onClick: async () => {
          const confirmed = await confirmDialog(
            "Release integration to main?",
            "This fast-forwards main to match the tested integration branch and writes a release audit event.",
            "Release to main",
            false
          );
          if (!confirmed) return;
          try {
            await api.approve(runId, "release");
            const res = await api.release(runId);
            showToast(`Released to main at ${res.commit || "HEAD"}`, "ok");
            if (onRefresh) await onRefresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Release to main"
    )
  );

  const mdCard = el("div", { className: "card stack" });
  const mdBody = el("div", { className: "stack" }, el("div", { className: "muted" }, "Loading report…"));
  mdCard.appendChild(mdBody);

  const filesCard = el("div", { className: "card stack" });
  const filesBody = el("div", { className: "muted" }, "Loading files…");
  filesCard.appendChild(el("h3", { className: "card-title" }, "Generated Files & Commits"), filesBody);

  container.appendChild(actionsCard);
  container.appendChild(el("div", { className: "mc-grid-two" }, mdCard, filesCard));

  try {
    const rep = await api.getReport(runId);
    renderSafeMarkdown(mdBody, rep.markdown || "# Empty report");
  } catch (err) {
    clearChildren(mdBody);
    mdBody.appendChild(el("div", { className: "muted" }, `Report not generated yet (${err.message}).`));
  }

  try {
    const fdata = await api.getFiles(runId);
    clearChildren(filesBody);
    filesBody.className = "stack";
    filesBody.appendChild(
      el("div", { className: "muted mono" }, `Branch: ${fdata.branch} • ${fdata.project_dir}`)
    );
    filesBody.appendChild(
      el(
        "pre",
        { className: "raw-log" },
        (fdata.files || []).length ? fdata.files.join("\n") : "(no files committed yet)"
      )
    );
    if (fdata.commits?.length) {
      filesBody.appendChild(el("strong", null, "Recent Commits"));
      filesBody.appendChild(el("pre", { className: "raw-log" }, fdata.commits.join("\n")));
    }
  } catch (err) {
    filesBody.textContent = err.message;
  }
}
