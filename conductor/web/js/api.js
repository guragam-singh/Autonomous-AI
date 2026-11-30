// Safe API client sending X-Conductor CSRF header on all requests.

const clientErrorTimestamps = [];

function extractErrorMessage(data, fallback) {
  if (!data) return fallback;
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail
      .map((item) => {
        const loc = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
        return loc ? `${loc}: ${item.msg}` : item.msg;
      })
      .join("; ");
  }
  return fallback;
}

export async function apiRequest(method, url, body) {
  const headers = { "X-Conductor": "1" };
  const opts = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(url, opts);
  } catch {
    throw new Error("Network error contacting Flow-Work server.");
  }
  if (resp.status === 204) {
    return null;
  }
  const data = await resp.json().catch(() => null);
  if (!resp.ok) {
    throw new Error(extractErrorMessage(data, `Request failed (${resp.status})`));
  }
  return data;
}

export function reportClientError(message, source, line, stack) {
  const cleanMsg = String(message || "Unknown UI error").slice(0, 500);
  const now = Date.now();
  while (clientErrorTimestamps.length > 0 && now - clientErrorTimestamps[0] > 60000) {
    clientErrorTimestamps.shift();
  }
  if (clientErrorTimestamps.length >= 5) {
    return;
  }
  clientErrorTimestamps.push(now);
  fetch("/api/client-error", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Conductor": "1" },
    body: JSON.stringify({
      message: cleanMsg,
      source: String(source || "").slice(0, 500),
      line: typeof line === "number" ? line : null,
      stack: String(stack || "").slice(0, 2000),
    }),
  }).catch(() => {});
}

export const api = {
  health: () => apiRequest("GET", "/api/health"),
  status: () => apiRequest("GET", "/api/status"),
  heartbeat: () => apiRequest("GET", "/api/heartbeat"),
  shutdown: () => apiRequest("POST", "/api/shutdown"),
  stop: (reason = "Stop button") => apiRequest("POST", "/api/stop", { reason }),
  resume: () => apiRequest("POST", "/api/resume"),
  systemCheck: () => apiRequest("GET", "/api/system-check"),
  settings: () => apiRequest("GET", "/api/settings"),
  updateSettings: (patch) => apiRequest("PATCH", "/api/settings", patch),
  brain: () => apiRequest("GET", "/api/brain"),
  askBrain: (question, run_id = null) => apiRequest("POST", "/api/brain/ask", { question, run_id }),
  agents: () => apiRequest("GET", "/api/agents"),
  scanPath: () => apiRequest("GET", "/api/agents/scan-path"),
  agentModels: (name, refresh = false) =>
    apiRequest("GET", `/api/agents/${encodeURIComponent(name)}/models?refresh=${refresh ? 1 : 0}`),
  testAgent: (name, payload) =>
    apiRequest("POST", `/api/agents/${encodeURIComponent(name)}/test`, payload),
  testAgentStatus: (name) =>
    apiRequest("GET", `/api/agents/${encodeURIComponent(name)}/test/status`),
  addCustomAgent: (entry) => apiRequest("POST", "/api/agents/custom", entry),
  removeCustomAgent: (name) => apiRequest("DELETE", `/api/agents/custom/${encodeURIComponent(name)}`),
  startAutoSetup: () => apiRequest("POST", "/api/setup/auto"),
  autoSetupStatus: () => apiRequest("GET", "/api/setup/auto"),
  keys: () => apiRequest("GET", "/api/keys"),
  addKey: (payload) => apiRequest("POST", "/api/keys", payload),
  testKey: (id) => apiRequest("POST", `/api/keys/${encodeURIComponent(id)}/test`),
  deleteKey: (id) => apiRequest("DELETE", `/api/keys/${encodeURIComponent(id)}`),
  usage: (days = 14) => apiRequest("GET", `/api/usage?days=${days}`),
  browseWorkspace: (path) =>
    apiRequest("GET", `/api/workspace/browse${path ? `?path=${encodeURIComponent(path)}` : ""}`),
  pickFolder: () => apiRequest("POST", "/api/workspace/pick-folder"),

  listRuns: () => apiRequest("GET", "/api/runs"),
  createRun: (payload) => apiRequest("POST", "/api/runs", payload),
  getRun: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}`),
  setWorkspace: (runId, payload) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/workspace`, payload),
  getChat: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}/chat`),
  postChat: (runId, message) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/chat`, { message }),
  research: (runId, question) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/research`, { question }),
  getPlan: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}/plan`),
  generatePlan: (runId, force = false) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/plan/generate`, { force }),
  extendPlan: (runId, request) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/plan/extend`, { request }),
  assignmentPreview: (runId, payload) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/assignment-preview`, payload || {}),
  setTaskAgent: (runId, taskId, agent) =>
    apiRequest(
      "PUT",
      `/api/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}/agent`,
      { agent }
    ),
  approve: (runId, gate) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/approve`, { gate }),
  execute: (runId, payload) =>
    apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/execute`, payload),
  release: (runId) => apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/release`),
  appStatus: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}/app-status`),
  launchApp: (runId) => apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/launch`),
  stopApp: (runId) => apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/stop-app`),
  getReport: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}/report`),
  getFiles: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}/files`),
  openFolder: (runId) => apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/open-folder`),
  getTrace: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}/trace`),
  verifyTrace: (runId) => apiRequest("GET", `/api/runs/${encodeURIComponent(runId)}/trace/verify`),
  exportTrace: (runId) => apiRequest("POST", `/api/runs/${encodeURIComponent(runId)}/export-trace`),
  getTaskDetail: (runId, taskId) =>
    apiRequest(
      "GET",
      `/api/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}`
    ),
};
