const terminalStatuses = new Set(["cancelled", "ok", "completed", "done", "error", "failed", "timeout"]);
const makeId = () => globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
const errorText = (error) => error?.message || String(error);

const emptySession = (draft = false) => ({
  draft, loaded: draft, messages: [], busy: false, stopping: false, deleting: false,
  status: "", error: "", thinking: "", liveTools: [], runId: "",
});

export function createSessionQueue({ getClient, onSessionCreated, onSettled, maxConcurrent = 4, maxPending = 8 }) {
  const sessions = new Map();
  const aliases = new Map();
  const loading = new Map();
  const activeRuns = new Map();
  const listeners = new Set();
  let activeSessionId = "";
  let pending = [];
  let snapshot;
  let scheduled = false;

  const resolveId = (id) => { while (aliases.has(id)) id = aliases.get(id); return id; };

  function publish() {
    const counts = new Map();
    for (const t of pending) counts.set(t.sessionId, (counts.get(t.sessionId) || 0) + 1);
    snapshot = {
      activeSessionId,
      busy: activeRuns.size > 0,
      activeCount: activeRuns.size,
      maxConcurrent,
      pending: pending.map(({ sessionId, provider, prompt, requestId, regenerate }) => ({ sessionId, provider, prompt, requestId, regenerate })),
      sessions: Object.fromEntries([...sessions].map(([id, s]) => [id, { ...s, pendingCount: counts.get(id) || 0 }])),
    };
    listeners.forEach((fn) => fn());
  }

  function patch(id, changes) {
    id = resolveId(id);
    const state = sessions.get(id);
    if (!state) return;
    sessions.set(id, { ...state, ...changes });
    publish();
  }

  function createDraft() {
    const id = `draft-${makeId()}`;
    sessions.set(id, emptySession(true));
    activeSessionId = id;
    publish();
    return id;
  }

  function selectSession(id) {
    id = resolveId(id);
    if (sessions.get(id)?.deleting) return;
    if (!sessions.has(id)) sessions.set(id, emptySession());
    activeSessionId = id;
    publish();
  }

  async function ensureLoaded(id, api) {
    id = resolveId(id);
    if (sessions.get(id)?.loaded) return;
    if (loading.has(id)) return loading.get(id);
    const promise = (async () => {
      try {
        const data = await api.getSession(id);
        const state = sessions.get(id);
        if (state && !state.deleting && !state.loaded) {
          patch(id, {
            loaded: true,
            messages: (data.messages || []).map((m) => ({
              ...m,
              tools: Array.isArray(m.tools) ? m.tools : [],
              attachments: Array.isArray(m.attachments) ? m.attachments : [],
              citations: Array.isArray(m.citations) ? m.citations : [],
            })),
          });
        }
      } finally {
        loading.delete(id);
      }
    })();
    loading.set(id, promise);
    return promise;
  }

  async function openSession(id) {
    selectSession(id);
    id = resolveId(id);
    try {
      const api = getClient();
      if (!api) throw new Error("服务尚未就绪");
      await ensureLoaded(id, api);
    } catch (error) {
      patch(id, { error: errorText(error) });
    }
  }

  function migrateSession(oldId, session) {
    const id = session.id;
    aliases.set(oldId, id);
    sessions.set(id, { ...sessions.get(oldId), draft: false, loaded: true });
    sessions.delete(oldId);
    if (activeRuns.has(oldId)) {
      const ctx = activeRuns.get(oldId);
      activeRuns.delete(oldId);
      ctx.task.sessionId = id;
      activeRuns.set(id, ctx);
    }
    for (const t of pending) if (t.sessionId === oldId) t.sessionId = id;
    if (activeSessionId === oldId) activeSessionId = id;
    publish();
    onSessionCreated?.(session);
    return id;
  }

  function schedule() {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(() => {
      scheduled = false;
      while (activeRuns.size < maxConcurrent && pending.length) {
        const idx = pending.findIndex((t) => !activeRuns.has(resolveId(t.sessionId)));
        if (idx < 0) break;
        const [task] = pending.splice(idx, 1);
        task.sessionId = resolveId(task.sessionId);
        void execute(task);
      }
    });
  }

  function enqueue({ sessionId = activeSessionId, provider = "auto", prompt = "", regenerate = false, requestId = makeId(), attachments = [] }) {
    sessionId = resolveId(sessionId);
    const state = sessions.get(sessionId);
    if (!state || state.deleting) throw new Error("会话已删除");
    if (state.stopping) throw new Error("正在停止，请稍候");
    if (!prompt.trim() && !regenerate && !attachments.length) throw new Error("消息不能为空");
    if (pending.length >= maxPending) throw new Error("排队已满，请稍后再发");
    let finish;
    const done = new Promise((resolve) => { finish = resolve; });
    pending.push({ sessionId, provider, prompt: prompt.trim(), requestId, regenerate, attachments, finish });
    patch(sessionId, { error: "" });
    schedule();
    return { requestId, done };
  }

  function clearPending(id = activeSessionId) {
    id = resolveId(id);
    const removed = pending.filter((t) => t.sessionId === id);
    pending = pending.filter((t) => t.sessionId !== id);
    removed.forEach((t) => t.finish({ status: "cancelled", queued: true, requestId: t.requestId, sessionId: id }));
    publish();
    return removed.length;
  }

  async function stopSession(id = activeSessionId) {
    id = resolveId(id);
    clearPending(id);
    const ctx = activeRuns.get(id);
    if (!ctx) return { status: "cancelled", sessionId: id };
    ctx.stopRequested = true;
    patch(id, { stopping: true, status: "停止中…" });
    if (ctx.runId) {
      try {
        const res = await ctx.api.cancelRun(ctx.runId);
        if (terminalStatuses.has(res?.status)) ctx.cancelStatus = res.status;
      } catch { ctx.controller.abort(); }
    } else {
      ctx.controller.abort();
    }
    return ctx.done;
  }

  async function steerSession(id = activeSessionId, text = "") {
    id = resolveId(id);
    const cleaned = String(text || "").trim();
    const ctx = activeRuns.get(id);
    if (!ctx || !ctx.runId || ctx.stopRequested || !cleaned) return false;
    await ctx.api.steerRun(ctx.runId, cleaned);
    const state = sessions.get(id);
    if (state) {
      patch(id, {
        status: "已发送实时补充…",
        messages: [...state.messages, { id: `steer-${makeId()}`, role: "user", content: `（实时补充）${cleaned}`, tools: [], attachments: [], citations: [] }],
      });
    }
    return true;
  }

  function applyEvent(ctx, event) {
    if (activeRuns.get(ctx.task.sessionId) !== ctx) return;
    const sid = ctx.task.sessionId;
    const state = sessions.get(sid);
    if (ctx.stopRequested || !state || state.deleting) return;
    const assistant = state.messages.find((m) => m.id === ctx.assistantId);
    const updateAssistant = (changes) => state.messages.map((m) => (m.id === ctx.assistantId ? { ...m, ...changes } : m));

    if (event.type === "status") patch(sid, { status: event.text || "" });
    else if (event.type === "thinking" && assistant) {
      const thinking = (assistant.thinking || "") + (event.text || "");
      patch(sid, { thinking, messages: updateAssistant({ thinking }) });
    } else if (event.type === "text" && assistant) {
      patch(sid, { messages: updateAssistant({ content: assistant.content + (event.text || "") }) });
    } else if (event.type === "tool" && assistant) {
      const tool = { name: event.name || "tool", state: event.text || "running", args: event.args || {}, preview: event.preview || "", output: event.output || "" };
      const liveTools = [...state.liveTools.filter((t) => !(t.name === tool.name && t.state === "running")), tool];
      patch(sid, { liveTools, ...(tool.state === "done" ? { messages: updateAssistant({ tools: [...assistant.tools, tool] }) } : {}) });
    } else if (event.type === "error") {
      ctx.eventError = event.text || "出错了";
      patch(sid, { error: ctx.eventError, status: "" });
    } else if (event.type === "done" && assistant) {
      const citations = Array.isArray(event.meta?.citations) ? event.meta.citations : assistant.citations;
      patch(sid, { status: "", messages: updateAssistant({ citations }) });
    }
  }

  async function execute(task) {
    let finish;
    const ctx = {
      task, controller: new AbortController(), runId: "", api: null, stopRequested: false,
      done: new Promise((resolve) => { finish = resolve; }),
    };
    activeRuns.set(task.sessionId, ctx);
    patch(task.sessionId, { busy: true, stopping: false, status: task.regenerate ? "重新生成…" : "研判中…", thinking: "", liveTools: [], error: "", runId: "" });
    let failure;
    try {
      ctx.api = getClient();
      await ensureLoaded(task.sessionId, ctx.api);
      if (!ctx.stopRequested && sessions.get(task.sessionId)?.draft) {
        migrateSession(task.sessionId, await ctx.api.createSession(task.prompt.slice(0, 28) || "新营销任务", { provider: task.provider }));
      }
      if (!ctx.stopRequested) {
        const messages = [...sessions.get(task.sessionId).messages];
        if (task.regenerate) while (messages.at(-1)?.role === "assistant") messages.pop();
        else messages.push({ id: `user-${task.requestId}`, role: "user", content: task.prompt || "（发送了附件）", attachments: task.attachments || [], tools: [], citations: [] });
        ctx.assistantId = `assistant-${task.requestId}`;
        messages.push({ id: ctx.assistantId, role: "assistant", content: "", thinking: "", tools: [], attachments: [], citations: [] });
        patch(task.sessionId, { messages });
        await ctx.api.chat({
          sessionId: task.sessionId, provider: task.provider, prompt: task.prompt, regenerate: task.regenerate,
          requestId: task.requestId, attachments: task.attachments, signal: ctx.controller.signal,
          onRun: (rid) => { ctx.runId = rid; patch(task.sessionId, { runId: rid }); },
          onEvent: (ev) => applyEvent(ctx, ev),
        });
      }
    } catch (error) {
      failure = error;
    } finally {
      const status = ctx.stopRequested ? "cancelled" : (ctx.eventError || failure) ? "error" : "completed";
      const error = ctx.stopRequested ? "" : (ctx.eventError || (failure ? errorText(failure) : ""));
      let messages = sessions.get(task.sessionId)?.messages || [];
      if (status === "cancelled" && ctx.assistantId) {
        messages = messages.map((m) => m.id === ctx.assistantId ? { ...m, content: m.content ? `${m.content}\n\n（已停止）` : "（已停止）" } : m);
      }
      if (activeRuns.get(task.sessionId) === ctx) activeRuns.delete(task.sessionId);
      patch(task.sessionId, { busy: false, stopping: false, status: status === "cancelled" ? "已停止" : "", error, messages, liveTools: [] });
      const result = { status, sessionId: task.sessionId, requestId: task.requestId, error };
      task.finish(result);
      finish(result);
      schedule();
      Promise.resolve().then(() => onSettled?.(ctx.api)).catch(() => {});
    }
  }

  async function deleteSession(id) {
    id = resolveId(id);
    patch(id, { deleting: true });
    await stopSession(id);
    id = resolveId(id);
    if (!sessions.get(id)?.draft) await getClient().deleteSession(id);
    sessions.delete(id);
    if (activeSessionId === id) createDraft();
    else publish();
    return id;
  }

  function resetAll() {
    sessions.clear();
    aliases.clear();
    loading.clear();
    activeRuns.clear();
    pending = [];
    createDraft();
  }

  createDraft();
  return {
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    getSnapshot: () => snapshot,
    createDraft, openSession, selectSession, enqueue, clearPending, stopSession, steerSession, deleteSession, resetAll,
    setError: (id, error) => patch(id, { error }),
  };
}
