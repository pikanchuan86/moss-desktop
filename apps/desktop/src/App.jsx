import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createClient, loadConfig } from "./lib/api.js";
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
  const [sessionId, setSessionId] = useState("");
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [provider, setProvider] = useState(() => localStorage.getItem(PROVIDER_KEY) || "default");
  const [codexAccount, setCodexAccount] = useState(null);
  const [codexLoginBusy, setCodexLoginBusy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [status, setStatus] = useState("");
  const [thinking, setThinking] = useState("");
  const [liveTools, setLiveTools] = useState([]);
  const [error, setError] = useState("");
  const [queueLen, setQueueLen] = useState(0);
  const bottomRef = useRef(null);
  const abortRef = useRef(null);
  const stickRef = useRef(true);
  const busyRef = useRef(false);
  const queueRef = useRef([]);
  const thinkingBufRef = useRef("");
  const thinkingTimerRef = useRef(null);
  const client = useMemo(() => (config ? createClient(config) : null), [config]);

  function flushThinking(force = false) {
    if (thinkingTimerRef.current) {
      clearTimeout(thinkingTimerRef.current);
      thinkingTimerRef.current = null;
    }
    if (force || thinkingBufRef.current) {
      setThinking(thinkingBufRef.current);
    }
  }

  function appendThinking(chunk) {
    thinkingBufRef.current += chunk || "";
    if (!thinkingTimerRef.current) {
      thinkingTimerRef.current = setTimeout(() => {
        thinkingTimerRef.current = null;
        setThinking(thinkingBufRef.current);
      }, 140);
    }
  }

  const loadSessionList = useCallback(async (api = client) => {
    if (!api) return;
    const data = await api.listSessions();
    setSessions(data.sessions || []);
  }, [client]);

  useEffect(() => {
    loadConfig()
      .then((cfg) => {
        setConfig(cfg);
        if (cfg.chassis) setChassis(cfg.chassis);
      })
      .catch((e) => setError(String(e)));
    if (window.moss?.onChassisState) {
      return window.moss.onChassisState((state) => setChassis(state || {}));
    }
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
    setError("");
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
      setError(`Codex 登录失败：${e.message || e}`);
    } finally {
      setCodexLoginBusy(false);
    }
  }

  useEffect(() => {
    if (!client) return;
    let alive = true;
    let timer;
    let purged = false;
    const boot = async () => {
      try {
        const h = await client.health();
        if (!alive) return;
        setHealth(h);
        setChassis((c) => ({ ...c, ok: true, phase: "ready", detail: "底盘在线" }));
        if (!purged) {
          purged = true;
          try {
            await client.purgeEmpty();
          } catch {
            /* ignore */
          }
        }
        await loadSessionList(client);
        setError("");
      } catch (e) {
        if (!alive) return;
        if (chassis.phase !== "bootstrap" && chassis.phase !== "starting") {
          setError(`底盘未就绪：${chassis.detail || e.message || e}`);
        }
        timer = setTimeout(boot, 1200);
      }
    };
    boot();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, loadSessionList]);

  useEffect(() => {
    if (stickRef.current) bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, thinking, status, liveTools, queueLen]);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape" && abortRef.current) {
        e.preventDefault();
        stop();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const onClick = (e) => {
      const btn = e.target.closest?.(".md-copy");
      if (!btn) return;
      e.preventDefault();
      const code = btn.closest(".md-code-wrap")?.querySelector("code")?.textContent || "";
      navigator.clipboard?.writeText(code).then(() => {
        const prev = btn.textContent;
        btn.textContent = "已复制";
        setTimeout(() => {
          btn.textContent = prev || "复制";
        }, 1200);
      });
    };
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);

  async function openSession(id, api = client) {
    if (!api) return;
    const data = await api.getSession(id);
    setSessionId(id);
    setMessages(
      (data.messages || []).map((m) => ({
        id: m.id,
        role: m.role,
        content: m.content,
        thinking: m.thinking,
        tools: Array.isArray(m.tools) ? m.tools : [],
      }))
    );
    thinkingBufRef.current = "";
    flushThinking(true);
    setThinking("");
    setStatus("");
    setLiveTools([]);
    setError("");
    stickRef.current = true;
  }

  async function newChat() {
    if (!client || !health?.ok) return;
    // 丢掉未发言的空会话,避免侧栏堆积「新对话」
    if (sessionId && messages.length === 0) {
      try {
        await client.deleteSession(sessionId);
      } catch {
        /* ignore */
      }
    }
    const s = await client.createSession();
    setSessionId(s.id);
    setMessages([]);
    setThinking("");
    setLiveTools([]);
    setStatus("");
    setError("");
    await loadSessionList();
  }

  async function removeSession(id) {
    if (!client) return;
    await client.deleteSession(id);
    const next = sessions.filter((s) => s.id !== id);
    setSessions(next);
    if (sessionId === id) {
      setSessionId("");
      setMessages([]);
    }
  }

  async function cleanupSessions() {
    if (!client) return;
    await client.purgeEmpty();
    const junk = /^(model-test|flagship|grok-test|control-test|deep-use|fast-tool)/i;
    const doomed = sessions.filter(
      (s) => junk.test(s.title || "") || (s.messageCount || 0) === 0
    );
    for (const s of doomed) {
      try {
        await client.deleteSession(s.id);
      } catch {
        /* ignore */
      }
    }
    await loadSessionList();
    if (sessionId && doomed.some((s) => s.id === sessionId)) {
      setSessionId("");
      setMessages([]);
    }
  }

  async function restartChassis() {
    if (!window.moss?.restartChassis) return;
    setRestarting(true);
    setError("");
    try {
      const res = await window.moss.restartChassis();
      setChassis(res.chassis || {});
      if (res.ok && client) {
        const h = await client.health();
        setHealth(h);
        await loadSessionList(client);
      } else if (!res.ok) setError(res.error || res.chassis?.detail || "重启失败");
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setRestarting(false);
    }
  }

  function stop() {
    abortRef.current?.abort();
    flushThinking(true);
    setStatus("已停止");
  }

  function clearQueue() {
    queueRef.current = [];
    setQueueLen(0);
  }

  async function send(promptOverride) {
    const opts =
      promptOverride && typeof promptOverride === "object" ? promptOverride : null;
    const regenerate = Boolean(opts?.regenerate);
    const fromQueue = typeof promptOverride === "string";
    const prompt = regenerate
      ? ""
      : (fromQueue ? promptOverride : input).trim();
    if ((!prompt && !regenerate) || !client || !health?.ok) return;

    if (!regenerate && busyRef.current) {
      if (queueRef.current.length >= 8) {
        setError("排队已满（最多 8 条），请稍后再发");
        return;
      }
      queueRef.current.push(prompt);
      setQueueLen(queueRef.current.length);
      if (!fromQueue) setInput("");
      setStatus(`已排队 · ${queueRef.current.length}`);
      return;
    }

    if (regenerate && busyRef.current) {
      setError("生成中，请先停止再重新生成");
      return;
    }

    busyRef.current = true;
    setBusy(true);
    setError("");
    if (!fromQueue && !regenerate) setInput("");
    setStatus(regenerate ? "重新生成…" : "发送中…");
    thinkingBufRef.current = "";
    flushThinking(true);
    setThinking("");
    setLiveTools([]);
    stickRef.current = true;

    let sid = sessionId;
    if (!sid) {
      if (regenerate) {
        busyRef.current = false;
        setBusy(false);
        setError("没有可重新生成的会话");
        return;
      }
      const s = await client.createSession(prompt.slice(0, 28) || "新对话");
      sid = s.id;
      setSessionId(sid);
      setSessions((prev) => [s, ...prev]);
    }

    if (regenerate) {
      setMessages((prev) => {
        const next = [...prev];
        while (next.length && next[next.length - 1].role === "assistant") next.pop();
        return next;
      });
    } else {
      const localId = `local-${Date.now()}`;
      setMessages((prev) => [...prev, { id: localId, role: "user", content: prompt }]);
    }

    let assistant = {
      id: `a-${Date.now()}`,
      role: "assistant",
      content: "",
      thinking: "",
      tools: [],
    };
    setMessages((prev) => [...prev, assistant]);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await client.chat({
        sessionId: sid,
        prompt,
        provider,
        regenerate,
        signal: controller.signal,
        onEvent: (event, nextSid) => {
          if (nextSid && nextSid !== sid) {
            sid = nextSid;
            setSessionId(nextSid);
          }
          if (event.type === "status") setStatus(event.text || "");
          if (event.type === "thinking") {
            appendThinking(event.text || "");
            assistant = {
              ...assistant,
              thinking: (assistant.thinking || "") + (event.text || ""),
            };
          }
          if (event.type === "tool") {
            const name = event.name || "tool";
            const state = event.text || "running";
            let preview = event.preview || "";
            if (!preview && state === "running" && event.args != null) {
              let args = event.args;
              if (typeof args === "string") {
                try {
                  args = JSON.parse(args);
                } catch {
                  preview = args.slice(0, 80);
                }
              }
              if (!preview && args && typeof args === "object") {
                preview =
                  args.command ||
                  args.path ||
                  args.url ||
                  args.query ||
                  args.content ||
                  JSON.stringify(args).slice(0, 80);
              }
            }
            setLiveTools((prev) => {
              const others = prev.filter((t) => !(t.name === name && t.state === "running"));
              return [...others, { name, state, preview: String(preview || "") }];
            });
            if (state === "done") {
              assistant = {
                ...assistant,
                tools: [
                  ...(assistant.tools || []),
                  { name, state, preview: String(event.preview || preview || "") },
                ],
              };
              setMessages((prev) => prev.map((m) => (m.id === assistant.id ? { ...assistant } : m)));
            }
          }
          if (event.type === "text") {
            flushThinking(true);
            assistant = {
              ...assistant,
              content: (assistant.content || "") + (event.text || ""),
            };
            setMessages((prev) => prev.map((m) => (m.id === assistant.id ? { ...assistant } : m)));
          }
          if (event.type === "error") {
            setError(event.text || "出错了");
            setStatus("");
          }
          if (event.type === "done") {
            flushThinking(true);
            setStatus("");
          }
        },
      });
      await loadSessionList();
    } catch (e) {
      if (e.name === "AbortError") {
        setStatus("已停止");
        if (!assistant.content) {
          setMessages((prev) =>
            prev.map((m) => (m.id === assistant.id ? { ...assistant, content: "（已停止）" } : m))
          );
        }
      } else {
        setError(e.message || String(e));
        if (!assistant.content) {
          setMessages((prev) => prev.filter((m) => m.id !== assistant.id));
        }
      }
    } finally {
      flushThinking(true);
      busyRef.current = false;
      setBusy(false);
      abortRef.current = null;
      setLiveTools([]);
      const next = queueRef.current.shift();
      setQueueLen(queueRef.current.length);
      if (next) {
        queueMicrotask(() => {
          send(next);
        });
      }
    }
  }

  function copyText(text) {
    if (!text) return;
    navigator.clipboard?.writeText(text);
  }

  function regenerateLast() {
    if (busy || !sessionId) return;
    const last = [...messages].reverse().find((m) => m.role === "assistant");
    const lastUser = [...messages].reverse().find((m) => m.role === "user");
    if (!last || !lastUser) return;
    send({ regenerate: true });
  }

  const online = Boolean(health?.ok || chassis.ok);
  const phaseLabel =
    chassis.phase === "bootstrap"
      ? "正在安装运行环境…"
      : chassis.phase === "starting"
        ? "底盘启动中…"
        : online
          ? "底盘在线"
          : "底盘离线";

  const visibleSessions = sessions.filter((s) => (s.messageCount || 0) > 0 || s.id === sessionId);
  const lastAssistantId = [...messages].reverse().find((m) => m.role === "assistant")?.id;

  return (
    <div className="app" data-theme="light">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">MOSS</div>
          <div className="brand-sub">数字员工 · 莫丝</div>
        </div>
        <button className="btn primary" onClick={newChat} disabled={!client || !online}>
          新对话
        </button>
        <div className="session-list">
          {visibleSessions.map((s) => (
            <div
              key={s.id}
              className={`session-item ${s.id === sessionId ? "active" : ""}`}
              onClick={() => openSession(s.id)}
            >
              <span className="session-title">{s.title}</span>
              <button
                className="icon-btn"
                onClick={(e) => {
                  e.stopPropagation();
                  removeSession(s.id);
                }}
                aria-label="删除"
              >
                ×
              </button>
            </div>
          ))}
        </div>
        <div className="sidebar-foot">
          <div className={`dot ${online ? "ok" : "bad"}`} />
          <span>{phaseLabel}</span>
          <button className="link-btn" onClick={cleanupSessions} disabled={!client || !online} title="清理空会话和测试会话">
            清理
          </button>
          {!online ? (
            <button className="link-btn" onClick={restartChassis} disabled={restarting}>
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
                return (
                  <option key={p.id} value={p.id}>
                    {label}
                    {model}
                    {ready}
                  </option>
                );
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
                    : chassis.detail ||
                      "首次启动会自动安装 Python 依赖到 ~/.moss/venv。若失败，点左下角「重试」。"}
                </p>
                {!online ? (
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
                      <span
                        key={`${t.name}-${i}`}
                        className="tool-chip done"
                        title={t.preview || t.name}
                      >
                        {t.name}
                        {t.preview ? (
                          <em className="tool-preview">
                            {t.preview.length > 42 ? `${t.preview.slice(0, 42)}…` : t.preview}
                          </em>
                        ) : null}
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
                  <div
                    className="content md"
                    dangerouslySetInnerHTML={{
                      __html: renderMarkdown(m.content || (busy ? "…" : "")),
                    }}
                  />
                ) : (
                  <div className="content">{m.content}</div>
                )}
                {m.role === "assistant" && m.content && !(busy && m.id === lastAssistantId) ? (
                  <div className="msg-actions">
                    <button type="button" className="link-btn" onClick={() => copyText(m.content)}>
                      复制
                    </button>
                    {m.id === lastAssistantId ? (
                      <button
                        type="button"
                        className="link-btn"
                        onClick={regenerateLast}
                        disabled={!online || busy}
                      >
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
                  <span
                    key={`${t.name}-${t.state}-${i}`}
                    className={`tool-chip ${t.state}`}
                    title={t.preview || t.name}
                  >
                    {t.state === "running" ? "using computer · " : ""}
                    {t.name}
                    {t.preview ? (
                      <em className="tool-preview">
                        {t.preview.length > 42 ? `${t.preview.slice(0, 42)}…` : t.preview}
                      </em>
                    ) : null}
                  </span>
                ))}
              </div>
            ) : null}
            {thinking && busy ? (
              <div className="live-thinking">
                <span>思考中</span>
                <pre>{thinking.slice(-480)}</pre>
              </div>
            ) : null}
            <div ref={bottomRef} />
          </div>
        </section>

        <div className="composer-wrap">
          {status ? <div className="status">{status}</div> : null}
          {queueLen > 0 ? (
            <div className="status queue">
              队列 {queueLen} 条
              <button type="button" className="link-btn" onClick={clearQueue}>
                清空
              </button>
            </div>
          ) : null}
          {error ? <div className="error">{error}</div> : null}
          <footer className="composer">
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={
                online
                  ? busy
                    ? "生成中… Enter 可排队下一条，Esc 停止"
                    : "交给莫丝… 例如：打开 https://github.com"
                  : "底盘离线，先点「启动底盘」"
              }
              rows={2}
              disabled={!online}
              onKeyDown={(e) => {
                if (e.key === "Escape" && busy) {
                  e.preventDefault();
                  stop();
                  return;
                }
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  send();
                }
              }}
            />
            {busy ? (
              <div className="send-group">
                {input.trim() ? (
                  <button className="btn primary send" onClick={() => send()} title="加入队列">
                    排队
                  </button>
                ) : null}
                <button className="btn send stop" onClick={stop} title="Esc">
                  停止
                </button>
              </div>
            ) : (
              <button className="btn primary send" onClick={() => send()} disabled={!input.trim() || !online}>
                发送
              </button>
            )}
          </footer>
        </div>
      </main>
    </div>
  );
}
