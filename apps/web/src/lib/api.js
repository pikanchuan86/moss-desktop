async function readNdjson(res, { onEvent, onRun, sessionId }) {
  const sid = res.headers.get("X-Trout-Session-Id") || sessionId;
  if (!res.body) throw new Error("服务端未返回响应流");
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
    reportRun(res.headers.get("X-Trout-Run-Id"));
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
    if (!complete) { try { await reader.cancel(); } catch { /* closed */ } }
    reader.releaseLock();
  }
}

const DEFAULT_API_BASE = (typeof import.meta !== "undefined" && import.meta.env?.VITE_API_BASE) || "";

export function createCloudClient({ baseUrl = DEFAULT_API_BASE, getToken = () => "" } = {}) {
  const esc = encodeURIComponent;
  const authHeaders = () => {
    const token = getToken();
    return token ? { Authorization: `Bearer ${token}` } : {};
  };

  async function json(path, { signal, timeoutMs = 20000, ...request } = {}) {
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(new Error("请求超时")), timeoutMs);
    try {
      const res = await fetch(`${baseUrl}${path}`, {
        credentials: "include",
        ...request,
        signal: signal ? AbortSignal.any([signal, timeout.signal]) : timeout.signal,
        headers: { "Content-Type": "application/json", ...authHeaders(), ...(request.headers || {}) },
      });
      const text = await res.text();
      let data = null;
      try { data = text ? JSON.parse(text) : null; } catch { /* plain text */ }
      if (!res.ok) throw new Error(data?.error || text || res.statusText);
      return data;
    } finally {
      clearTimeout(timer);
    }
  }
  const send = (method, path, body = {}) => json(path, { method, body: JSON.stringify(body) });
  const post = (path, body = {}) => send("POST", path, body);
  const patch = (path, body = {}) => send("PATCH", path, body);
  const put = (path, body = {}) => send("PUT", path, body);
  const del = (path) => json(path, { method: "DELETE" });

  return {
    health: () => json("/api/health"),
    guest: () => post("/api/auth/guest"),
    register: (data) => post("/api/auth/register", data),
    login: (data) => post("/api/auth/login", data),
    logout: () => post("/api/auth/logout"),
    me: () => json("/api/auth/me"),
    listUsers: () => json("/api/users"),
    updateUserRole: (id, role) => patch(`/api/users/${esc(id)}/role`, { role }),

    listSessions: ({ q = "", includeArchived = false } = {}) => {
      const p = new URLSearchParams();
      if (q) p.set("q", q);
      if (includeArchived) p.set("include_archived", "true");
      return json(`/api/sessions${p.toString() ? `?${p}` : ""}`);
    },
    createSession: (title = "新营销任务", extra = {}) => post("/api/sessions", { title, ...extra }),
    getSession: (id) => json(`/api/sessions/${esc(id)}`),
    updateSession: (id, data) => patch(`/api/sessions/${esc(id)}`, data),
    deleteSession: (id) => del(`/api/sessions/${esc(id)}`),
    getRun: (id) => json(`/api/runs/${esc(id)}`),
    cancelRun: (id) => post(`/api/runs/${esc(id)}/cancel`),
    steerRun: (id, text) => post(`/api/runs/${esc(id)}/steer`, { text }),

    listMemory: ({ q = "" } = {}) => json(`/api/memory${q ? `?q=${esc(q)}` : ""}`),
    createMemory: (content, kind = "preference") => post("/api/memory", { content, kind }),
    deleteMemory: (id) => del(`/api/memory/${esc(id)}`),
    listSkills: () => json("/api/skills"),

    listKnowledge: ({ status = "", category = "", q = "" } = {}) => {
      const p = new URLSearchParams();
      if (status) p.set("status", status);
      if (category) p.set("category", category);
      if (q) p.set("q", q);
      return json(`/api/knowledge${p.toString() ? `?${p}` : ""}`);
    },
    createKnowledge: (data) => post("/api/knowledge", data),
    updateKnowledge: (id, data) => patch(`/api/knowledge/${esc(id)}`, data),
    deleteKnowledge: (id) => del(`/api/knowledge/${esc(id)}`),

    listCompetitors: () => json("/api/competitors"),
    upsertCompetitor: (data) => post("/api/competitors", data),
    deleteCompetitor: (id) => del(`/api/competitors/${esc(id)}`),

    listSources: () => json("/api/sources"),
    createSource: (data) => post("/api/sources", data),
    updateSource: (id, data) => patch(`/api/sources/${esc(id)}`, data),
    deleteSource: (id) => del(`/api/sources/${esc(id)}`),

    listIntel: ({ reviewStatus = "", severity = "", q = "" } = {}) => {
      const p = new URLSearchParams();
      if (reviewStatus) p.set("review_status", reviewStatus);
      if (severity) p.set("severity", severity);
      if (q) p.set("q", q);
      return json(`/api/intel${p.toString() ? `?${p}` : ""}`);
    },
    ingestIntel: (data) => post("/api/intel/ingest", data),
    runIntelPipeline: () => post("/api/intel/run", {}),
    generateBrief: () => post("/api/intel/brief"),
    reviewIntel: (id, reviewStatus) => patch(`/api/intel/${esc(id)}/review`, { reviewStatus }),
    safetyCheck: (data) => post("/api/safety-check", data),

    listSchedules: () => json("/api/schedules"),
    createSchedule: (data) => post("/api/schedules", data),
    updateSchedule: (id, data) => patch(`/api/schedules/${esc(id)}`, data),
    deleteSchedule: (id) => del(`/api/schedules/${esc(id)}`),
    runSchedule: (id) => post(`/api/schedules/${esc(id)}/run`),

    listInbox: () => json("/api/inbox"),
    markInbox: (id, unread = false) => patch(`/api/inbox/${esc(id)}`, { unread }),
    deleteInbox: (id) => del(`/api/inbox/${esc(id)}`),

    getSettings: () => json("/api/settings"),
    saveSettings: (data) => put("/api/settings", data),
    upsertProvider: (data) => post("/api/settings/providers", data),
    deleteProvider: (id) => del(`/api/settings/providers/${esc(id)}`),
    getSoul: () => json("/api/soul"),
    saveSoul: (content) => put("/api/soul", { content }),

    async chat({ sessionId, prompt, provider = "auto", regenerate = false, requestId, attachments, onEvent, onRun, signal }) {
      const res = await fetch(`${baseUrl}/api/chat`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        signal,
        body: JSON.stringify({
          sessionId, metadata: { requestId }, lang: "zh", regenerate: Boolean(regenerate),
          model: { provider }, messages: prompt ? [{ role: "user", content: prompt }] : [],
          ...(attachments?.length ? { attachments } : {}),
        }),
      });
      if (!res.ok) {
        const text = await res.text();
        let errMsg = text;
        try { errMsg = JSON.parse(text)?.error || text; } catch { /* ignore */ }
        throw new Error(errMsg || res.statusText);
      }
      return readNdjson(res, { onEvent, onRun, sessionId });
    },
  };
}
