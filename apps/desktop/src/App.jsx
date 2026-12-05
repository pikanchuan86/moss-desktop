import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { createClient, loadConfig } from "./lib/api.js";
import { createSessionQueue } from "./lib/session-queue.js";
import { renderMarkdown } from "./lib/markdown.js";

const PROVIDERS = [
  { id: "default", label: "旗舰 GPT-5.6" },
  { id: "codex-harness", label: "Codex 实验底座" },
  { id: "advanced", label: "高级 Grok 4.5" },
  { id: "fast", label: "极速 Kimi K3" },
];

const PROVIDER_KEY = "moss.provider";

export default function App() {
  const [config, setConfig] = useState(null);
  const [chassis, setChassis] = useState({ ok: false, phase: "idle", detail: "" });
  const [health, setHealth] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [input, setInput] = useState("");
  const [provider, setProvider] = useState(() => localStorage.getItem(PROVIDER_KEY) || "default");
  const [codexAccount, setCodexAccount] = useState(null);
  const [codexLoginBusy, setCodexLoginBusy] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [connectionError, setConnectionError] = useState("");
  const bottomRef = useRef(null);
  const stickRef = useRef(true);
  const clientRef = useRef(null);
  const listRequestRef = useRef(0);
  const client = useMemo(() => (config?.apiBase && config?.token ? createClient(config) : null), [config]);
  clientRef.current = client;

  const loadSessionList = useCallback(async (api = clientRef.current) => {
    if (!api) return;
    const request = ++listRequestRef.current;
    const data = await api.listSessions();
    if (request === listRequestRef.current && api === clientRef.current) setSessions(data.sessions || []);
  }, []);

  const [queue] = useState(() => createSessionQueue({
    getClient: () => clientRef.current,
    onSessionCreated: (session) => {
      ++listRequestRef.current;
      setSessions((prev) => [session, ...prev.filter((s) => s.id !== session.id)]);
    },
    onSettled: loadSessionList,
  }));
  const queueState = useSyncExternalStore(queue.subscribe, queue.getSnapshot);
  const sessionId = queueState.activeSessionId;
  const currentSession = queueState.sessions[sessionId];
  const { messages, busy, stopping, status, thinking, liveTools, approvals, pendingCount: queueLen } = currentSession;
  const error = currentSession.error || connectionError;

  useEffect(() => {
    let alive = true;
    let revision = 0;
    const reload = async () => {
      const request = ++revision;
      try {
        const cfg = await loadConfig();
        if (!alive || request !== revision) return;
        setConfig(cfg);
        if (cfg.chassis) setChassis(cfg.chassis);
        setConnectionError("");
      } catch (e) {
        if (alive && request === revision) setConnectionError(String(e.message || e));
      }
    };
    const unsubscribe = window.moss?.onChassisState?.((state) => {
      if (!alive) return;
      setChassis(state || {});
      if (state?.phase === "ready") void reload();
      else {
        ++revision;
        setHealth(null);
        if (state?.phase === "starting" || state?.phase === "bootstrap") setConfig(null);
      }
    });
    void reload();
    return () => { alive = false; unsubscribe?.(); };
  }, []);

  useEffect(() => {
    localStorage.setItem(PROVIDER_KEY, provider);
  }, [provider]);

  useEffect(() => {
    if (!client || provider !== "codex-harness") return;
    let alive = true;
    client.codexAccount()
      .then((data) => alive && setCodexAccount(data))
      .catch(() => alive && setCodexAccount({ ready: false }));
    return () => { alive = false; };
  }, [client, provider]);

  async function loginCodex() {
    if (!client || codexLoginBusy) return;
    setCodexLoginBusy(true);
    setConnectionError("");
    try {
      const started = await client.codexLogin();
      if (started.authUrl) window.open(started.authUrl, "_blank", "noopener,noreferrer");
      for (let i = 0; i < 60; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        const state = await client.codexAccount();
        setCodexAccount(state);
        if (state.ready) break;
      }
    } catch (e) {
      setConnectionError(`Codex 登录失败：${e.message || e}`);
    } finally {
      setCodexLoginBusy(false);
    }
  }

  useEffect(() => {
    setHealth(null);
    if (!client) return;
    let alive = true;
    let timer;
    const boot = async () => {
      try {
        const h = await client.health();
        if (!alive) return;
        if (!h.ok || h.product !== "moss" || !h.instanceId) throw new Error("连接目标不是可用的 MOSS 底盘");
        setHealth(h);
        setChassis((c) => ({ ...c, ok: true, phase: "ready", detail: "底盘在线" }));
        await loadSessionList(client);
        if (alive) setConnectionError("");
      } catch (e) {
        if (!alive) return;
        setHealth(null);
        setConnectionError(`底盘未就绪：${e.message || e}`);
        timer = setTimeout(boot, 1200);
      }
    };
    void boot();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [client, loadSessionList]);

  useEffect(() => {
    if (stickRef.current) bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, thinking, status, liveTools, queueLen, approvals]);

  useEffect(() => {
    const onKey = (e) => {
      const state = queue.getSnapshot();
      const visible = state.sessions[state.activeSessionId];
      if (e.key === "Escape" && (visible.busy || visible.pendingCount)) {
        e.preventDefault();
        void queue.stopSession(state.activeSessionId);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [queue]);

  useEffect(() => {
    const onClick = (e) => {
      const btn = e.target.closest?.(".md-copy");
      if (!btn) return;
      e.preventDefault();
      const code = btn.closest(".md-code-wrap")?.querySelector("code")?.textContent || "";
      navigator.clipboard?.writeText(code).then(() => {
        const prev = btn.textContent;
        btn.textContent = "已复制";
        setTimeout(() => { btn.textContent = prev || "复制"; }, 1200);
      });
    };
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);

  function openSession(id) {
    setInput("");
    stickRef.current = true;
    void queue.openSession(id);
  }

  function newChat() {
    queue.createDraft();
    setInput("");
    stickRef.current = true;
  }

  async function removeSession(id) {
    try {
      const removedId = await queue.deleteSession(id);
      ++listRequestRef.current;
      setSessions((prev) => prev.filter((s) => s.id !== removedId));
    } catch { /* the owning session keeps the deletion error */ }
  }

  async function restartChassis() {
    if (!window.moss?.restartChassis) return;
    setRestarting(true);
    setConnectionError("");
    setHealth(null);
    try {
      const res = await window.moss.restartChassis();
      setChassis(res.chassis || {});
      if (res.ok) setConfig(await loadConfig());
      else setConnectionError(res.error || res.chassis?.detail || "重启失败");
    } catch (e) {
      setConnectionError(String(e.message || e));
    } finally {
      setRestarting(false);
    }
  }

  function stop() {
    void queue.stopSession(queue.getSnapshot().activeSessionId);
  }

  function send({ regenerate = false } = {}) {
    if (!client || !health?.ok) return;
    const id = queue.getSnapshot().activeSessionId;
    if (!regenerate && !input.trim()) return;
    try {
      queue.enqueue({ sessionId: id, provider, prompt: regenerate ? "" : input, regenerate });
      setInput("");
      stickRef.current = true;
    } catch (e) {
      queue.setError(id, e.message || String(e));
    }
  }

  function copyText(text) {
    if (text) navigator.clipboard?.writeText(text);
  }

  function regenerateLast() {
    if (queueState.busy || queueState.pending.length) return;
    const last = [...messages].reverse().find((m) => m.role === "assistant");
    const lastUser = [...messages].reverse().find((m) => m.role === "user");
    if (last && lastUser) send({ regenerate: true });
  }

  const online = Boolean(client && health?.ok);
  const phaseLabel = chassis.phase === "bootstrap"
    ? "正在安装运行环境…"
    : chassis.phase === "starting"
      ? "底盘启动中…"
      : online ? "底盘在线" : "底盘离线";
  const visibleSessions = [
    ...Object.entries(queueState.sessions).filter(([id, state]) => state.draft && (id === sessionId || state.busy || state.pendingCount || state.error)).map(([id]) => ({ id, title: "新对话" })),
    ...sessions,
  ];
  const lastAssistantId = [...messages].reverse().find((m) => m.role === "assistant")?.id;

  return (
    <div className="app" data-theme="light">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">MOSS</div>
          <div className="brand-sub">数字员工 · 莫丝{config?.appVersion ? ` · ${config.appVersion}` : ""}</div>
        </div>
        <button className="btn primary" onClick={newChat} disabled={!online}>
          新对话
        </button>
        <div className="session-list">
          {visibleSessions.map((s) => {
            const state = queueState.sessions[s.id];
            return (
              <div
                key={s.id}
                className={`session-item ${s.id === sessionId ? "active" : ""}`}
                onClick={() => openSession(s.id)}
              >
                <span className="session-title">{s.title}{state?.stopping ? " · 停止中" : state?.busy ? " · 运行中" : state?.pendingCount ? " · 排队中" : ""}</span>
                <button
                  className="icon-btn"
                  disabled={state?.deleting}
                  onClick={(e) => { e.stopPropagation(); void removeSession(s.id); }}
                  aria-label="删除"
                >
                  ×
                </button>
              </div>
            );
          })}
        </div>
        <div className="sidebar-foot">
          <div className={`dot ${online ? "ok" : "bad"}`} />
          <span>{phaseLabel}</span>
          {!online ? (
            <button className="link-btn" onClick={restartChassis} disabled={restarting || !window.moss?.restartChassis}>
              {restarting ? "重启中" : "重试"}
            </button>
          ) : null}
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div className="top-title">莫丝</div>
          <div className="top-actions">
            <select value={provider} onChange={(e) => setProvider(e.target.value)}>
              {PROVIDERS.map((p) => {
                const meta = health?.providers?.[p.id];
                const label = meta?.label || p.label;
                const model = meta?.model ? ` · ${meta.model}` : "";
                const ready = meta?.ready === false ? " · 未配置" : "";
                return <option key={p.id} value={p.id}>{label}{model}{ready}</option>;
              })}
            </select>
            {provider === "codex-harness" && codexAccount?.ready === false ? (
              <button className="link-btn" onClick={loginCodex} disabled={codexLoginBusy}>
                {codexLoginBusy ? "等待登录…" : "登录 ChatGPT"}
              </button>
            ) : null}
          </div>
        </header>

        <section
          className="chat"
          onScroll={(e) => {
            const el = e.currentTarget;
            stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
        >
          <div className="chat-inner">
            {messages.length === 0 && (
              <div className="empty">
                <h1>{online ? "有什么可以帮你？" : "底盘还没起来"}</h1>
                <p>
                  {online
                    ? "我可以打开网页、跑终端、读写文件。直接下指令；生成中可点「停止」。"
                    : chassis.detail || "首次启动会自动安装 Python 依赖到 ~/.moss/venv。若失败，点左下角「重试」。"}
                </p>
                {!online && window.moss?.restartChassis ? (
                  <button className="btn primary" onClick={restartChassis} disabled={restarting}>
                    {restarting ? "正在重启…" : "启动底盘"}
                  </button>
                ) : null}
              </div>
            )}
            {messages.map((m) => (
              <article key={m.id} className={`bubble ${m.role}`}>
                <div className="role">{m.role === "user" ? "你" : "莫丝"}</div>
                {m.role === "assistant" && m.tools?.length ? (
                  <div className="tool-rail">
                    {m.tools.map((t, i) => (
                      <span key={`${t.name}-${i}`} className="tool-chip done" title={t.preview || t.name}>
                        {t.name}
                        {t.preview ? <em className="tool-preview">{t.preview.length > 42 ? `${t.preview.slice(0, 42)}…` : t.preview}</em> : null}
                      </span>
                    ))}
                  </div>
                ) : null}
                {m.role === "assistant" && m.thinking ? (
                  <details className="thinking">
                    <summary>思考过程</summary>
                    <pre>{m.thinking}</pre>
                  </details>
                ) : null}
                {m.role === "assistant" ? (
                  <div className="content md" dangerouslySetInnerHTML={{ __html: renderMarkdown(m.content || (busy ? "…" : "")) }} />
                ) : <div className="content">{m.content}</div>}
                {m.role === "assistant" && m.content && !(busy && m.id === lastAssistantId) ? (
                  <div className="msg-actions">
                    <button type="button" className="link-btn" onClick={() => copyText(m.content)}>复制</button>
                    {m.id === lastAssistantId ? (
                      <button type="button" className="link-btn" onClick={regenerateLast} disabled={!online || queueState.busy || queueState.pending.length > 0}>
                        重新生成
                      </button>
                    ) : null}
                  </div>
                ) : null}
              </article>
            ))}
            {liveTools.length ? (
              <div className="tool-rail">
                {liveTools.map((t, i) => (
                  <span key={`${t.name}-${t.state}-${i}`} className={`tool-chip ${t.state}`} title={t.preview || t.name}>
                    {t.state === "running" ? "using computer · " : ""}{t.name}
                    {t.preview ? <em className="tool-preview">{t.preview.length > 42 ? `${t.preview.slice(0, 42)}…` : t.preview}</em> : null}
                  </span>
                ))}
              </div>
            ) : null}
            {thinking && busy ? <div className="live-thinking"><span>思考中</span><pre>{thinking.slice(-480)}</pre></div> : null}
            {approvals.map((approval) => (
              <section className="approval" key={approval.approvalId} aria-label="操作确认">
                <strong>{approval.title || (approval.kind === "shell" ? "确认终端命令" : "确认文件修改")}</strong>
                <pre>{typeof approval.detail === "string" ? approval.detail : JSON.stringify(approval.detail, null, 2)}</pre>
                <div className="send-group">
                  <button type="button" className="btn primary" disabled={approval.resolving || stopping} onClick={() => queue.resolveApproval(sessionId, approval.approvalId, true)}>
                    {approval.resolving ? "提交中…" : "允许一次"}
                  </button>
                  <button type="button" className="btn" disabled={approval.resolving || stopping} onClick={() => queue.resolveApproval(sessionId, approval.approvalId, false)}>拒绝</button>
                </div>
              </section>
            ))}
            <div ref={bottomRef} />
          </div>
        </section>

        <div className="composer-wrap">
          {status ? (
            <div className="status" role="status">
              {status}
              {status === "停止未确认" && currentSession.runId ? <button type="button" className="link-btn" onClick={stop}>重试停止</button> : null}
            </div>
          ) : null}
          {queueLen > 0 ? (
            <div className="status queue">
              本会话排队 {queueLen} 条
              <button type="button" className="link-btn" onClick={() => queue.clearPending(sessionId)}>清空</button>
            </div>
          ) : null}
          {!busy && queueState.busy ? <div className="status">其他会话正在运行，发送后将排队。</div> : null}
          {error ? <div className="error" role="alert">{error}</div> : null}
          <footer className="composer">
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={online
                ? stopping ? "正在等待底盘停止…" : queueState.busy ? "生成中… Enter 可排队下一条，Esc 停止本会话" : "交给莫丝… 例如：打开 https://github.com"
                : "底盘离线，等待连接"}
              rows={2}
              disabled={!online || stopping || currentSession.deleting}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  send();
                }
              }}
            />
            {busy || queueLen > 0 ? (
              <div className="send-group">
                {input.trim() ? <button className="btn primary send" onClick={() => send()} disabled={!online || stopping || currentSession.deleting} title="加入队列">排队</button> : null}
                <button className="btn send stop" onClick={stop} disabled={stopping} title="Esc">
                  {stopping ? "停止中…" : "停止"}
                </button>
              </div>
            ) : (
              <button className="btn primary send" onClick={() => send()} disabled={!input.trim() || !online || currentSession.deleting}>
                {queueState.busy ? "排队" : "发送"}
              </button>
            )}
          </footer>
        </div>
      </main>
    </div>
  );
}
