export async function loadConfig() {
  if (window.moss?.getConfig) {
    return window.moss.getConfig();
  }
  return {
    apiBase: "http://127.0.0.1:8791",
    token: "moss-desktop-dev",
    mossHome: "~/.moss",
    chassis: { ok: false, phase: "browser", detail: "非 Electron 环境" },
  };
}

async function readNdjson(res, onEvent, sessionId) {
  const sid = res.headers.get("X-Moss-Session-Id") || sessionId;
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      try {
        onEvent?.(JSON.parse(trimmed), sid);
      } catch {
        /* ignore partial */
      }
    }
  }
  if (buffer.trim()) {
    try {
      onEvent?.(JSON.parse(buffer.trim()), sid);
    } catch {
      /* ignore */
    }
  }
  return sid;
}

export function createClient(config) {
  const headers = {
    Authorization: `Bearer ${config.token}`,
    "Content-Type": "application/json",
  };

  async function json(path, options = {}) {
    const res = await fetch(`${config.apiBase}${path}`, {
      ...options,
      headers: { ...headers, ...(options.headers || {}) },
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(text || res.statusText);
    }
    return res.json();
  }

  return {
    health: () => json("/health"),
    listSessions: () => json("/sessions"),
    createSession: (title = "新对话") =>
      json("/sessions", { method: "POST", body: JSON.stringify({ title }) }),
    getSession: (id) => json(`/sessions/${id}`),
    deleteSession: (id) => json(`/sessions/${id}`, { method: "DELETE" }),
    purgeEmpty: () => json("/sessions/purge-empty", { method: "POST", body: "{}" }),
    codexAccount: () => json("/codex/account"),
    codexLogin: () => json("/codex/login", { method: "POST", body: "{}" }),
    async chat({ sessionId, prompt, provider = "default", regenerate = false, onEvent, signal }) {
      const res = await fetch(`${config.apiBase}/chat`, {
        method: "POST",
        headers,
        signal,
        body: JSON.stringify({
          sessionId,
          lang: "zh",
          regenerate: Boolean(regenerate),
          model: { provider },
          messages: prompt ? [{ role: "user", content: prompt }] : [],
        }),
      });
      if (!res.ok) {
        throw new Error(await res.text());
      }
      return readNdjson(res, onEvent, sessionId);
    },
  };
}
