import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { createClient, loadConfig } from "./lib/api.js";
import { createSessionQueue } from "./lib/session-queue.js";
import { renderMarkdown } from "./lib/markdown.js";
import { ApprovalList, ToolRail } from "./components/ToolCards.jsx";
import { WorkspacePanel } from "./components/WorkspacePanel.jsx";
import { InboxView, MemoryView, SchedulerView, SettingsView } from "./components/Views.jsx";

const BASE_PROVIDERS = [
  { id: "default", label: "旗舰 GPT-5.6" },
  { id: "auto", label: "智能路由 Auto" },
  { id: "codex-harness", label: "Codex 实验底座" },
  { id: "advanced", label: "高级 Grok 4.5" },
  { id: "fast", label: "极速 Kimi K3" },
];
const PROVIDER_KEY = "moss.provider";
const THEME_KEY = "moss.theme";
const PERM_KEY = "moss.permissionMode";

async function readAttachmentFile(file) {
  if (file.type?.startsWith("image/")) {
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("读取图片失败"));
      reader.readAsDataURL(file);
    });
    return { id: `${Date.now()}-${Math.random().toString(36).slice(2)}`, kind: "image", name: file.name || "image.png", dataUrl };
  }
  const text = await file.text();
  return { id: `${Date.now()}-${Math.random().toString(36).slice(2)}`, kind: "file", name: file.name, path: file.path || "", text: text.slice(0, 16000) };
}

