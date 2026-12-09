const DEV_CONFIG_KEY = "moss.dev.config";
const browserConfigs = new WeakMap();

function localApiOrigin(value) {
  const url = new URL(value);
  if (
    !["http:", "https:"].includes(url.protocol) ||
    !["127.0.0.1", "localhost", "[::1]"].includes(url.hostname) ||
    url.username || url.password || url.pathname !== "/" || url.search || url.hash
  ) {
    throw new Error("底盘地址必须是本机 HTTP API origin");
  }
  return url.origin;
}

export async function loadConfig() {
  if (window.moss?.getConfig) return window.moss.getConfig();

  const fragment = new URLSearchParams(window.location.hash.slice(1));
  let temporary = browserConfigs.get(window);
  if (fragment.has("mossApi") || fragment.has("mossToken")) {
    const [apiBase, token] = [fragment.get("mossApi"), fragment.get("mossToken")];
    fragment.delete("mossApi");
    fragment.delete("mossToken");
    const rest = fragment.toString();
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${rest ? `#${rest}` : ""}`);
    if (!apiBase || !token) throw new Error("临时连接需要 mossApi 和 mossToken");
    temporary = { apiBase: localApiOrigin(apiBase), token };
    browserConfigs.set(window, temporary);
    try { window.sessionStorage.setItem(DEV_CONFIG_KEY, JSON.stringify(temporary)); } catch { /* tab-only fallback */ }
  } else if (!temporary) {
    try {
      const saved = JSON.parse(window.sessionStorage.getItem(DEV_CONFIG_KEY) || "null");
      if (saved?.apiBase && saved?.token) temporary = { apiBase: localApiOrigin(saved.apiBase), token: saved.token };
    } catch { /* ignore invalid tab config */ }
    if (temporary) browserConfigs.set(window, temporary);
  }
  return {
    apiBase: temporary?.apiBase || "",
    token: temporary?.token || "",
    chassis: { ok: false, phase: "browser", detail: temporary ? "正在连接本机底盘…" : "请通过桌面应用或带临时连接配置的开发链接打开。" },
  };
}

async function readNdjson(res, { onEvent, onRun, sessionId }) {
  const sid = res.headers.get("X-Moss-Session-Id") || sessionId;
  if (!res.body) throw new Error("底盘未返回响应流");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const seenRuns = new Set();
  let buffer = "";
  let complete = false;
  const reportRun = (id) => {
    if (id && !seenRuns.has(id)) { seenRuns.add(id); onRun?.(id, sid); }
  };
  const emit = (line) => {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (event.type === "run") reportRun(event.meta?.runId || event.runId);
    onEvent?.(event, sid);
  };
  try {
    reportRun(res.headers.get("X-Moss-Run-Id"));
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      lines.forEach(emit);
    }
    emit(buffer + decoder.decode());
    complete = true;
    return sid;
  } finally {
    if (!complete) { try { await reader.cancel(); } catch { /* stream already closed */ } }
    reader.releaseLock();
  }
}

export function createClient(config) {
  if (!config?.apiBase || !config?.token) throw new Error("底盘连接配置尚未就绪");
  const apiBase = localApiOrigin(config.apiBase);
  const headers = { Authorization: `Bearer ${config.token}`, "Content-Type": "application/json" };
  const esc = encodeURIComponent;

  async function json(path, { signal, timeoutMs = 15000, ...request } = {}) {
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(new Error("请求超时")), timeoutMs);
    try {
      const res = await fetch(`${apiBase}${path}`, {
        ...request,
        signal: signal ? AbortSignal.any([signal, timeout.signal]) : timeout.signal,
        headers: { ...headers, ...(request.headers || {}) },
      });
      if (!res.ok) throw new Error((await res.text()) || res.statusText);
      return await res.json();
    } finally {
      clearTimeout(timer);
    }
  }
  const sendJson = (method, path, body = {}) => json(path, { method, body: JSON.stringify(body) });
  const post = (path, body = {}) => sendJson("POST", path, body);
  const patch = (path, body = {}) => sendJson("PATCH", path, body);
  const put = (path, body = {}) => sendJson("PUT", path, body);
  const del = (path) => json(path, { method: "DELETE" });

  return {
    health: () => json("/health"),
    listSessions: ({ q = "", includeArchived = false } = {}) => {
      const params = new URLSearchParams();
      if (q) params.set("q", q);
      if (includeArchived) params.set("include_archived", "true");
      const qs = params.toString();
      return json(`/sessions${qs ? `?${qs}` : ""}`);
    },
    createSession: (title = "新对话", extra = {}) =>
      post("/sessions", typeof title === "object" ? title : { title, ...extra }),
    getSession: (id) => json(`/sessions/${esc(id)}`),
    updateSession: (id, data) => patch(`/sessions/${esc(id)}`, data),
    deleteSession: (id) => del(`/sessions/${esc(id)}`),
    getRun: (id) => json(`/runs/${esc(id)}`),
    cancelRun: (id) => post(`/runs/${esc(id)}/cancel`),
    steerRun: (id, text) => post(`/runs/${esc(id)}/steer`, { text }),
    resolveApproval: (runId, approvalId, approved, scope) =>
      post(`/runs/${esc(runId)}/approvals/${esc(approvalId)}`, scope ? { approved: Boolean(approved), scope } : { approved: Boolean(approved) }),
    listMemory: ({ q = "", kind = "" } = {}) => {
      const params = new URLSearchParams();
      if (q) params.set("q", q);
      if (kind) params.set("kind", kind);
      const qs = params.toString();
      return json(`/memory${qs ? `?${qs}` : ""}`);
    },
    createMemory: (content, kind = "note") => post("/memory", { content, kind }),
    updateMemory: (id, data) => patch(`/memory/${esc(id)}`, data),
    deleteMemory: (id) => del(`/memory/${esc(id)}`),
    getSettings: () => json("/settings"),
    saveSettings: (data) => put("/settings", data),
    upsertProvider: (data) => post("/settings/providers", data),
    deleteProvider: (id) => del(`/settings/providers/${esc(id)}`),
    getSoul: () => json("/soul"),
    saveSoul: (content) => put("/soul", { content }),
    listSkills: (workingDir = "") => json(`/skills${workingDir ? `?working_dir=${esc(workingDir)}` : ""}`),
    listMcp: () => json("/mcp"),
    upsertMcp: (data) => post("/mcp", data),
    deleteMcp: (name) => del(`/mcp/${esc(name)}`),
    workspaceTree: (path) => json(`/workspace/tree?path=${esc(path)}`),
    workspaceFile: (path) => json(`/workspace/file?path=${esc(path)}`),
    workspaceDiff: (path) => json(`/workspace/diff?path=${esc(path)}`),
    listSchedules: () => json("/schedules"),
    createSchedule: (data) => post("/schedules", data),
    updateSchedule: (id, data) => patch(`/schedules/${esc(id)}`, data),
    deleteSchedule: (id) => del(`/schedules/${esc(id)}`),
    runSchedule: (id) => post(`/schedules/${esc(id)}/run`),
    listInbox: () => json("/inbox"),
    markInbox: (id, unread = false) => patch(`/inbox/${esc(id)}`, { unread }),
    deleteInbox: (id) => del(`/inbox/${esc(id)}`),
    codexAccount: () => json("/codex/account"),
    codexLogin: () => post("/codex/login"),
    async chat({ sessionId, prompt, provider = "default", regenerate = false, requestId, workingDir, permissionMode, attachments, onEvent, onRun, signal }) {
      const payload = {
        sessionId, metadata: { requestId }, lang: "zh", regenerate: Boolean(regenerate),
        model: { provider }, messages: prompt ? [{ role: "user", content: prompt }] : [],
      };
      if (workingDir) payload.workingDir = workingDir;
      if (permissionMode) payload.permissionMode = permissionMode;
      if (attachments?.length) payload.attachments = attachments;
      const res = await fetch(`${apiBase}/chat`, { method: "POST", headers, signal, body: JSON.stringify(payload) });
      if (!res.ok) throw new Error((await res.text()) || res.statusText);
      return readNdjson(res, { onEvent, onRun, sessionId });
    },
  };
}
