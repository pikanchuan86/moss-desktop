import { useCallback, useEffect, useState } from "react";
import { renderMarkdown } from "../lib/markdown.js";

export function InboxView({ client, onOpenSession, onRefreshBadge }) {
  const [items, setItems] = useState([]);
  const [selected, setSelected] = useState(null);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    if (!client) return;
    try {
      const data = await client.listInbox();
      setItems(data.items || []);
      onRefreshBadge?.();
    } catch (e) { setErr(String(e.message || e)); }
  }, [client, onRefreshBadge]);

  useEffect(() => { void load(); }, [load]);

  async function openItem(item) {
    setSelected(item);
    if (item.unread && client) {
      await client.markInbox(item.id, false);
      void load();
    }
  }

  async function removeItem(id) {
    if (!client) return;
    await client.deleteInbox(id);
    if (selected?.id === id) setSelected(null);
    void load();
  }

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div>
          <h2>成果收件箱</h2>
          <p>后台定时值班与长任务产出的结果集中在这里，随时审阅。</p>
        </div>
        <button type="button" className="btn" onClick={load}>刷新</button>
      </div>
      {err ? <div className="error">{err}</div> : null}
      <div className="inbox-grid">
        <div className="inbox-list">
          {items.length === 0 ? <div className="wp-empty">暂无收件箱条目。去「定时值班」建一个日常任务试试。</div> : items.map((item) => (
            <div key={item.id} className={`card clickable ${selected?.id === item.id ? "active" : ""} ${item.unread ? "unread" : ""}`} onClick={() => void openItem(item)}>
              <div className="card-row">
                <strong>{item.unread ? "● " : ""}{item.title}</strong>
                <button type="button" className="icon-btn" onClick={(e) => { e.stopPropagation(); void removeItem(item.id); }}>×</button>
              </div>
              <div className="muted">{item.summary}</div>
              <div className="meta">{new Date(item.created_at).toLocaleString()}</div>
            </div>
          ))}
        </div>
        <div className="inbox-detail">
          {selected ? (
            <>
              <div className="card-row">
                <h3>{selected.title}</h3>
                {selected.session_id ? <button type="button" className="btn primary" onClick={() => onOpenSession(selected.session_id)}>打开原对话</button> : null}
              </div>
              <div className="content md" dangerouslySetInnerHTML={{ __html: renderMarkdown(selected.content) }} />
            </>
          ) : <div className="wp-empty">点击左侧条目查看完整成果。</div>}
        </div>
      </div>
    </div>
  );
}

