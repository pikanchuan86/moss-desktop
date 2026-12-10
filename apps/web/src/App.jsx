import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { createCloudClient } from "./lib/api.js";
import { createSessionQueue } from "./lib/session-queue.js";
import { renderMarkdown } from "./lib/markdown.js";
import { CitationBar, ToolRail } from "./components/ToolCards.jsx";
import { InboxView, IntelRadarView, KnowledgeView, MemoryView, SchedulerView, SettingsView } from "./components/WorkspaceViews.jsx";

const TOKEN_KEY = "ding.token";
const THEME_KEY = "ding.theme";
const PROVIDER_KEY = "ding.provider";

async function readAttachment(file) {
  if (file.type?.startsWith("image/")) {
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("读取图片失败"));
      reader.readAsDataURL(file);
    });
    return { id: `${Date.now()}-${Math.random().toString(36).slice(2)}`, kind: "image", name: file.name || "image.png", dataUrl };
  }
  return { id: `${Date.now()}-${Math.random().toString(36).slice(2)}`, kind: "file", name: file.name, text: (await file.text()).slice(0, 16000) };
}

export default function App() {
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_KEY) || "");
  const [health, setHealth] = useState(null);
  const [user, setUser] = useState(null);
  const [booting, setBooting] = useState(true);
  const [showAuth, setShowAuth] = useState(false);
  const [authMode, setAuthMode] = useState("login");
  const [authForm, setAuthForm] = useState({ email: "", name: "", password: "" });
  const [authError, setAuthError] = useState("");
  const [sessions, setSessions] = useState([]);
  const [sessionQuery, setSessionQuery] = useState("");
  const [skills, setSkills] = useState([]);
  const [activeView, setActiveView] = useState("chat");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState([]);
  const [provider, setProvider] = useState(() => localStorage.getItem(PROVIDER_KEY) || "auto");
  const [theme, setTheme] = useState(() => localStorage.getItem(THEME_KEY) || "light");
  const [unreadInbox, setUnreadInbox] = useState(0);
  const bottomRef = useRef(null);
  const fileInputRef = useRef(null);
  const tokenRef = useRef(token);
  tokenRef.current = token;

  const client = useMemo(() => createCloudClient({ getToken: () => tokenRef.current }), []);

  const loadSessions = useCallback(async (q = sessionQuery) => {
    if (!user) return;
    const data = await client.listSessions({ q });
    setSessions(data.sessions || []);
  }, [client, user, sessionQuery]);

  const refreshInboxBadge = useCallback(async () => {
    if (!user) return;
    try { setUnreadInbox((await client.listInbox()).unread || 0); } catch { /* ignore */ }
  }, [client, user]);

  const [queue] = useState(() => createSessionQueue({
    getClient: () => client,
    maxConcurrent: 4,
    onSessionCreated: (s) => setSessions((prev) => [s, ...prev.filter((x) => x.id !== s.id)]),
    onSettled: () => { void loadSessions(); void refreshInboxBadge(); },
  }));
  const queueState = useSyncExternalStore(queue.subscribe, queue.getSnapshot);
  const sessionId = queueState.activeSessionId;
  const currentSession = queueState.sessions[sessionId];
  const { messages, busy, stopping, status, thinking, liveTools, pendingCount: queueLen, error } = currentSession;

  const refreshHealth = useCallback(async () => {
    try {
      const h = await client.health();
      setHealth(h);
      if (h.user) {
        setUser(h.user);
        setUnreadInbox(h.unreadInbox || 0);
        return h;
      }
      if (h.openAccess) {
        const res = await client.guest();
        localStorage.setItem(TOKEN_KEY, res.token);
        setToken(res.token);
        tokenRef.current = res.token;
        setUser(res.user);
        setUnreadInbox(0);
        return { ...h, authenticated: true, user: res.user };
      }
      setUser(null);
      setUnreadInbox(0);
      if (!h.hasUsers) setAuthMode("register");
      return h;
    } finally {
      setBooting(false);
    }
  }, [client]);

  useEffect(() => { void refreshHealth().catch((e) => setAuthError(String(e.message || e))); }, [refreshHealth]);
  useEffect(() => { localStorage.setItem(THEME_KEY, theme); }, [theme]);
  useEffect(() => { localStorage.setItem(PROVIDER_KEY, provider); }, [provider]);

  useEffect(() => {
    if (!user) return;
    void loadSessions("");
    void client.listSkills().then((d) => setSkills(d.skills || [])).catch(() => {});
  }, [user, client, loadSessions]);

  useEffect(() => {
    if (!user) return;
    const timer = setTimeout(() => void loadSessions(sessionQuery), 150);
    return () => clearTimeout(timer);
  }, [user, sessionQuery, loadSessions]);

  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: "smooth" }); }, [messages, thinking, status, liveTools]);

  useEffect(() => {
    const onClick = (e) => {
      const btn = e.target.closest?.(".md-copy");
      if (!btn) return;
      const code = btn.closest(".md-code-wrap")?.querySelector("code")?.textContent || "";
      navigator.clipboard?.writeText(code).then(() => {
        btn.textContent = "已复制";
        setTimeout(() => { btn.textContent = "复制"; }, 1200);
      });
    };
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);

  const providerOptions = useMemo(() => {
    const list = [];
    for (const [id, meta] of Object.entries(health?.providers || {})) {
      list.push({ id, label: meta.label || id, model: meta.model, ready: meta.ready });
    }
    return list.length ? list : [{ id: "auto", label: "智能路由 Auto", model: "smart-router", ready: false }];
  }, [health]);

  async function submitAuth(e) {
    e.preventDefault();
    setAuthError("");
    try {
      const res = authMode === "register"
        ? await client.register(authForm)
        : await client.login({ email: authForm.email, password: authForm.password });
      localStorage.setItem(TOKEN_KEY, res.token);
      setToken(res.token);
      tokenRef.current = res.token;
      setUser(res.user);
      setShowAuth(false);
      queue.resetAll();
      await refreshHealth();
    } catch (err) {
      setAuthError(String(err.message || err));
    }
  }

  async function logout() {
    try { await client.logout(); } catch { /* ignore */ }
    localStorage.removeItem(TOKEN_KEY);
    setToken("");
    tokenRef.current = "";
    setUser(null);
    setSessions([]);
    queue.resetAll();
    if (health?.openAccess) {
      setShowAuth(false);
      await refreshHealth();
    }
  }

  async function addFiles(fileList) {
    const list = [];
    for (const f of Array.from(fileList || []).slice(0, 6)) {
      try { list.push(await readAttachment(f)); } catch { /* skip */ }
    }
    if (list.length) setAttachments((prev) => [...prev, ...list].slice(0, 6));
  }

  function send({ regenerate = false, steer = false } = {}) {
    const id = queue.getSnapshot().activeSessionId;
    if (steer && busy && input.trim()) {
      const t = input.trim();
      setInput("");
      void queue.steerSession(id, t).catch((e) => queue.setError(id, e.message));
      return;
    }
    if (!regenerate && !input.trim() && !attachments.length) return;
    try {
      queue.enqueue({ sessionId: id, provider, prompt: regenerate ? "" : input, regenerate, attachments: regenerate ? [] : attachments });
      setInput("");
      setAttachments([]);
    } catch (e) { queue.setError(id, e.message); }
  }

  const slashMatch = input.match(/^\/([^\s]*)$/);
  const matchedSkills = slashMatch ? skills.filter((s) => s.name.toLowerCase().includes(slashMatch[1].toLowerCase())).slice(0, 6) : [];
  const lastAssistantId = [...messages].reverse().find((m) => m.role === "assistant")?.id;

  if (booting && !user) {
    return (
      <div className="auth-shell" data-theme={theme}>
        <div className="auth-card">
          <div className="brand-mark">DING YUANYING · CLOUD</div>
          <h1>丁元英</h1>
          <p className="muted">正在进入对话工作台…</p>
        </div>
      </div>
    );
  }

  if (!user || showAuth) {
    return (
      <div className="auth-shell" data-theme={theme}>
        <form className="auth-card" onSubmit={submitAuth}>
          <div className="brand-mark">DING YUANYING · CLOUD</div>
          <h1>丁元英 · 市场规律与增长策略大师</h1>
          <p className="muted">
            {health && !health.hasUsers
              ? "注册管理员账号可配置团队品牌语境与模型；平时可直接免注册对话。"
              : "登录你的丁元英云端工作台，跨设备同步历史记录。"}
          </p>
          <input type="email" required value={authForm.email} onChange={(e) => setAuthForm({ ...authForm, email: e.target.value })} placeholder="工作邮箱" />
          {authMode === "register" ? (
            <input value={authForm.name} onChange={(e) => setAuthForm({ ...authForm, name: e.target.value })} placeholder="昵称 / 姓名" />
          ) : null}
          <input type="password" required minLength={6} value={authForm.password} onChange={(e) => setAuthForm({ ...authForm, password: e.target.value })} placeholder="密码（至少 6 位）" />
          {authError ? <div className="error">{authError}</div> : null}
          <button type="submit" className="btn primary">{authMode === "register" ? "注册并进入工作台" : "登录"}</button>
          <button type="button" className="link-btn" onClick={() => { setAuthMode(authMode === "login" ? "register" : "login"); setAuthError(""); }}>
            {authMode === "login" ? "没有账号？去注册" : "已有账号？去登录"}
          </button>
          {health?.openAccess && user ? (
            <button type="button" className="link-btn" onClick={() => setShowAuth(false)}>返回直接对话</button>
          ) : null}
        </form>
      </div>
    );
  }

  const visibleSessions = [
    ...Object.entries(queueState.sessions).filter(([id, s]) => s.draft && (id === sessionId || s.busy || s.pendingCount)).map(([id]) => ({ id, title: "新营销任务", draft: true })),
    ...sessions,
  ];

  const switchView = (v) => { setActiveView(v); setDrawerOpen(false); };

  return (
    <div className="app" data-theme={theme}>
      {drawerOpen ? <div className="drawer-mask" onClick={() => setDrawerOpen(false)} /> : null}
      <aside className={`sidebar ${drawerOpen ? "open" : ""}`}>
        <div className="brand">
          <div className="brand-row">
            <span className="brand-mark">DING YUANYING</span>
            <button type="button" className="icon-btn" onClick={() => setTheme((t) => (t === "light" ? "dark" : "light"))}>{theme === "light" ? "☾" : "☀"}</button>
          </div>
          <div className="brand-sub">市场规律与增长策略大师 · 丁元英</div>
        </div>

        <button className="btn primary" onClick={() => { queue.createDraft(); switchView("chat"); setInput(""); setAttachments([]); }}>+ 新营销任务</button>

        <nav className="nav-tabs">
          <button type="button" className={activeView === "chat" ? "active" : ""} onClick={() => switchView("chat")}>对话</button>
          <button type="button" className={activeView === "intel" ? "active" : ""} onClick={() => switchView("intel")}>情报</button>
          <button type="button" className={activeView === "knowledge" ? "active" : ""} onClick={() => switchView("knowledge")}>知识</button>
          <button type="button" className={activeView === "inbox" ? "active" : ""} onClick={() => switchView("inbox")}>
            收件{unreadInbox > 0 ? <span className="nav-badge">{unreadInbox}</span> : null}
          </button>
          <button type="button" className={activeView === "schedules" ? "active" : ""} onClick={() => switchView("schedules")}>值班</button>
          <button type="button" className={activeView === "memory" ? "active" : ""} onClick={() => switchView("memory")}>记忆</button>
          <button type="button" className={activeView === "settings" ? "active" : ""} onClick={() => switchView("settings")}>设置</button>
        </nav>

        <input className="sidebar-search" value={sessionQuery} onChange={(e) => setSessionQuery(e.target.value)} placeholder="搜索营销任务…" />

        <div className="session-list">
          {visibleSessions.map((s) => {
            const state = queueState.sessions[s.id];
            const tag = state?.busy ? " · 研判中" : state?.pendingCount ? " · 排队中" : "";
            return (
              <div key={s.id} className={`session-item ${activeView === "chat" && s.id === sessionId ? "active" : ""}`} onClick={() => { switchView("chat"); void queue.openSession(s.id); }}>
                {state?.busy ? <span className="pulse-dot" /> : null}
                <span className="session-title">{s.pinned ? "★ " : ""}{s.title}{tag}</span>
                {!s.draft ? (
                  <button className="icon-btn" onClick={async (e) => { e.stopPropagation(); await client.updateSession(s.id, { pinned: !s.pinned }); void loadSessions(); }}>{s.pinned ? "★" : "☆"}</button>
                ) : null}
                <button className="icon-btn" onClick={async (e) => { e.stopPropagation(); await queue.deleteSession(s.id); setSessions((p) => p.filter((x) => x.id !== s.id)); }}>×</button>
              </div>
            );
          })}
        </div>

        <div className="sidebar-foot">
          <div className="dot ok" />
          {String(user.email || "").endsWith("@guest.local") ? (
            <>
              <span>免注册直聊</span>
              <button type="button" className="link-btn" onClick={() => { setAuthMode(health?.hasUsers ? "login" : "register"); setShowAuth(true); }}>账号</button>
            </>
          ) : (
            <>
              <span>{user.name} · {user.role}</span>
              <button type="button" className="link-btn" onClick={() => void logout()}>退出</button>
            </>
          )}
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div className="top-left">
            <button type="button" className="icon-btn mobile-menu" onClick={() => setDrawerOpen((v) => !v)}>☰</button>
            <div className="top-title">丁元英 · 市场大师</div>
          </div>
          <div className="top-actions">
            <select value={provider} onChange={(e) => setProvider(e.target.value)}>
              {providerOptions.map((p) => (
                <option key={p.id} value={p.id}>{p.label}{p.model ? ` · ${p.model}` : ""}{p.ready === false ? " · 待配Key" : ""}</option>
              ))}
            </select>
          </div>
        </header>

        {activeView === "intel" ? <IntelRadarView client={client} user={user} onRefreshBadge={refreshInboxBadge} /> :
         activeView === "knowledge" ? <KnowledgeView client={client} user={user} /> :
         activeView === "inbox" ? <InboxView client={client} onOpenSession={(id) => { switchView("chat"); void queue.openSession(id); }} onRefreshBadge={refreshInboxBadge} /> :
         activeView === "schedules" ? <SchedulerView client={client} providers={providerOptions} onOpenSession={(id) => { switchView("chat"); void queue.openSession(id); }} onRefreshBadge={refreshInboxBadge} /> :
         activeView === "memory" ? <MemoryView client={client} /> :
         activeView === "settings" ? <SettingsView client={client} user={user} health={health} theme={theme} onThemeChange={setTheme} onUpdated={() => void refreshHealth()} /> : (
          <>
            <section className="chat">
              <div className="chat-inner">
                {messages.length === 0 ? (
                  <div className="empty">
                    <h1>今天要攻克哪个市场问题？</h1>
                    <p>输入 <code>/</code> 调出内置营销技能（竞品拆解、舆情研判、活动策划、爆款文案），或粘贴海报/数据图直接分析。</p>
                    <div className="quick-chips">
                      {skills.slice(0, 4).map((s) => (
                        <button key={s.name} type="button" className="btn" onClick={() => setInput(`/${s.name} `)}>/{s.name}</button>
                      ))}
                      <button type="button" className="btn" onClick={() => switchView("intel")}>📡 打开情报雷达</button>
                    </div>
                  </div>
                ) : null}

                {messages.map((m) => (
                  <article key={m.id} className={`bubble ${m.role}`}>
                    <div className="role">{m.role === "user" ? user.name : "丁元英"}</div>
                    {m.attachments?.length ? (
                      <div className="att-row">
                        {m.attachments.map((att, idx) => att.kind === "image" ? <img key={idx} src={att.dataUrl} alt={att.name} className="att-img" /> : <span key={idx} className="badge">📄 {att.name}</span>)}
                      </div>
                    ) : null}
                    {m.role === "assistant" ? <ToolRail tools={m.tools} /> : null}
                    {m.role === "assistant" && m.thinking ? <details className="thinking"><summary>策略推演过程</summary><pre>{m.thinking}</pre></details> : null}
                    {m.role === "assistant"
                      ? <div className="content md" dangerouslySetInnerHTML={{ __html: renderMarkdown(m.content || (busy ? "…" : "")) }} />
                      : <div className="content">{m.content}</div>}
                    {m.role === "assistant" ? <CitationBar citations={m.citations} /> : null}
                    {m.role === "assistant" && m.content && !(busy && m.id === lastAssistantId) ? (
                      <div className="msg-actions">
                        <button type="button" className="link-btn" onClick={() => navigator.clipboard?.writeText(m.content)}>复制</button>
                        {m.id === lastAssistantId ? <button type="button" className="link-btn" onClick={() => send({ regenerate: true })} disabled={busy || queueLen > 0}>重新生成</button> : null}
                      </div>
                    ) : null}
                  </article>
                ))}

                <ToolRail tools={liveTools} live />
                {thinking && busy ? <div className="live-thinking"><span>策略推演中</span><pre>{thinking.slice(-500)}</pre></div> : null}
                <div ref={bottomRef} />
              </div>
            </section>

            <div className="composer-wrap">
              {status ? <div className="status">{status}</div> : null}
              {queueLen > 0 ? <div className="status">排队 {queueLen} 条 <button type="button" className="link-btn" onClick={() => queue.clearPending(sessionId)}>清空</button></div> : null}
              {error ? <div className="error">{error}</div> : null}

              {matchedSkills.length ? (
                <div className="skill-popup">
                  {matchedSkills.map((s) => (
                    <button type="button" key={s.name} className="skill-opt" onClick={() => setInput(`/${s.name} `)}>
                      <strong>/{s.name}</strong><span>{s.description}</span>
                    </button>
                  ))}
                </div>
              ) : null}

              {attachments.length ? (
                <div className="att-bar">
                  {attachments.map((att) => (
                    <span className="att-pill" key={att.id}>
                      {att.kind === "image" ? <img src={att.dataUrl} alt="" /> : "📄"} {att.name}
                      <button type="button" className="icon-btn" onClick={() => setAttachments((p) => p.filter((x) => x.id !== att.id))}>×</button>
                    </span>
                  ))}
                </div>
              ) : null}

              <footer className="composer">
                <input ref={fileInputRef} type="file" multiple hidden onChange={(e) => { void addFiles(e.target.files); e.target.value = ""; }} />
                <button type="button" className="icon-btn attach-btn" onClick={() => fileInputRef.current?.click()} title="上传海报/数据图或文档">＋</button>
                <textarea
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onPaste={(e) => {
                    const files = Array.from(e.clipboardData?.items || []).filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean);
                    if (files.length) void addFiles(files);
                  }}
                  placeholder={busy ? "研判中… 输入补充可「插话」或排队" : "输入市场问题，或键入 / 调用营销技能…"}
                  rows={2}
                  disabled={stopping}
                  onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }}
                />
                {busy || queueLen > 0 ? (
                  <div className="send-group">
                    {busy && input.trim() ? <button className="btn" onClick={() => send({ steer: true })}>插话</button> : null}
                    {input.trim() ? <button className="btn primary send" onClick={() => send()}>排队</button> : null}
                    <button className="btn send stop" onClick={() => void queue.stopSession(sessionId)} disabled={stopping}>停止</button>
                  </div>
                ) : (
                  <button className="btn primary send" onClick={() => send()} disabled={!input.trim() && !attachments.length}>发送</button>
                )}
              </footer>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
