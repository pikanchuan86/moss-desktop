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
    const apiBase = fragment.get("mossApi");
    const token = fragment.get("mossToken");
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
    } catch { /* an invalid/expired tab configuration is not a connection */ }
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
    if (id && !seenRuns.has(id)) {
      seenRuns.add(id);
      onRun?.(id, sid);
    }
  };
  const emit = (line) => {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (event.type === "run") reportRun(event.meta?.runId || event.runId);
    onEvent?.(event, sid);
  };
  try {
    // Report the ID before the first body read, including a stalled/empty stream.
    reportRun(res.headers.get("X-Moss-Run-Id"));
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) emit(line);
    }
    buffer += decoder.decode();
    emit(buffer);
    complete = true;
    return sid;
  } finally {
    if (!complete) {
      try { await reader.cancel(); } catch { /* the connection may already be closed */ }
    }
    reader.releaseLock();
  }
}

export function createClient(config) {
  if (!config?.apiBase || !config?.token) throw new Error("底盘连接配置尚未就绪");
  const apiBase = localApiOrigin(config.apiBase);
  const headers = {
    Authorization: `Bearer ${config.token}`,
    "Content-Type": "application/json",
  };

  async function json(path, options = {}) {
    const { signal, timeoutMs = 15000, ...request } = options;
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
  const idPath = (id) => encodeURIComponent(id);
  return {
    health: () => json("/health"),
    listSessions: () => json("/sessions"),
    createSession: (title = "新对话") =>
      json("/sessions", { method: "POST", body: JSON.stringify({ title }) }),
    getSession: (id) => json(`/sessions/${idPath(id)}`),
    deleteSession: (id) => json(`/sessions/${idPath(id)}`, { method: "DELETE" }),
    getRun: (id) => json(`/runs/${idPath(id)}`),
    cancelRun: (id) => json(`/runs/${idPath(id)}/cancel`, { method: "POST", body: "{}" }),
    resolveApproval: (runId, approvalId, approved) => json(`/runs/${idPath(runId)}/approvals/${idPath(approvalId)}`, {
      method: "POST", body: JSON.stringify({ approved: Boolean(approved) }),
    }),
    codexAccount: () => json("/codex/account"),
    codexLogin: () => json("/codex/login", { method: "POST", body: "{}" }),
    async chat({ sessionId, prompt, provider = "default", regenerate = false, requestId, onEvent, onRun, signal }) {
      const res = await fetch(`${apiBase}/chat`, {
        method: "POST",
        headers,
        signal,
        body: JSON.stringify({
          sessionId,
          metadata: { requestId },
          lang: "zh",
          regenerate: Boolean(regenerate),
          model: { provider },
          messages: prompt ? [{ role: "user", content: prompt }] : [],
        }),
      });
      if (!res.ok) throw new Error((await res.text()) || res.statusText);
      return readNdjson(res, { onEvent, onRun, sessionId });
    },
  };
}