export default function App() {
  const [config, setConfig] = useState(null);
  const [chassis, setChassis] = useState({ ok: false, phase: "idle", detail: "" });
  const [health, setHealth] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sessionQuery, setSessionQuery] = useState("");
  const [activeView, setActiveView] = useState("chat"); // chat | inbox | schedules | memory | settings
  const [showWorkspace, setShowWorkspace] = useState(false);
  const [skills, setSkills] = useState([]);
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState([]);
  const [provider, setProvider] = useState(() => localStorage.getItem(PROVIDER_KEY) || "default");
  const [permissionMode, setPermissionMode] = useState(() => localStorage.getItem(PERM_KEY) || "balanced");
  const [theme, setTheme] = useState(() => localStorage.getItem(THEME_KEY) || "light");
  const [codexAccount, setCodexAccount] = useState(null);
  const [codexLoginBusy, setCodexLoginBusy] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [connectionError, setConnectionError] = useState("");
  const [unreadInbox, setUnreadInbox] = useState(0);
  const [renamingId, setRenamingId] = useState("");
  const [renameText, setRenameText] = useState("");
  const [dragActive, setDragActive] = useState(false);
  const bottomRef = useRef(null);
  const fileInputRef = useRef(null);
  const stickRef = useRef(true);
  const clientRef = useRef(null);
  const listRequestRef = useRef(0);
  const client = useMemo(() => (config?.apiBase && config?.token ? createClient(config) : null), [config]);
  clientRef.current = client;

  const loadSessionList = useCallback(async (api = clientRef.current, q = sessionQuery) => {
    if (!api) return;
    const request = ++listRequestRef.current;
    const data = await api.listSessions({ q });
    if (request === listRequestRef.current && api === clientRef.current) setSessions(data.sessions || []);
  }, [sessionQuery]);

  const refreshInboxBadge = useCallback(async (api = clientRef.current) => {
    if (!api) return;
    try {
      const data = await api.listInbox();
      setUnreadInbox(data.unread || 0);
    } catch { /* ignore */ }
  }, []);

  const [queue] = useState(() => createSessionQueue({
    getClient: () => clientRef.current,
    maxConcurrent: 4,
    onSessionCreated: (s) => { ++listRequestRef.current; setSessions((prev) => [s, ...prev.filter((x) => x.id !== s.id)]); },
    onSettled: (api) => { void loadSessionList(api); void refreshInboxBadge(api); },
    onCompleted: ({ active, preview }) => {
      if (!active && window.moss?.notify) {
        void window.moss.notify({ title: "莫丝已完成后台任务", body: preview || "点击查看结果" });
      }
    },
  }));
  const queueState = useSyncExternalStore(queue.subscribe, queue.getSnapshot);
  const sessionId = queueState.activeSessionId;
  const currentSession = queueState.sessions[sessionId];
  const { messages, busy, stopping, status, thinking, liveTools, approvals, pendingCount: queueLen } = currentSession;
  const currentWorkingDir = currentSession.workingDir || sessions.find((s) => s.id === sessionId)?.workingDir || "";
  const error = currentSession.error || connectionError;

  const providerOptions = useMemo(() => {
    const list = [...BASE_PROVIDERS];
    for (const [pid, meta] of Object.entries(health?.providers || {})) {
      if (meta?.custom && !list.some((p) => p.id === pid)) {
        list.push({ id: pid, label: meta.label || pid });
      }
    }
    return list;
  }, [health]);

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

  useEffect(() => { localStorage.setItem(PROVIDER_KEY, provider); }, [provider]);
  useEffect(() => { localStorage.setItem(THEME_KEY, theme); }, [theme]);
  useEffect(() => { localStorage.setItem(PERM_KEY, permissionMode); }, [permissionMode]);

  useEffect(() => {
    if (!client || provider !== "codex-harness") return;
    let alive = true;
    client.codexAccount().then((d) => alive && setCodexAccount(d)).catch(() => alive && setCodexAccount({ ready: false }));
    return () => { alive = false; };
  }, [client, provider]);

  const refreshHealth = useCallback(async (api = clientRef.current) => {
    if (!api) return null;
    const h = await api.health();
    if (!h.ok || h.product !== "moss" || !h.instanceId) throw new Error("连接目标不是可用的 MOSS 底盘");
    setHealth(h);
    setUnreadInbox(h.unreadInbox || 0);
    return h;
  }, []);

  useEffect(() => {
    setHealth(null);
    if (!client) return;
    let alive = true;
    let timer;
    const boot = async () => {
      try {
        await refreshHealth(client);
        if (!alive) return;
        setChassis((c) => ({ ...c, ok: true, phase: "ready", detail: "底盘在线" }));
        await loadSessionList(client, "");
        const sk = await client.listSkills().catch(() => ({ skills: [] }));
        if (alive) {
          setSkills(sk.skills || []);
          setConnectionError("");
        }
      } catch (e) {
        if (!alive) return;
        setHealth(null);
        setConnectionError(`底盘未就绪：${e.message || e}`);
        timer = setTimeout(boot, 1200);
      }
    };
    void boot();
    return () => { alive = false; clearTimeout(timer); };
  }, [client, loadSessionList, refreshHealth]);

  useEffect(() => {
    if (!client || !health?.ok) return;
    const timer = setTimeout(() => { void loadSessionList(client, sessionQuery); }, 150);
    return () => clearTimeout(timer);
  }, [client, health, sessionQuery, loadSessionList]);

  useEffect(() => {
    if (!client || !health?.ok) return;
    void client.listSkills(currentWorkingDir).then((d) => setSkills(d.skills || [])).catch(() => {});
  }, [client, health, currentWorkingDir]);

  useEffect(() => {
    if (stickRef.current) bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, thinking, status, liveTools, queueLen, approvals]);

  useEffect(() => {
    const onKey = (e) => {
      const state = queue.getSnapshot();
      const visible = state.sessions[state.activeSessionId];
      if (e.key === "Escape" && activeView === "chat" && (visible.busy || visible.pendingCount)) {
        e.preventDefault();
        void queue.stopSession(state.activeSessionId);
      }
    };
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
    window.addEventListener("keydown", onKey);
    document.addEventListener("click", onClick);
    return () => { window.removeEventListener("keydown", onKey); document.removeEventListener("click", onClick); };
  }, [queue, activeView]);

  async function loginCodex() {
    if (!client || codexLoginBusy) return;
    setCodexLoginBusy(true);
    setConnectionError("");
    try {
      const started = await client.codexLogin();
      if (started.authUrl) window.open(started.authUrl, "_blank", "noopener,noreferrer");
      for (let i = 0; i < 60; i += 1) {
        await new Promise((r) => setTimeout(r, 2000));
        const state = await client.codexAccount();
        setCodexAccount(state);
        if (state.ready) break;
      }
    } catch (e) { setConnectionError(`Codex 登录失败：${e.message || e}`); }
    finally { setCodexLoginBusy(false); }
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
    } catch (e) { setConnectionError(String(e.message || e)); }
    finally { setRestarting(false); }
  }

  async function pickWorkingDir() {
    let dir = "";
    if (window.moss?.pickDirectory) dir = await window.moss.pickDirectory();
    else dir = window.prompt("输入本机工作目录绝对路径（例如 ~/项目）", currentWorkingDir || "") || "";
    if (!dir) return;
    queue.setSessionMeta(sessionId, { workingDir: dir });
    if (!currentSession.draft && client) {
      await client.updateSession(sessionId, { workingDir: dir });
      void loadSessionList(client);
    }
    setShowWorkspace(true);
  }

  async function addFiles(fileList) {
    const items = [];
    for (const f of Array.from(fileList || []).slice(0, 6)) {
      try { items.push(await readAttachmentFile(f)); } catch { /* skip unreadable */ }
    }
    if (items.length) setAttachments((prev) => [...prev, ...items].slice(0, 8));
  }

  const stop = () => void queue.stopSession(queue.getSnapshot().activeSessionId);
  const openSession = (id) => { setActiveView("chat"); setInput(""); setAttachments([]); stickRef.current = true; void queue.openSession(id); };
  const newChat = () => { setActiveView("chat"); queue.createDraft({ workingDir: currentWorkingDir, permissionMode }); setInput(""); setAttachments([]); stickRef.current = true; };

  async function removeSession(id) {
    try {
      const removedId = await queue.deleteSession(id);
      ++listRequestRef.current;
      setSessions((prev) => prev.filter((s) => s.id !== removedId));
    } catch { /* owning session keeps deletion error */ }
  }

  async function togglePin(s) {
    if (!client) return;
    await client.updateSession(s.id, { pinned: !s.pinned });
    void loadSessionList(client);
  }

  async function commitRename(id) {
    if (client && renameText.trim()) {
      await client.updateSession(id, { title: renameText.trim() });
      void loadSessionList(client);
    }
    setRenamingId("");
  }

  function send({ regenerate = false, steer = false } = {}) {
    if (!client || !health?.ok) return;
    const id = queue.getSnapshot().activeSessionId;
    if (steer && busy && input.trim()) {
      const text = input.trim();
      setInput("");
      void queue.steerSession(id, text).catch((e) => queue.setError(id, e.message || String(e)));
      return;
    }
    if (!regenerate && !input.trim() && !attachments.length) return;
    try {
      queue.enqueue({
        sessionId: id, provider, prompt: regenerate ? "" : input, regenerate,
        workingDir: currentWorkingDir, permissionMode, attachments: regenerate ? [] : attachments,
      });
      setInput("");
      setAttachments([]);
      stickRef.current = true;
    } catch (e) { queue.setError(id, e.message || String(e)); }
  }

  function regenerateLast() {
    if (busy || queueLen) return;
    if (messages.some((m) => m.role === "assistant") && messages.some((m) => m.role === "user")) send({ regenerate: true });
  }

  const slashMatch = input.match(/^\/([A-Za-z0-9._-]*)$/);
  const matchedSkills = slashMatch
    ? skills.filter((s) => s.name.toLowerCase().includes(slashMatch[1].toLowerCase())).slice(0, 6)
    : [];

  const online = Boolean(client && health?.ok);
  const phaseLabel = chassis.phase === "bootstrap" ? "正在安装运行环境…" : chassis.phase === "starting" ? "底盘启动中…" : online ? `底盘在线 · ${queueState.activeCount}/${queueState.maxConcurrent} 并行` : "底盘离线";
  const visibleSessions = [
    ...Object.entries(queueState.sessions).filter(([id, s]) => s.draft && (id === sessionId || s.busy || s.pendingCount || s.error)).map(([id]) => ({ id, title: "新对话", draft: true })),
    ...sessions,
  ];
  const lastAssistantId = [...messages].reverse().find((m) => m.role === "assistant")?.id;

  return (
    <div className={`app ${showWorkspace && activeView === "chat" ? "with-panel" : ""}`} data-theme={theme}>
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-row">
            <span className="brand-mark">MOSS</span>
            <button type="button" className="icon-btn" title="切换浅色/深色主题" onClick={() => setTheme((t) => (t === "light" ? "dark" : "light"))}>
              {theme === "light" ? "☾" : "☀"}
            </button>
          </div>
          <div className="brand-sub">极智数字员工 · 莫丝{config?.appVersion ? ` · ${config.appVersion}` : ""}</div>
        </div>

        <button className="btn primary" onClick={newChat} disabled={!online}>+ 新建任务</button>

        <nav className="nav-tabs">
          <button type="button" className={activeView === "chat" ? "active" : ""} onClick={() => setActiveView("chat")}>任务</button>
          <button type="button" className={activeView === "inbox" ? "active" : ""} onClick={() => setActiveView("inbox")}>
            收件箱{unreadInbox > 0 ? <span className="nav-badge">{unreadInbox}</span> : null}
          </button>
          <button type="button" className={activeView === "schedules" ? "active" : ""} onClick={() => setActiveView("schedules")}>值班</button>
          <button type="button" className={activeView === "memory" ? "active" : ""} onClick={() => setActiveView("memory")}>记忆</button>
          <button type="button" className={activeView === "settings" ? "active" : ""} onClick={() => setActiveView("settings")}>设置</button>
        </nav>

        <input className="sidebar-search" value={sessionQuery} onChange={(e) => setSessionQuery(e.target.value)} placeholder="搜索任务或目录…" />

        <div className="session-list">
          {visibleSessions.map((s) => {
            const state = queueState.sessions[s.id];
            const tag = state?.stopping ? " · 停止中" : state?.approvals?.length ? " · 待确认" : state?.busy ? " · 运行中" : state?.pendingCount ? " · 排队中" : "";
            const wdShort = (state?.workingDir || s.workingDir || "").split("/").filter(Boolean).pop();
            return (
              <div
                key={s.id}
                className={`session-item ${activeView === "chat" && s.id === sessionId ? "active" : ""}`}
                onClick={() => openSession(s.id)}
                onDoubleClick={() => { if (!s.draft) { setRenamingId(s.id); setRenameText(s.title); } }}
              >
                {state?.busy ? <span className="pulse-dot" /> : null}
                <div className="session-meta">
                  {renamingId === s.id ? (
                    <input
                      className="rename-input"
                      autoFocus
                      value={renameText}
                      onChange={(e) => setRenameText(e.target.value)}
                      onBlur={() => void commitRename(s.id)}
                      onKeyDown={(e) => { if (e.key === "Enter") void commitRename(s.id); if (e.key === "Escape") setRenamingId(""); }}
                      onClick={(e) => e.stopPropagation()}
                    />
                  ) : (
                    <span className="session-title">{s.pinned ? "★ " : ""}{s.title}{tag}</span>
                  )}
                  {wdShort ? <span className="session-dir">{wdShort}</span> : null}
                </div>
                {!s.draft ? (
                  <button className="icon-btn" title={s.pinned ? "取消置顶" : "置顶"} onClick={(e) => { e.stopPropagation(); void togglePin(s); }}>
                    {s.pinned ? "★" : "☆"}
                  </button>
                ) : null}
                <button className="icon-btn" disabled={state?.deleting} onClick={(e) => { e.stopPropagation(); void removeSession(s.id); }} aria-label="删除">×</button>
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
          <div className="top-left">
            <div className="top-title">莫丝</div>
            {activeView === "chat" ? (
              <button type="button" className="dir-pill" onClick={pickWorkingDir} title={currentWorkingDir || "绑定项目工作目录"}>
                {currentWorkingDir ? `📁 ${currentWorkingDir.split("/").filter(Boolean).pop()}` : "＋ 选工作目录"}
              </button>
            ) : null}
          </div>
          <div className="top-actions">
            <select value={provider} onChange={(e) => setProvider(e.target.value)} aria-label="模型通道">
              {providerOptions.map((p) => {
                const meta = health?.providers?.[p.id];
                return (
                  <option key={p.id} value={p.id}>
                    {meta?.label || p.label}{meta?.model ? ` · ${meta.model}` : ""}{meta?.ready === false ? " · 未配置" : ""}
                  </option>
                );
              })}
            </select>
            <select value={permissionMode} onChange={(e) => setPermissionMode(e.target.value)} aria-label="权限模式" title="权限保护档位">
              <option value="balanced">平衡权限</option>
              <option value="strict">严格确认</option>
              <option value="auto">高效托管</option>
            </select>
            {provider === "codex-harness" && codexAccount?.ready === false ? (
              <button className="link-btn" onClick={loginCodex} disabled={codexLoginBusy}>{codexLoginBusy ? "等待登录…" : "登录 ChatGPT"}</button>
            ) : null}
            {activeView === "chat" ? (
              <button type="button" className={`btn ${showWorkspace ? "primary" : ""}`} onClick={() => setShowWorkspace((v) => !v)}>
                工作区
              </button>
            ) : null}
          </div>
        </header>

        {activeView === "inbox" ? (
          <InboxView client={client} onOpenSession={openSession} onRefreshBadge={refreshInboxBadge} />
        ) : activeView === "schedules" ? (
          <SchedulerView client={client} providers={providerOptions} onOpenSession={openSession} onRefreshBadge={refreshInboxBadge} />
        ) : activeView === "memory" ? (
          <MemoryView client={client} />
        ) : activeView === "settings" ? (
          <SettingsView client={client} health={health} theme={theme} onThemeChange={setTheme} onUpdated={() => void refreshHealth(client)} />
        ) : (
          <>
            <section
              className={`chat ${dragActive ? "drag-over" : ""}`}
              onScroll={(e) => { const el = e.currentTarget; stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; }}
              onDragOver={(e) => { e.preventDefault(); setDragActive(true); }}
              onDragLeave={() => setDragActive(false)}
              onDrop={(e) => { e.preventDefault(); setDragActive(false); void addFiles(e.dataTransfer.files); }}
            >
              <div className="chat-inner">
                {messages.length === 0 && (
                  <div className="empty">
                    <h1>{online ? "交给我来办" : "底盘还没起来"}</h1>
                    <p>
                      {online
                        ? "多任务真并行 · 精准代码检索与 Diff 编辑 · 拖图/拖文件 · 输入 / 调用本地技能 · ⌘⇧M 随叫随到。"
                        : chassis.detail || "首次启动会自动安装 Python 依赖到 ~/.moss/venv。若失败，点左下角「重试」。"}
                    </p>
                    {online ? (
                      <div className="quick-chips">
                        <button type="button" className="btn" onClick={pickWorkingDir}>📁 绑定工作目录</button>
                        <button type="button" className="btn" onClick={() => setActiveView("schedules")}>⏰ 设个每日值班</button>
                        <button type="button" className="btn" onClick={() => setActiveView("settings")}>⚙ 配置自定义模型 / SOUL</button>
                      </div>
                    ) : window.moss?.restartChassis ? (
                      <button className="btn primary" onClick={restartChassis} disabled={restarting}>{restarting ? "正在重启…" : "启动底盘"}</button>
                    ) : null}
                  </div>
                )}

                {messages.map((m) => (
                  <article key={m.id} className={`bubble ${m.role}`}>
                    <div className="role">{m.role === "user" ? "你" : "莫丝"}</div>
                    {m.attachments?.length ? (
                      <div className="att-row">
                        {m.attachments.map((att, idx) =>
                          att.kind === "image"
                            ? <img key={att.id || idx} src={att.dataUrl} alt={att.name} className="att-img" />
                            : <span key={att.id || idx} className="badge">📄 {att.name}</span>
                        )}
                      </div>
                    ) : null}
                    {m.role === "assistant" && <ToolRail tools={m.tools} />}
                    {m.role === "assistant" && m.thinking ? <details className="thinking"><summary>深度思考过程</summary><pre>{m.thinking}</pre></details> : null}
                    {m.role === "assistant"
                      ? <div className="content md" dangerouslySetInnerHTML={{ __html: renderMarkdown(m.content || (busy ? "…" : "")) }} />
                      : <div className="content">{m.content}</div>}
                    {m.role === "assistant" && m.content && !(busy && m.id === lastAssistantId) ? (
                      <div className="msg-actions">
                        <button type="button" className="link-btn" onClick={() => navigator.clipboard?.writeText(m.content)}>复制</button>
                        {m.id === lastAssistantId ? (
                          <button type="button" className="link-btn" onClick={regenerateLast} disabled={!online || busy || queueLen > 0}>重新生成</button>
                        ) : null}
                      </div>
                    ) : null}
                  </article>
                ))}

                <ToolRail tools={liveTools} live />
                {thinking && busy ? <div className="live-thinking"><span>深度推演中</span><pre>{thinking.slice(-600)}</pre></div> : null}
                <ApprovalList
                  approvals={approvals}
                  stopping={stopping}
                  onResolve={(aid, ok, scope) => queue.resolveApproval(sessionId, aid, ok, scope)}
                />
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
                  本任务排队 {queueLen} 条
                  <button type="button" className="link-btn" onClick={() => queue.clearPending(sessionId)}>清空</button>
                </div>
              ) : null}
              {error ? <div className="error" role="alert">{error}</div> : null}

              {matchedSkills.length ? (
                <div className="skill-popup">
                  {matchedSkills.map((s) => (
                    <button type="button" key={s.name} className="skill-opt" onClick={() => setInput(`/${s.name} `)}>
                      <strong>/{s.name}</strong>
                      <span>{s.description}</span>
                    </button>
                  ))}
                </div>
              ) : null}

              {attachments.length ? (
                <div className="att-bar">
                  {attachments.map((att) => (
                    <span className="att-pill" key={att.id}>
                      {att.kind === "image" ? <img src={att.dataUrl} alt="" /> : "📄"} {att.name}
                      <button type="button" className="icon-btn" onClick={() => setAttachments((prev) => prev.filter((x) => x.id !== att.id))}>×</button>
                    </span>
                  ))}
                </div>
              ) : null}

              <footer className="composer">
                <input ref={fileInputRef} type="file" multiple hidden onChange={(e) => { void addFiles(e.target.files); e.target.value = ""; }} />
                <button type="button" className="icon-btn attach-btn" title="添加图片或文件" onClick={() => fileInputRef.current?.click()}>＋</button>
                <textarea
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onPaste={(e) => {
                    const files = Array.from(e.clipboardData?.items || []).filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean);
                    if (files.length) void addFiles(files);
                  }}
                  placeholder={online ? (stopping ? "正在等待底盘停止…" : busy ? "执行中… 输入补充可直接「插话」，或 Enter 排队下一条，Esc 停止" : "交给莫丝… 粘贴截图 / 拖入文件 / 输入 / 调用技能") : "底盘离线，等待连接"}
                  rows={2}
                  disabled={!online || stopping || currentSession.deleting}
                  onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }}
                />
                {busy || queueLen > 0 ? (
                  <div className="send-group">
                    {busy && input.trim() ? <button className="btn" onClick={() => send({ steer: true })} disabled={!online || stopping} title="不中断当前任务，立即把补充发给模型">插话</button> : null}
                    {input.trim() ? <button className="btn primary send" onClick={() => send()} disabled={!online || stopping || currentSession.deleting}>排队</button> : null}
                    <button className="btn send stop" onClick={stop} disabled={stopping} title="Esc">{stopping ? "停止中…" : "停止"}</button>
                  </div>
                ) : (
                  <button className="btn primary send" onClick={() => send()} disabled={(!input.trim() && !attachments.length) || !online || currentSession.deleting}>发送</button>
                )}
              </footer>
            </div>
          </>
        )}
      </main>

      {showWorkspace && activeView === "chat" ? (
        <WorkspacePanel
          client={client}
          workingDir={currentWorkingDir}
          skills={skills}
          onPickDir={pickWorkingDir}
          onInsertSkill={(name) => setInput(`/${name} `)}
          onClose={() => setShowWorkspace(false)}
        />
      ) : null}
    </div>
  );
}
