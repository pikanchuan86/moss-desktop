import { useCallback, useEffect, useState } from "react";
import { renderMarkdown } from "../lib/markdown.js";

const isEditor = (user) => user?.role === "editor" || user?.role === "admin";

export function IntelRadarView({ client, user, onRefreshBadge }) {
  const [tab, setTab] = useState("feed"); // feed | review | sources | ingest
  const [insights, setInsights] = useState([]);
  const [sources, setSources] = useState([]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [newSrc, setNewSrc] = useState({ name: "", kind: "rss", url: "", keywords: "" });
  const [manual, setManual] = useState({ title: "", url: "", content: "" });

  const load = useCallback(async () => {
    const [ins, src] = await Promise.all([
      client.listIntel({ reviewStatus: tab === "review" ? "pending_review" : "published" }),
      client.listSources(),
    ]);
    setInsights(ins.insights || []);
    setSources(src.sources || []);
  }, [client, tab]);

  useEffect(() => { void load(); }, [load]);

  async function runPipeline() {
    setBusy(true); setMsg("");
    try {
      const res = await client.runIntelPipeline();
      setMsg(`管线完成：扫描 ${res.sourcesChecked} 个源，新增 ${res.ingested} 条洞察（去重 ${res.duplicates}，安检拦截待人审 ${res.blocked}）`);
      onRefreshBadge?.();
      void load();
    } catch (e) { setMsg(`采集失败：${e.message}`); }
    finally { setBusy(false); }
  }

  async function makeBrief() {
    setBusy(true); setMsg("");
    try {
      await client.generateBrief();
      setMsg("今日市场情报简报已投递至你的成果收件箱");
      onRefreshBadge?.();
    } catch (e) { setMsg(`生成失败：${e.message}`); }
    finally { setBusy(false); }
  }

  async function submitManual(e) {
    e.preventDefault();
    if (!manual.title.trim() || !manual.content.trim()) return;
    setBusy(true); setMsg("");
    try {
      const res = await client.ingestIntel(manual);
      setMsg(res.duplicate ? "该条情报已存在（自动去重）" : `已入库并过三层安检：状态 ${res.insight.review_status}`);
      setManual({ title: "", url: "", content: "" });
      setTab(res.insight?.review_status === "pending_review" ? "review" : "feed");
      void load();
    } catch (err) { setMsg(`录入失败：${err.message}`); }
    finally { setBusy(false); }
  }

  async function addSource(e) {
    e.preventDefault();
    if (!newSrc.name.trim() || !newSrc.url.trim()) return;
    await client.createSource({ ...newSrc, keywords: newSrc.keywords.split(/[,，\s]+/).filter(Boolean) });
    setNewSrc({ name: "", kind: "rss", url: "", keywords: "" });
    void load();
  }

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div>
          <h2>情报雷达 & 三层安检管线</h2>
          <p>采集 → 去重 → 相关性打分 → 解读「与我何干」 → 事实/数据/品牌三层安检 → 晨报直达收件箱。</p>
        </div>
        <div className="send-group">
          <button type="button" className="btn primary" disabled={busy} onClick={() => void runPipeline()}>{busy ? "运行中…" : "立即采集"}</button>
          <button type="button" className="btn" disabled={busy} onClick={() => void makeBrief()}>生成今日简报</button>
        </div>
      </div>

      <div className="sub-tabs">
        <button type="button" className={tab === "feed" ? "active" : ""} onClick={() => setTab("feed")}>已过审情报</button>
        {isEditor(user) ? <button type="button" className={tab === "review" ? "active" : ""} onClick={() => setTab("review")}>人审队列（安检拦截）</button> : null}
        <button type="button" className={tab === "ingest" ? "active" : ""} onClick={() => setTab("ingest")}>手工投喂情报</button>
        <button type="button" className={tab === "sources" ? "active" : ""} onClick={() => setTab("sources")}>信息源 ({sources.length})</button>
      </div>
      {msg ? <div className="status">{msg}</div> : null}

      {(tab === "feed" || tab === "review") ? (
        <div className="stack">
          {insights.length === 0 ? <div className="wp-empty">{tab === "review" ? "暂无被安检拦截待人审的情报。" : "暂无已发布情报。可添加 RSS/网页源或先点「手工投喂情报」体验管线。"}</div> : insights.map((ins) => (
            <div className="card stack" key={ins.id}>
              <div className="card-row">
                <strong>
                  <span className={`badge ${ins.severity === "alert" ? "danger" : "ok"}`}>{ins.severity}</span>{" "}
                  {ins.item_title}
                </strong>
                <span className="meta">相关度 {ins.relevance_score} · {ins.gate_status === "passed" ? "✅ 三层安检通过" : "⚠ 安检拦截"}</span>
              </div>
              <div className="muted"><strong>事实摘要：</strong>{ins.summary}</div>
              <div className="muted"><strong>与我何干：</strong>{ins.so_what}</div>
              {ins.actions?.length ? <div className="muted"><strong>建议动作：</strong>{ins.actions.join("；")}</div> : null}
              {ins.gate_report?.issues?.length ? <div className="error">安检提示：{ins.gate_report.issues.join("；")}</div> : null}
              <div className="card-row">
                <span className="meta">来源：{ins.source_name}{ins.item_url ? <> · <a href={ins.item_url} target="_blank" rel="noreferrer">原文链接</a></> : null}</span>
                {tab === "review" && isEditor(user) ? (
                  <div className="send-group">
                    <button type="button" className="btn primary" onClick={async () => { await client.reviewIntel(ins.id, "published"); void load(); }}>主编放行</button>
                    <button type="button" className="btn" onClick={async () => { await client.reviewIntel(ins.id, "rejected"); void load(); }}>驳回</button>
                  </div>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : null}

      {tab === "ingest" ? (
        <form className="card form-grid" onSubmit={submitManual}>
          <input value={manual.title} onChange={(e) => setManual({ ...manual, title: e.target.value })} placeholder="情报标题，如：头部竞品发布新定价策略" />
          <input value={manual.url} onChange={(e) => setManual({ ...manual, url: e.target.value })} placeholder="原文 URL（https://...，用于事实溯源安检）" />
          <textarea rows={5} value={manual.content} onChange={(e) => setManual({ ...manual, content: e.target.value })} placeholder="粘贴新闻正文、竞品动态或社媒舆情摘要…" />
          <div className="form-row"><button type="submit" className="btn primary" disabled={busy}>进入管线解读并安检</button></div>
        </form>
      ) : null}

      {tab === "sources" ? (
        <div className="stack">
          {isEditor(user) ? (
            <form className="card form-grid" onSubmit={addSource}>
              <div className="form-row">
                <input value={newSrc.name} onChange={(e) => setNewSrc({ ...newSrc, name: e.target.value })} placeholder="信息源名称" />
                <select value={newSrc.kind} onChange={(e) => setNewSrc({ ...newSrc, kind: e.target.value })}>
                  <option value="rss">RSS / Atom</option>
                  <option value="webpage">公开网页</option>
                </select>
                <input style={{ flex: 1 }} value={newSrc.url} onChange={(e) => setNewSrc({ ...newSrc, url: e.target.value })} placeholder="https://..." />
              </div>
              <div className="form-row">
                <input style={{ flex: 1 }} value={newSrc.keywords} onChange={(e) => setNewSrc({ ...newSrc, keywords: e.target.value })} placeholder="重点关键词（空格或逗号分隔）" />
                <button type="submit" className="btn primary">添加信息源</button>
              </div>
            </form>
          ) : null}
          {sources.map((s) => (
            <div className="card card-row" key={s.id}>
              <div>
                <strong>{s.name}</strong> <span className="badge">{s.kind}</span> <span className={`badge ${s.health === "ok" ? "ok" : ""}`}>{s.health}</span>
                <div className="meta">{s.url}{s.last_error ? ` · 错误: ${s.last_error}` : ""}</div>
              </div>
              {isEditor(user) ? (
                <div className="send-group">
                  <button type="button" className="btn" onClick={async () => { await client.updateSource(s.id, { enabled: !s.enabled }); void load(); }}>{s.enabled ? "停用" : "启用"}</button>
                  <button type="button" className="icon-btn" onClick={async () => { await client.deleteSource(s.id); void load(); }}>×</button>
                </div>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function KnowledgeView({ client, user }) {
  const [tab, setTab] = useState("knowledge"); // knowledge | competitors
  const [items, setItems] = useState([]);
  const [comps, setComps] = useState([]);
  const [query, setQuery] = useState("");
  const [kForm, setKForm] = useState({ title: "", category: "methodology", source: "", tags: "", content: "" });
  const [cForm, setCForm] = useState({ name: "", category: "", website: "", positioning: "", strengths: "", weaknesses: "", watch_points: "" });

  const load = useCallback(async () => {
    const [k, c] = await Promise.all([client.listKnowledge({ q: query }), client.listCompetitors()]);
    setItems(k.items || []);
    setComps(c.competitors || []);
  }, [client, query]);

  useEffect(() => { void load(); }, [load]);

  async function addKnowledge(e) {
    e.preventDefault();
    if (!kForm.title.trim() || !kForm.content.trim()) return;
    await client.createKnowledge({ ...kForm, tags: kForm.tags.split(/[,，\s]+/).filter(Boolean) });
    setKForm({ title: "", category: "methodology", source: "", tags: "", content: "" });
    void load();
  }

  async function addComp(e) {
    e.preventDefault();
    if (!cForm.name.trim()) return;
    await client.upsertCompetitor(cForm);
    setCForm({ name: "", category: "", website: "", positioning: "", strengths: "", weaknesses: "", watch_points: "" });
    void load();
  }

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div>
          <h2>营销知识库 & 竞品档案</h2>
          <p>团队沉淀的营销方法论、SOP 与竞品定位；知识库经主编审核入库后，问答自动召回引用。</p>
        </div>
        {tab === "knowledge" ? <input className="search-input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索知识库…" /> : null}
      </div>
      <div className="sub-tabs">
        <button type="button" className={tab === "knowledge" ? "active" : ""} onClick={() => setTab("knowledge")}>营销知识库 ({items.length})</button>
        <button type="button" className={tab === "competitors" ? "active" : ""} onClick={() => setTab("competitors")}>竞品档案 ({comps.length})</button>
      </div>

      {tab === "knowledge" ? (
        <div className="stack">
          <form className="card form-grid" onSubmit={addKnowledge}>
            <div className="form-row">
              <input style={{ flex: 1 }} value={kForm.title} onChange={(e) => setKForm({ ...kForm, title: e.target.value })} placeholder="知识标题，如：新品冷启动三波传播节奏 SOP" />
              <select value={kForm.category} onChange={(e) => setKForm({ ...kForm, category: e.target.value })}>
                <option value="methodology">方法论</option>
                <option value="sop">SOP</option>
                <option value="case">实战案例</option>
                <option value="template">模板</option>
              </select>
              <input value={kForm.source} onChange={(e) => setKForm({ ...kForm, source: e.target.value })} placeholder="出处/作者" />
            </div>
            <textarea rows={3} value={kForm.content} onChange={(e) => setKForm({ ...kForm, content: e.target.value })} placeholder="核心框架、数据指标与操作步骤…" />
            <div className="form-row">
              <input style={{ flex: 1 }} value={kForm.tags} onChange={(e) => setKForm({ ...kForm, tags: e.target.value })} placeholder="标签（空格或逗号分隔）" />
              <button type="submit" className="btn primary">{isEditor(user) ? "直接审核入库" : "提交待主编审核"}</button>
            </div>
          </form>
          {items.map((k) => (
            <div className="card stack" key={k.id}>
              <div className="card-row">
                <strong><span className="badge">{k.category}</span> {k.title} <span className={`badge ${k.status === "approved" ? "ok" : ""}`}>{k.status}</span></strong>
                {isEditor(user) ? (
                  <div className="send-group">
                    {k.status !== "approved" ? <button type="button" className="btn primary" onClick={async () => { await client.updateKnowledge(k.id, { status: "approved" }); void load(); }}>审核通过</button> : null}
                    <button type="button" className="icon-btn" onClick={async () => { await client.deleteKnowledge(k.id); void load(); }}>×</button>
                  </div>
                ) : null}
              </div>
              <div className="muted" style={{ whiteSpace: "pre-wrap" }}>{k.content}</div>
              <div className="meta">来源：{k.source || "团队沉淀"}{k.tags?.length ? ` · 标签：${k.tags.join(" / ")}` : ""}</div>
            </div>
          ))}
        </div>
      ) : (
        <div className="stack">
          <form className="card form-grid" onSubmit={addComp}>
            <div className="form-row">
              <input value={cForm.name} onChange={(e) => setCForm({ ...cForm, name: e.target.value })} placeholder="竞品名称" />
              <input value={cForm.category} onChange={(e) => setCForm({ ...cForm, category: e.target.value })} placeholder="品类/赛道" />
              <input style={{ flex: 1 }} value={cForm.website} onChange={(e) => setCForm({ ...cForm, website: e.target.value })} placeholder="官网链接" />
            </div>
            <input value={cForm.positioning} onChange={(e) => setCForm({ ...cForm, positioning: e.target.value })} placeholder="核心定位与主打卖点" />
            <div className="form-row">
              <input style={{ flex: 1 }} value={cForm.strengths} onChange={(e) => setCForm({ ...cForm, strengths: e.target.value })} placeholder="核心优势" />
              <input style={{ flex: 1 }} value={cForm.weaknesses} onChange={(e) => setCForm({ ...cForm, weaknesses: e.target.value })} placeholder="明显短板/差评槽点" />
              <input style={{ flex: 1 }} value={cForm.watch_points} onChange={(e) => setCForm({ ...cForm, watch_points: e.target.value })} placeholder="重点盯防维度（定价/版本/买量）" />
              <button type="submit" className="btn primary">保存竞品</button>
            </div>
          </form>
          {comps.map((c) => (
            <div className="card stack" key={c.id}>
              <div className="card-row">
                <strong>{c.name} {c.category ? <span className="badge">{c.category}</span> : null}</strong>
                {isEditor(user) ? <button type="button" className="icon-btn" onClick={async () => { await client.deleteCompetitor(c.id); void load(); }}>×</button> : null}
              </div>
              <div className="muted">定位：{c.positioning || "—"}</div>
              <div className="meta">优势：{c.strengths || "—"} ｜ 短板：{c.weaknesses || "—"} ｜ 盯防：{c.watch_points || "—"}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function InboxView({ client, onOpenSession, onRefreshBadge }) {
  const [items, setItems] = useState([]);
  const [selected, setSelected] = useState(null);

  const load = useCallback(async () => {
    const data = await client.listInbox();
    setItems(data.items || []);
    onRefreshBadge?.();
  }, [client, onRefreshBadge]);

  useEffect(() => { void load(); }, [load]);

  async function openItem(item) {
    setSelected(item);
    if (item.unread) {
      await client.markInbox(item.id, false);
      void load();
    }
  }

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div><h2>成果收件箱</h2><p>每日情报晨报、定岗值班产出与正式市场策划方案集中投递在此。</p></div>
        <button type="button" className="btn" onClick={() => void load()}>刷新</button>
      </div>
      <div className="inbox-grid">
        <div className="inbox-list">
          {items.length === 0 ? <div className="wp-empty">暂无成果。可在「情报雷达」生成简报或对话中让丁元英投递报告。</div> : items.map((item) => (
            <div key={item.id} className={`card clickable ${selected?.id === item.id ? "active" : ""} ${item.unread ? "unread" : ""}`} onClick={() => void openItem(item)}>
              <div className="card-row">
                <strong>{item.unread ? "● " : ""}{item.title}</strong>
                <button type="button" className="icon-btn" onClick={async (e) => { e.stopPropagation(); await client.deleteInbox(item.id); if (selected?.id === item.id) setSelected(null); void load(); }}>×</button>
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
                {selected.session_id ? <button type="button" className="btn primary" onClick={() => onOpenSession(selected.session_id)}>查看原对话</button> : null}
              </div>
              <div className="content md" dangerouslySetInnerHTML={{ __html: renderMarkdown(selected.content) }} />
            </>
          ) : <div className="wp-empty">选择左侧成果查看详情。</div>}
        </div>
      </div>
    </div>
  );
}

export function SchedulerView({ client, providers, onOpenSession, onRefreshBadge }) {
  const [list, setList] = useState([]);
  const [title, setTitle] = useState("");
  const [jobType, setJobType] = useState("intel_pipeline");
  const [prompt, setPrompt] = useState("");
  const [dailyTime, setDailyTime] = useState("09:00");
  const [provider, setProvider] = useState("auto");
  const [busyId, setBusyId] = useState("");
  const [msg, setMsg] = useState("");

  const load = useCallback(async () => { setList((await client.listSchedules()).schedules || []); }, [client]);
  useEffect(() => { void load(); }, [load]);

  async function add(e) {
    e.preventDefault();
    if (!title.trim()) return;
    await client.createSchedule({ title, jobType, prompt, provider, dailyTime });
    setTitle(""); setPrompt(""); setMsg("已创建云端值班任务");
    void load();
  }

  return (
    <div className="panel-view">
      <div className="panel-head"><div><h2>云端主动值班</h2><p>按每日定时自动跑「市场情报管线晨报」或「周期策略任务」，结果直达你的收件箱。</p></div></div>
      <form className="card form-grid" onSubmit={add}>
        <div className="form-row">
          <input style={{ flex: 1 }} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="值班名称，如：每日 9 点竞品晨报" />
          <select value={jobType} onChange={(e) => setJobType(e.target.value)}>
            <option value="intel_pipeline">情报管线 + 晨报</option>
            <option value="chat">自定义营销指令</option>
          </select>
          <input type="time" value={dailyTime} onChange={(e) => setDailyTime(e.target.value)} />
          <select value={provider} onChange={(e) => setProvider(e.target.value)}>
            {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
          </select>
          <button type="submit" className="btn primary">创建值班</button>
        </div>
        {jobType === "chat" ? <textarea rows={2} value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="到点后执行的营销分析/内容指令…" /> : null}
      </form>
      {msg ? <div className="status">{msg}</div> : null}
      <div className="stack">
        {list.map((s) => (
          <div className="card" key={s.id}>
            <div className="card-row">
              <strong>{s.title} <span className="badge">{s.job_type === "intel_pipeline" ? "情报晨报" : "策略任务"} · 每日 {s.daily_time || "—"}</span></strong>
              <div className="send-group">
                <button type="button" className="btn" disabled={busyId === s.id} onClick={async () => {
                  setBusyId(s.id); setMsg("");
                  try {
                    const res = await client.runSchedule(s.id);
                    setMsg(res.ok ? "已执行并写入收件箱" : `结果：${res.status || res.error}`);
                    onRefreshBadge?.(); void load();
                  } finally { setBusyId(""); }
                }}>{busyId === s.id ? "执行中…" : "立即跑一次"}</button>
                <button type="button" className="btn" onClick={async () => { await client.updateSchedule(s.id, { enabled: !s.enabled }); void load(); }}>{s.enabled ? "暂停" : "启用"}</button>
                {s.session_id ? <button type="button" className="btn" onClick={() => onOpenSession(s.session_id)}>记录</button> : null}
                <button type="button" className="icon-btn" onClick={async () => { await client.deleteSchedule(s.id); void load(); }}>×</button>
              </div>
            </div>
            <div className="meta">上次状态：{s.last_status || "待运行"} · 下次：{s.next_run_at ? new Date(s.next_run_at).toLocaleString() : "—"}</div>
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

  const load = useCallback(async () => { setItems((await client.listMemory({ q: query })).memory || []); }, [client, query]);
  useEffect(() => { void load(); }, [load]);

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div><h2>个人专属记忆</h2><p>严格绑定你的账号命名空间，绝不与其他成员串话；回答时按相关性自动召回。</p></div>
        <input className="search-input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索记忆…" />
      </div>
      <form className="card form-row" onSubmit={async (e) => { e.preventDefault(); if (!content.trim()) return; await client.createMemory(content, kind); setContent(""); void load(); }}>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="preference">表达偏好</option>
          <option value="focus">关注赛道</option>
          <option value="rejected">已否结论</option>
        </select>
        <input style={{ flex: 1 }} value={content} onChange={(e) => setContent(e.target.value)} placeholder="例如：方案必须带预算拆分和 ROI 测算假设…" />
        <button type="submit" className="btn primary">记住</button>
      </form>
      <div className="stack">
        {items.map((m) => (
          <div className="card card-row" key={m.id}>
            <div><span className="badge">{m.kind}</span> {m.content}<div className="meta">{new Date(m.updated_at).toLocaleString()}</div></div>
            <button type="button" className="icon-btn" onClick={async () => { await client.deleteMemory(m.id); void load(); }}>×</button>
          </div>
        ))}
      </div>
    </div>
  );
}

export function SettingsView({ client, user, health, theme, onThemeChange, onUpdated }) {
  const [settings, setSettings] = useState(null);
  const [soul, setSoul] = useState("");
  const [users, setUsers] = useState([]);
  const [forbiddenText, setForbiddenText] = useState("");
  const [newProv, setNewProv] = useState({ id: "", label: "", style: "openai", base: "", model: "", key: "" });
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    const [s, so] = await Promise.all([client.getSettings(), client.getSoul()]);
    setSettings(s.settings);
    setForbiddenText((s.settings.forbiddenTerms || []).join("，"));
    setSoul(so.content || "");
    if (user?.role === "admin") setUsers((await client.listUsers()).users || []);
  }, [client, user]);

  useEffect(() => { void load(); }, [load]);

  if (!settings) return <div className="panel-view"><div className="wp-empty">加载设置中…</div></div>;
  const bc = settings.brandContext || {};

  return (
    <div className="panel-view">
      <div className="panel-head">
        <div><h2>云端设置中心</h2><p>管理品牌语境、三层安检违禁词、云端模型 API Key、丁元英人设与团队角色。</p></div>
        {notice ? <span className="badge ok">{notice}</span> : null}
      </div>

      <div className="card stack">
        <div className="card-row">
          <h3>品牌与业务语境（注入每次战略问答与情报解读）</h3>
          {isEditor(user) ? <button type="button" className="btn primary" onClick={async () => {
            const res = await client.saveSettings({ brandContext: bc, forbiddenTerms: forbiddenText.split(/[,，\n]+/).map((x) => x.trim()).filter(Boolean) });
            setSettings(res.settings); setNotice("品牌语境与违禁词已保存");
          }}>保存品牌配置</button> : null}
        </div>
        <div className="form-grid">
          <input value={bc.brandName || ""} onChange={(e) => setSettings({ ...settings, brandContext: { ...bc, brandName: e.target.value } })} placeholder="品牌 / 业务线名称" />
          <textarea rows={2} value={bc.positioning || ""} onChange={(e) => setSettings({ ...settings, brandContext: { ...bc, positioning: e.target.value } })} placeholder="核心产品矩阵与市场定位" />
          <div className="form-row">
            <input style={{ flex: 1 }} value={bc.audience || ""} onChange={(e) => setSettings({ ...settings, brandContext: { ...bc, audience: e.target.value } })} placeholder="核心目标客群" />
            <input style={{ flex: 1 }} value={bc.keyGoals || ""} onChange={(e) => setSettings({ ...settings, brandContext: { ...bc, keyGoals: e.target.value } })} placeholder="本季度核心增长目标" />
          </div>
          <input value={forbiddenText} onChange={(e) => setForbiddenText(e.target.value)} placeholder="三层安检违禁词（逗号分隔）" />
        </div>
      </div>

      {user?.role === "admin" ? (
        <div className="card stack">
          <h3>云端模型 API 配置（支持 OpenAI / Anthropic / 千问 / DeepSeek / Kimi 等正规 API）</h3>
          <div className="meta">当前就绪：{Object.entries(health?.providers || {}).filter(([, v]) => v.ready).map(([k, v]) => `${v.label}(${k})`).join(" · ") || "尚未配置任何模型 Key"}</div>
          {Object.entries(settings.customProviders || {}).map(([pid, spec]) => (
            <div className="card-row" key={pid}>
              <div><strong>{spec.label}</strong> <code>{pid}</code> · {spec.model} · Key: {spec.hasKey ? spec.keyPreview : "未设"}</div>
              <button type="button" className="icon-btn" onClick={async () => { const res = await client.deleteProvider(pid); setSettings(res.settings); onUpdated?.(); }}>×</button>
            </div>
          ))}
          <form className="form-grid" onSubmit={async (e) => {
            e.preventDefault();
            if (!newProv.id.trim()) return;
            try {
              const res = await client.upsertProvider(newProv);
              setSettings(res.settings);
              setNewProv({ id: "", label: "", style: "openai", base: "", model: "", key: "" });
              setNotice("模型通道已保存"); onUpdated?.();
            } catch (err) { setNotice(`保存失败：${err.message}`); }
          }}>
            <div className="form-row">
              <input value={newProv.id} onChange={(e) => setNewProv({ ...newProv, id: e.target.value })} placeholder="ID，如 qwen-max" />
              <input value={newProv.label} onChange={(e) => setNewProv({ ...newProv, label: e.target.value })} placeholder="显示名" />
              <select value={newProv.style} onChange={(e) => setNewProv({ ...newProv, style: e.target.value })}>
                <option value="openai">OpenAI 兼容</option>
                <option value="anthropic">Anthropic 协议</option>
              </select>
            </div>
            <div className="form-row">
              <input style={{ flex: 1 }} value={newProv.base} onChange={(e) => setNewProv({ ...newProv, base: e.target.value })} placeholder="Base URL" />
              <input value={newProv.model} onChange={(e) => setNewProv({ ...newProv, model: e.target.value })} placeholder="Model ID" />
              <input type="password" value={newProv.key} onChange={(e) => setNewProv({ ...newProv, key: e.target.value })} placeholder="API Key" />
              <button type="submit" className="btn primary">保存通道</button>
            </div>
          </form>
        </div>
      ) : null}

      <div className="card stack">
        <div className="card-row">
          <h3>丁元英人设准则（SOUL.md）</h3>
          <div className="send-group">
            <select value={theme} onChange={(e) => onThemeChange(e.target.value)}>
              <option value="light">浅色主题</option>
              <option value="dark">深色主题</option>
            </select>
            {isEditor(user) ? <button type="button" className="btn primary" onClick={async () => { await client.saveSoul(soul); setNotice("SOUL 已更新"); }}>保存 SOUL</button> : null}
          </div>
        </div>
        <textarea rows={8} className="mono-area" value={soul} onChange={(e) => setSoul(e.target.value)} readOnly={!isEditor(user)} />
      </div>

      {user?.role === "admin" && users.length ? (
        <div className="card stack">
          <h3>团队成员与角色权限</h3>
          {users.map((u) => (
            <div className="card-row" key={u.id}>
              <div><strong>{u.name}</strong> ({u.email})</div>
              <select value={u.role} disabled={u.id === user.id} onChange={async (e) => { await client.updateUserRole(u.id, e.target.value); void load(); }}>
                <option value="member">member（普通成员）</option>
                <option value="editor">editor（主编：审核知识与情报）</option>
                <option value="admin">admin（管理员）</option>
              </select>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
