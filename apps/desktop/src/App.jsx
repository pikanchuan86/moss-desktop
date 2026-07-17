import { useEffect, useMemo, useRef, useState } from "react";
import { createClient, loadConfig } from "./lib/api.js";

const PROVIDERS = [
  { id: "default", label: "Step" },
  { id: "kimi-coding", label: "Kimi" },
  { id: "custom:deepseek-ark", label: "DeepSeek" },
];

export default function App() {
  const [config, setConfig] = useState(null);
  const [health, setHealth] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sessionId, setSessionId] = useState("");
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [provider, setProvider] = useState("default");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [thinking, setThinking] = useState("");
  const [error, setError] = useState("");
  const bottomRef = useRef(null);
  const client = useMemo(() => (config ? createClient(config) : null), [config]);

  useEffect(() => {
    loadConfig().then(setConfig).catch((e) => setError(String(e)));
  }, []);

  useEffect(() => {
    if (!client) return;
    let alive = true;
    (async () => {
      try {
        const h = await client.health();
        if (!alive) return;
        setHealth(h);
        const data = await client.listSessions();
        if (!alive) return;
        setSessions(data.sessions || []);
        if (data.sessions?.[0]) {
          await openSession(data.sessions[0].id, client);
        }
      } catch (e) {
        if (alive) setError(`底盘未就绪：${e.message || e}`);
      }
    })();
    return () => {
      alive = false;
    };
  }, [client]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, thinking, status]);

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
      }))
    );
    setThinking("");
    setStatus("");
    setError("");
  }

  async function newChat() {
    if (!client) return;
    const s = await client.createSession();
    setSessions((prev) => [s, ...prev]);
    setSessionId(s.id);
    setMessages([]);
    setThinking("");
    setStatus("");
  }

  async function removeSession(id) {
    if (!client) return;
    await client.deleteSession(id);
    const next = sessions.filter((s) => s.id !== id);
    setSessions(next);
    if (sessionId === id) {
      if (next[0]) await openSession(next[0].id);
      else {
        setSessionId("");
        setMessages([]);
      }
    }
  }

  async function send() {
    const prompt = input.trim();
    if (!prompt || !client || busy) return;
    setBusy(true);
    setError("");
    setInput("");
    setStatus("发送中…");
    setThinking("");
    const localId = `local-${Date.now()}`;
    setMessages((prev) => [...prev, { id: localId, role: "user", content: prompt }]);
    let assistant = { id: `a-${Date.now()}`, role: "assistant", content: "", thinking: "" };
    setMessages((prev) => [...prev, assistant]);

    try {
      const sid = await client.chat({
        sessionId,
        prompt,
        provider,
        onEvent: (event, nextSid) => {
          if (nextSid && nextSid !== sessionId) setSessionId(nextSid);
          if (event.type === "status") setStatus(event.text || "");
          if (event.type === "thinking") {
            setThinking((t) => t + (event.text || ""));
            assistant = { ...assistant, thinking: (assistant.thinking || "") + (event.text || "") };
          }
          if (event.type === "text") {
            assistant = { ...assistant, content: (assistant.content || "") + (event.text || "") };
            setMessages((prev) => prev.map((m) => (m.id === assistant.id ? { ...assistant } : m)));
          }
          if (event.type === "error") {
            setError(event.text || "出错了");
            setStatus("");
          }
          if (event.type === "done") setStatus("");
        },
      });
      if (sid) {
        const data = await client.listSessions();
        setSessions(data.sessions || []);
      }
    } catch (e) {
      setError(e.message || String(e));
      setMessages((prev) => prev.filter((m) => m.id !== assistant.id));
    } finally {
      setBusy(false);
      setStatus("");
    }
  }

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">MOSS</div>
          <div className="brand-sub">数字员工 · 莫丝</div>
        </div>
        <button className="btn primary" onClick={newChat} disabled={!client}>
          新对话
        </button>
        <div className="session-list">
          {sessions.map((s) => (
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
          <div className={`dot ${health?.ok ? "ok" : "bad"}`} />
          <span>{health?.ok ? "底盘在线" : "底盘离线"}</span>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div className="top-title">莫丝</div>
          <div className="top-actions">
            <select value={provider} onChange={(e) => setProvider(e.target.value)}>
              {PROVIDERS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                  {health?.providers?.[p.id]?.ready === false ? " · 未配置" : ""}
                </option>
              ))}
            </select>
          </div>
        </header>

        <section className="chat">
          {messages.length === 0 && (
            <div className="empty">
              <h1>莫丝已就位</h1>
              <p>给结论，可执行，可溯源。密钥写在 ~/.moss/.env（也可复用 ~/.hermes/.env）。</p>
            </div>
          )}
          {messages.map((m) => (
            <article key={m.id} className={`bubble ${m.role}`}>
              <div className="role">{m.role === "user" ? "你" : "莫丝"}</div>
              {m.role === "assistant" && m.thinking ? (
                <details className="thinking">
                  <summary>思考过程</summary>
                  <pre>{m.thinking}</pre>
                </details>
              ) : null}
              <div className="content">{m.content || (busy && m.role === "assistant" ? "…" : "")}</div>
            </article>
          ))}
          {thinking && busy ? (
            <div className="live-thinking">
              <span>思考中</span>
              <pre>{thinking.slice(-800)}</pre>
            </div>
          ) : null}
          {status ? <div className="status">{status}</div> : null}
          {error ? <div className="error">{error}</div> : null}
          <div ref={bottomRef} />
        </section>

        <footer className="composer">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="交给莫丝…"
            rows={2}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }}
          />
          <button className="btn primary send" onClick={send} disabled={busy || !input.trim()}>
            {busy ? "…" : "发送"}
          </button>
        </footer>
      </main>
    </div>
  );
}