export function SchedulerView({ client, providers, onOpenSession, onRefreshBadge }) {
  const [list, setList] = useState([]);
  const [title, setTitle] = useState("");
  const [prompt, setPrompt] = useState("");
  const [mode, setMode] = useState("daily");
  const [dailyTime, setDailyTime] = useState("09:00");
  const [intervalMinutes, setIntervalMinutes] = useState(60);
  const [provider, setProvider] = useState("auto");
  const [busyId, setBusyId] = useState("");
  const [msg, setMsg] = useState("");

  const load = useCallback(async () => {
    if (!client) return;
    const data = await client.listSchedules();
    setList(data.schedules || []);
  }, [client]);

  useEffect(() => { void load(); }, [load]);

  async function add(e) {
    e.preventDefault();
    if (!client || !title.trim() || !prompt.trim()) return;
    await client.createSchedule({
      title, prompt, provider,
      dailyTime: mode === "daily" ? dailyTime : "",
      intervalMinutes: mode === "interval" ? Number(intervalMinutes) || 60 : 0,
    });
    setTitle("");
    setPrompt("");
    setMsg("已创建定时值班任务");
    void load();
  }

  async function runNow(id) {
    if (!client) return;
    setBusyId(id);
    setMsg("");
    try {
      const res = await client.runSchedule(id);
      setMsg(res.ok ? "执行完成，成果已写入收件箱" : `执行结束：${res.status || res.error}`);
      onRefreshBadge?.();
      void load();
    } catch (e) { setMsg(`执行失败：${e.message || e}`); }
    finally { setBusyId(""); }
  }

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div>
          <h2>主动值班（定时任务）</h2>
          <p>按每日时间或固定间隔自动执行，结果直达成果收件箱。</p>
        </div>
      </div>
      <form className="card form-grid" onSubmit={add}>
        <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="任务名称，如：每日项目进度早报" />
        <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={2} placeholder="到点后交给莫丝执行的完整指令…" />
        <div className="form-row">
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="daily">每日定时</option>
            <option value="interval">按间隔重复</option>
          </select>
          {mode === "daily" ? (
            <input type="time" value={dailyTime} onChange={(e) => setDailyTime(e.target.value)} />
          ) : (
            <input type="number" min={5} value={intervalMinutes} onChange={(e) => setIntervalMinutes(e.target.value)} placeholder="分钟" />
          )}
          <select value={provider} onChange={(e) => setProvider(e.target.value)}>
            {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
          </select>
          <button type="submit" className="btn primary">添加值班</button>
        </div>
      </form>
      {msg ? <div className="status">{msg}</div> : null}
      <div className="stack">
        {list.map((s) => (
          <div className="card" key={s.id}>
            <div className="card-row">
              <strong>{s.title} <span className="badge">{s.daily_time ? `每日 ${s.daily_time}` : `每 ${s.interval_minutes} 分钟`}</span></strong>
              <div className="send-group">
                <button type="button" className="btn" disabled={busyId === s.id} onClick={() => void runNow(s.id)}>{busyId === s.id ? "运行中…" : "立即跑一次"}</button>
                <button type="button" className="btn" onClick={async () => { await client.updateSchedule(s.id, { enabled: !s.enabled }); void load(); }}>{s.enabled ? "暂停" : "启用"}</button>
                {s.session_id ? <button type="button" className="btn" onClick={() => onOpenSession(s.session_id)}>记录</button> : null}
                <button type="button" className="icon-btn" onClick={async () => { await client.deleteSchedule(s.id); void load(); }}>×</button>
              </div>
            </div>
            <div className="muted">{s.prompt}</div>
            <div className="meta">状态：{s.last_status || "待运行"} · 下次：{s.next_run_at ? new Date(s.next_run_at).toLocaleString() : "—"}</div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function MemoryView({ client }) {
  const [items, setItems] = useState([]);
  const [query, setQuery] = useState("");
  const [content, setContent] = useState("");
  const [kind, setKind] = useState("preference");

  const load = useCallback(async () => {
    if (!client) return;
    const data = await client.listMemory({ q: query });
    setItems(data.memory || []);
  }, [client, query]);

  useEffect(() => { void load(); }, [load]);

  async function add(e) {
    e.preventDefault();
    if (!client || !content.trim()) return;
    await client.createMemory(content.trim(), kind);
    setContent("");
    void load();
  }

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div>
          <h2>长期记忆库</h2>
          <p>按对话相关性自动召回，不再失忆；你可以随时修正或忘掉任何一条。</p>
        </div>
        <input className="search-input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索记忆…" />
      </div>
      <form className="card form-row" onSubmit={add}>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="preference">偏好</option>
          <option value="fact">事实</option>
          <option value="note">规则/备忘</option>
        </select>
        <input style={{ flex: 1 }} value={content} onChange={(e) => setContent(e.target.value)} placeholder="新增长期记忆，如：回答代码问题先给结论再给差异…" />
        <button type="submit" className="btn primary">记住</button>
      </form>
      <div className="stack">
        {items.map((m) => (
          <div className="card card-row" key={m.id}>
            <div>
              <span className="badge">{m.kind}</span> {m.content}
              <div className="meta">{new Date(m.updated_at).toLocaleString()}</div>
            </div>
            <button type="button" className="icon-btn" onClick={async () => { await client.deleteMemory(m.id); void load(); }}>×</button>
          </div>
        ))}
      </div>
    </div>
  );
}

export function SettingsView({ client, health, theme, onThemeChange, onUpdated }) {
  const [settings, setSettings] = useState(null);
  const [soul, setSoul] = useState("");
  const [soulPath, setSoulPath] = useState("");
  const [mcp, setMcp] = useState({});
  const [newProv, setNewProv] = useState({ id: "", label: "", style: "openai", base: "", model: "", key: "" });
  const [newMcp, setNewMcp] = useState({ name: "", command: "", args: "" });
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    if (!client) return;
    const [s, so, m] = await Promise.all([client.getSettings(), client.getSoul(), client.listMcp()]);
    setSettings(s.settings);
    setSoul(so.content || "");
    setSoulPath(so.path || "");
    setMcp(m.servers || {});
  }, [client]);

  useEffect(() => { void load(); }, [load]);

  async function saveGeneral(patch) {
    if (!client) return;
    const res = await client.saveSettings(patch);
    setSettings(res.settings);
    if (patch.theme) onThemeChange?.(patch.theme);
    setNotice("设置已保存");
    onUpdated?.();
  }

  async function addProvider(e) {
    e.preventDefault();
    if (!client || !newProv.id.trim()) return;
    try {
      const res = await client.upsertProvider(newProv);
      setSettings(res.settings);
      setNewProv({ id: "", label: "", style: "openai", base: "", model: "", key: "" });
      setNotice("自定义模型已保存");
      onUpdated?.();
    } catch (err) { setNotice(`保存失败：${err.message || err}`); }
  }

  async function addMcp(e) {
    e.preventDefault();
    if (!client || !newMcp.name.trim()) return;
    try {
      const res = await client.upsertMcp({ name: newMcp.name, command: newMcp.command, args: newMcp.args.split(/\s+/).filter(Boolean) });
      setMcp(res.servers || {});
      setNewMcp({ name: "", command: "", args: "" });
      setNotice("MCP 服务器已保存（下次 Codex 启动生效）");
    } catch (err) { setNotice(`保存失败：${err.message || err}`); }
  }

  if (!settings) return <div className="panel-view"><div className="wp-empty">加载设置中…</div></div>;

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div>
          <h2>设置与扩展中心</h2>
          <p>零 .env 图形化管理模型、人设 SOUL、权限默认档位与外部 MCP 插件。全局呼出快捷键：⌘⇧M。</p>
        </div>
        {notice ? <span className="badge ok">{notice}</span> : null}
      </div>

      <div className="card stack">
        <h3>常规与权限</h3>
        <div className="form-row">
          <label>外观主题</label>
          <select value={theme} onChange={(e) => void saveGeneral({ theme: e.target.value })}>
            <option value="light">浅色（macOS）</option>
            <option value="dark">深色（暗夜）</option>
          </select>
          <label>默认权限档位</label>
          <select value={settings.permissionMode || "balanced"} onChange={(e) => void saveGeneral({ permissionMode: e.target.value })}>
            <option value="balanced">智能平衡（只读自动放行）</option>
            <option value="strict">严格模式（每次命令确认）</option>
            <option value="auto">高效托管（仅敏感配置确认）</option>
          </select>
          <label>
            <input type="checkbox" checked={settings.autoMemory !== false} onChange={(e) => void saveGeneral({ autoMemory: e.target.checked })} /> 自动提炼偏好记忆
          </label>
        </div>
      </div>

      <div className="card stack">
        <h3>自定义模型接入（支持 OpenAI / Anthropic / Gemini 兼容 API）</h3>
        <div className="meta">
          当前就绪通道：{Object.entries(health?.providers || {}).filter(([, v]) => v.ready).map(([k, v]) => `${v.label}(${k})`).join(" · ") || "无"}
        </div>
        {Object.entries(settings.customProviders || {}).map(([pid, spec]) => (
          <div className="card-row" key={pid}>
            <div><strong>{spec.label}</strong> <code>{pid}</code> · {spec.model} · {spec.base} · Key: {spec.hasKey ? spec.keyPreview : "未设"}</div>
            <button type="button" className="icon-btn" onClick={async () => { const res = await client.deleteProvider(pid); setSettings(res.settings); onUpdated?.(); }}>×</button>
          </div>
        ))}
        <form className="form-grid" onSubmit={addProvider}>
          <div className="form-row">
            <input value={newProv.id} onChange={(e) => setNewProv({ ...newProv, id: e.target.value })} placeholder="ID，如 claude-pro" />
            <input value={newProv.label} onChange={(e) => setNewProv({ ...newProv, label: e.target.value })} placeholder="显示名，如 Claude Opus" />
            <select value={newProv.style} onChange={(e) => setNewProv({ ...newProv, style: e.target.value })}>
              <option value="openai">OpenAI 兼容</option>
              <option value="anthropic">Anthropic 协议</option>
            </select>
          </div>
          <div className="form-row">
            <input style={{ flex: 1 }} value={newProv.base} onChange={(e) => setNewProv({ ...newProv, base: e.target.value })} placeholder="Base URL，如 https://api.openai.com/v1" />
            <input value={newProv.model} onChange={(e) => setNewProv({ ...newProv, model: e.target.value })} placeholder="模型名" />
            <input type="password" value={newProv.key} onChange={(e) => setNewProv({ ...newProv, key: e.target.value })} placeholder="API Key（0600 本机加密存放）" />
            <button type="submit" className="btn primary">添加</button>
          </div>
        </form>
      </div>

      <div className="card stack">
        <h3>外部 MCP 插件</h3>
        {Object.entries(mcp).map(([name, spec]) => (
          <div className="card-row" key={name}>
            <div><strong>{name}</strong> · <code>{spec.command} {(spec.args || []).join(" ")}</code></div>
            <button type="button" className="icon-btn" onClick={async () => { const res = await client.deleteMcp(name); setMcp(res.servers || {}); }}>×</button>
          </div>
        ))}
        <form className="form-row" onSubmit={addMcp}>
          <input value={newMcp.name} onChange={(e) => setNewMcp({ ...newMcp, name: e.target.value })} placeholder="名称，如 github" />
          <input value={newMcp.command} onChange={(e) => setNewMcp({ ...newMcp, command: e.target.value })} placeholder="启动命令，如 npx" />
          <input style={{ flex: 1 }} value={newMcp.args} onChange={(e) => setNewMcp({ ...newMcp, args: e.target.value })} placeholder="参数（空格分隔）" />
          <button type="submit" className="btn">添加 MCP</button>
        </form>
      </div>

      <div className="card stack">
        <div className="card-row">
          <h3>人设与工作准则（SOUL.md）</h3>
          <button type="button" className="btn primary" onClick={async () => { await client.saveSoul(soul); setNotice("SOUL 已保存，立即生效"); }}>保存 SOUL</button>
        </div>
        <div className="meta">来源：{soulPath || "默认内置"}</div>
        <textarea rows={10} className="mono-area" value={soul} onChange={(e) => setSoul(e.target.value)} />
      </div>
    </div>
  );
}
