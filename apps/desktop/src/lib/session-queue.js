const terminalStatuses = new Set(["cancelled", "ok", "completed", "done", "error", "failed", "timeout"]);
const makeId = () => globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
const errorText = (error) => error?.message || String(error);
const runStatus = (data) => data?.status || data?.run?.status;

const emptySession = (draft = false, extra = {}) => ({
  draft, loaded: draft, messages: [], busy: false, stopping: false, deleting: false,
  status: "", error: "", thinking: "", liveTools: [], approvals: [], runId: "",
  workingDir: "", permissionMode: "", ...extra,
});

const appendStopped = (messages, assistantId) =>
  messages.map((m) =>
    m.id === assistantId && !m.content.endsWith("（已停止）")
      ? { ...m, content: m.content ? `${m.content}\n\n（已停止）` : "（已停止）" }
      : m
  );

function toolPreview(event) {
  if (event.preview) return String(event.preview);
  if (event.text !== "running" || event.args == null) return "";
  let args = event.args;
  if (typeof args === "string") {
    try { args = JSON.parse(args); } catch { return args.slice(0, 80); }
  }
  return String(args?.command || args?.path || args?.url || args?.query || args?.content || JSON.stringify(args) || "").slice(0, 240);
}

// Owns execution and per-session UI state. Supports configurable concurrency
// (default 1 for strict serial compatibility; App passes 4 for true parallel sessions).
export function createSessionQueue({
  getClient, onSessionCreated, onSettled, onCompleted,
  cancelFallbackMs = 3000, maxPending = 8, maxConcurrent = 1,
}) {
  const sessions = new Map();
  const aliases = new Map();
  const loading = new Map();
  const activeRuns = new Map(); // sessionId -> ctx
  const unconfirmedStops = new Map();
  const listeners = new Set();
  let activeSessionId = "";
  let pending = [];
  let snapshot;
  let scheduled = false;

  const resolveId = (id) => { while (aliases.has(id)) id = aliases.get(id); return id; };

  function publish() {
    const counts = new Map();
    for (const task of pending) counts.set(task.sessionId, (counts.get(task.sessionId) || 0) + 1);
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

  function createDraft(extra = {}) {
    const id = `draft-${makeId()}`;
    sessions.set(id, emptySession(true, extra));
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
            workingDir: data.session?.workingDir ?? data.session?.working_dir ?? state.workingDir,
            permissionMode: data.session?.permissionMode ?? data.session?.permission_mode ?? state.permissionMode,
            messages: (data.messages || []).map((m) => ({
              ...m,
              tools: Array.isArray(m.tools) ? m.tools : [],
              attachments: Array.isArray(m.attachments) ? m.attachments : [],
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
      if (!api) throw new Error("底盘连接尚未就绪");
      await ensureLoaded(id, api);
    } catch (error) {
      patch(id, { error: errorText(error) });
    }
  }

  function migrateSession(oldId, session) {
    if (!session?.id) throw new Error("创建会话未返回会话 ID");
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
    for (const task of pending) if (task.sessionId === oldId) task.sessionId = id;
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

  function enqueue({
    sessionId = activeSessionId, provider = "default", prompt = "", regenerate = false,
    requestId = makeId(), workingDir, permissionMode, attachments,
  }) {
    sessionId = resolveId(sessionId);
    const state = sessions.get(sessionId);
    if (!state || state.deleting) throw new Error("会话已删除或正在删除");
    if (state.stopping) throw new Error("正在停止，请等待任务回收");
    if (unconfirmedStops.has(sessionId)) throw new Error("上次停止尚未确认，请先重试停止");
    if (!prompt.trim() && !regenerate && !(attachments?.length)) throw new Error("消息不能为空");
    const sessionPending = pending.filter((t) => t.sessionId === sessionId).length;
    if (regenerate && (activeRuns.has(sessionId) || sessionPending > 0 || (maxConcurrent === 1 && (activeRuns.size > 0 || pending.length > 0)))) {
      throw new Error("生成中，请先停止再重新生成");
    }
    if (regenerate && state.draft) throw new Error("没有可重新生成的会话");
    if (pending.length >= maxPending) throw new Error("排队已满（最多 8 条），请稍后再发");
    let finish;
    const done = new Promise((resolve) => { finish = resolve; });
    pending.push({
      sessionId, provider, prompt: prompt.trim(), requestId, regenerate, finish,
      workingDir: workingDir ?? state.workingDir,
      permissionMode: permissionMode ?? state.permissionMode,
      attachments: attachments || [],
    });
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

  const clearFallback = (ctx) => {
    if (ctx.fallbackTimer) clearTimeout(ctx.fallbackTimer);
    ctx.fallbackTimer = null;
  };
  const abortLater = (ctx) => {
    if (ctx.streamFinished || ctx.fallbackTimer) return;
    ctx.fallbackTimer = setTimeout(() => { ctx.fallbackTimer = null; ctx.controller.abort(); }, cancelFallbackMs);
  };

  function cancelRun(ctx) {
    if (!ctx.runId) return null;
    if (ctx.cancelPromise) return ctx.cancelPromise;
    clearFallback(ctx);
    ctx.cancelPromise = (async () => {
      try {
        const status = runStatus(await ctx.api.cancelRun(ctx.runId));
        if (!terminalStatuses.has(status)) throw new Error("底盘尚未确认任务回收");
        ctx.cancelStatus = status;
      } catch (error) {
        ctx.cancelError = errorText(error);
        try {
          const status = runStatus(await ctx.api.getRun(ctx.runId));
          if (terminalStatuses.has(status)) ctx.cancelStatus = status;
        } catch { /* show unconfirmed stop instead of claiming success */ }
      } finally {
        abortLater(ctx);
      }
    })();
    return ctx.cancelPromise;
  }

  function stopSession(id = activeSessionId) {
    id = resolveId(id);
    const removed = clearPending(id);
    const ctx = activeRuns.get(id) || null;
    if (!ctx) {
      const previous = unconfirmedStops.get(id);
      if (previous) return retryStop(previous);
      if (removed) patch(id, { status: "已停止", approvals: [] });
      return Promise.resolve({ status: "cancelled", sessionId: id });
    }
    ctx.stopRequested = true;
    patch(id, { stopping: true, status: "停止中…", error: "", approvals: [] });
    if (ctx.runId) cancelRun(ctx);
    else if (ctx.streamStarted) abortLater(ctx);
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
        status: "已发送插话补充…",
        messages: [...state.messages, { id: `steer-${makeId()}`, role: "user", content: `（实时补充）${cleaned}`, tools: [], attachments: [] }],
      });
    }
    return true;
  }

  function retryStop(ctx) {
    if (ctx.retryPromise) return ctx.retryPromise;
    const id = ctx.task.sessionId;
    if (!ctx.runId) return Promise.resolve({ status: "unconfirmed", sessionId: id });
    patch(id, { stopping: true, status: "停止中…", error: "", runId: ctx.runId });
    ctx.cancelPromise = null;
    ctx.cancelError = "";
    ctx.retryPromise = (async () => {
      await cancelRun(ctx);
      const status = ctx.cancelStatus === "cancelled" ? "cancelled" : terminalStatuses.has(ctx.cancelStatus) ? "completed" : "unconfirmed";
      if (status !== "unconfirmed") unconfirmedStops.delete(id);
      const rawMessages = sessions.get(id)?.messages || [];
      patch(id, {
        stopping: false,
        status: status === "cancelled" ? "已停止" : status === "completed" ? "已完成" : "停止未确认",
        messages: status === "cancelled" ? appendStopped(rawMessages, ctx.assistantId) : rawMessages,
        error: status === "unconfirmed" ? `未能确认底盘任务已停止：${ctx.cancelError || "请稍后重试"}` : "",
      });
      return { status, sessionId: id };
    })().finally(() => { ctx.retryPromise = null; });
    return ctx.retryPromise;
  }

  function reportRun(ctx, id, sid) {
    if (ctx.runId && id && ctx.runId !== id) throw new Error("底盘返回了不同的任务 ID，任务已中断");
    if (id) {
      ctx.runId = id;
      if (activeRuns.get(ctx.task.sessionId) === ctx) patch(ctx.task.sessionId, { runId: id });
      if (ctx.stopRequested) {
        if (activeRuns.get(ctx.task.sessionId) !== ctx && unconfirmedStops.get(ctx.task.sessionId) === ctx) void retryStop(ctx);
        else cancelRun(ctx);
      }
    }
    if (sid && sid !== ctx.task.sessionId) throw new Error("底盘返回了不同的会话 ID，任务已中断");
  }

  function applyEvent(ctx, event, sid) {
    if (sid && sid !== ctx.task.sessionId) throw new Error("底盘返回了不同的会话 ID，任务已中断");
    if (event.sessionId && event.sessionId !== ctx.task.sessionId) throw new Error("底盘事件属于其他会话，任务已中断");
    if (event.type === "run") reportRun(ctx, event.meta?.runId || event.runId, sid);
    if (activeRuns.get(ctx.task.sessionId) !== ctx) return;
    if (event.type === "done") ctx.streamStatus = event.meta?.status || event.status;
    if (event.type === "cancelled") ctx.streamStatus = "cancelled";
    const sessionId = ctx.task.sessionId;
    const state = sessions.get(sessionId);
    if (ctx.stopRequested || !state || state.deleting) return;
    const assistant = state.messages.find((m) => m.id === ctx.assistantId);
    const updateAssistant = (changes) => state.messages.map((m) => (m.id === ctx.assistantId ? { ...m, ...changes } : m));

    if (event.type === "status") patch(sessionId, { status: event.text || "" });
    else if (event.type === "thinking" && assistant) {
      const thinking = (assistant.thinking || "") + (event.text || "");
      patch(sessionId, { thinking, messages: updateAssistant({ thinking }) });
    } else if (event.type === "text" && assistant) {
      patch(sessionId, { messages: updateAssistant({ content: assistant.content + (event.text || "") }) });
    } else if (event.type === "tool" && assistant) {
      const tool = {
        name: event.name || "tool", state: event.text || "running",
        args: event.args || {}, preview: toolPreview(event), output: event.output || "",
      };
      const liveTools = [...state.liveTools.filter((t) => !(t.name === tool.name && t.state === "running")), tool];
      patch(sessionId, { liveTools, ...(tool.state === "done" ? { messages: updateAssistant({ tools: [...assistant.tools, tool] }) } : {}) });
    } else if (event.type === "approval" && event.approvalId && (!event.runId || event.runId === ctx.runId)) {
      patch(sessionId, { approvals: [...state.approvals.filter((a) => a.approvalId !== event.approvalId), { ...event, runId: ctx.runId, resolving: false }] });
    } else if (event.type === "approval_resolved") {
      patch(sessionId, { approvals: state.approvals.filter((a) => a.approvalId !== event.approvalId) });
    } else if (event.type === "error") {
      ctx.eventError = event.text || "出错了";
      patch(sessionId, { error: ctx.eventError, status: "" });
    } else if (event.type === "done") {
      patch(sessionId, { status: "" });
    }
  }

  async function execute(task) {
    let finish;
    const ctx = {
      task, controller: new AbortController(), runId: "", api: null,
      stopRequested: false, streamStarted: false, streamFinished: false,
      done: new Promise((resolve) => { finish = resolve; }),
    };
    activeRuns.set(task.sessionId, ctx);
    patch(task.sessionId, { busy: true, stopping: false, status: task.regenerate ? "重新生成…" : "发送中…", thinking: "", liveTools: [], approvals: [], error: "", runId: "" });
    let failure;
    try {
      ctx.api = getClient();
      if (!ctx.api) throw new Error("底盘连接尚未就绪");
      await ensureLoaded(task.sessionId, ctx.api);
      if (!ctx.stopRequested && sessions.get(task.sessionId)?.draft) {
        const created = await ctx.api.createSession(task.prompt.slice(0, 28) || "新对话", {
          workingDir: task.workingDir || "",
          permissionMode: task.permissionMode || "",
          provider: task.provider || "",
        });
        migrateSession(task.sessionId, created);
      }
      if (!ctx.stopRequested) {
        const messages = [...sessions.get(task.sessionId).messages];
        if (task.regenerate) while (messages.at(-1)?.role === "assistant") messages.pop();
        else messages.push({ id: `user-${task.requestId}`, role: "user", content: task.prompt || "（发送了附件）", attachments: task.attachments || [] });
        ctx.assistantId = `assistant-${task.requestId}`;
        messages.push({ id: ctx.assistantId, role: "assistant", content: "", thinking: "", tools: [], attachments: [] });
        patch(task.sessionId, { messages });
        ctx.streamStarted = true;
        await ctx.api.chat({
          sessionId: task.sessionId, provider: task.provider, prompt: task.prompt, regenerate: task.regenerate,
          requestId: task.requestId, workingDir: task.workingDir, permissionMode: task.permissionMode,
          attachments: task.attachments, signal: ctx.controller.signal,
          onRun: (id, sid) => reportRun(ctx, id, sid),
          onEvent: (event, sid) => applyEvent(ctx, event, sid),
        });
      }
    } catch (error) {
      failure = error;
      if (ctx.runId) cancelRun(ctx);
    } finally {
      ctx.streamFinished = true;
      clearFallback(ctx);
      if (ctx.stopRequested && ctx.runId) cancelRun(ctx);
      if (ctx.cancelPromise) await ctx.cancelPromise;
      let status = "completed";
      let label = "";
      let error = ctx.eventError || (failure ? errorText(failure) : "");
      if (ctx.stopRequested) {
        const terminal = ctx.cancelStatus || ctx.streamStatus;
        if (!ctx.streamStarted || terminal === "cancelled") {
          status = "cancelled"; label = "已停止"; error = "";
        } else if (terminalStatuses.has(terminal)) {
          status = ["error", "failed", "timeout"].includes(terminal) ? "error" : "completed";
          label = status === "completed" ? "已完成" : "任务已结束";
          error = ctx.eventError || "";
        } else {
          status = "unconfirmed"; label = "停止未确认";
          error = `未能确认底盘任务已停止：${ctx.cancelError || "连接已中断，未收到任务回收确认"}`;
        }
      } else if (error) {
        status = "error";
      }
      let messages = sessions.get(task.sessionId)?.messages || [];
      if (status === "cancelled" && ctx.assistantId) messages = appendStopped(messages, ctx.assistantId);
      else if (error) messages = messages.filter((m) => m.id !== ctx.assistantId || m.content || m.thinking || m.tools?.length);
      if (status === "unconfirmed") {
        unconfirmedStops.set(task.sessionId, ctx);
        clearPending(task.sessionId);
      }
      if (activeRuns.get(task.sessionId) === ctx) activeRuns.delete(task.sessionId);
      patch(task.sessionId, { busy: false, stopping: false, status: label, error, messages, liveTools: [], approvals: [] });
      const result = { status, sessionId: task.sessionId, requestId: task.requestId, error };
      task.finish(result);
      finish(result);
      schedule();
      if (status === "completed") {
        const preview = messages.find((m) => m.id === ctx.assistantId)?.content?.slice(0, 100) || "";
        Promise.resolve().then(() => onCompleted?.({ sessionId: task.sessionId, active: activeSessionId === task.sessionId, preview })).catch(() => {});
      }
      Promise.resolve().then(() => onSettled?.(ctx.api)).catch(() => {});
    }
  }

  async function deleteSession(id) {
    id = resolveId(id);
    if (!sessions.has(id)) sessions.set(id, emptySession());
    const api = activeRuns.get(id)?.api || getClient();
    patch(id, { deleting: true });
    try {
      const stopped = await stopSession(id);
      id = resolveId(id);
      if (stopped.status === "unconfirmed") throw new Error("任务停止尚未确认，请稍后再删除会话");
      if (!sessions.get(id)?.draft) {
        if (!api) throw new Error("底盘连接尚未就绪");
        await api.deleteSession(id);
      }
      sessions.delete(id);
      if (activeSessionId === id) createDraft();
      else publish();
      return id;
    } catch (error) {
      patch(id, { deleting: false, error: errorText(error) });
      throw error;
    }
  }

  async function resolveApproval(id, approvalId, approved, scope) {
    id = resolveId(id);
    const ctx = activeRuns.get(id) || null;
    const state = sessions.get(id);
    const approval = state?.approvals.find((a) => a.approvalId === approvalId);
    if (!ctx || ctx.stopRequested || !approval || approval.resolving) return;
    const setResolving = (resolving) =>
      (sessions.get(id)?.approvals || []).map((a) => (a.approvalId === approvalId ? { ...a, resolving } : a));
    patch(id, { approvals: setResolving(true), error: "" });
    try {
      await (scope ? ctx.api.resolveApproval(approval.runId, approvalId, approved, scope) : ctx.api.resolveApproval(approval.runId, approvalId, approved));
      patch(id, { approvals: (sessions.get(id)?.approvals || []).filter((a) => a.approvalId !== approvalId) });
    } catch (error) {
      if (activeRuns.get(id) !== ctx || ctx.stopRequested) return;
      patch(id, { error: errorText(error), approvals: setResolving(false) });
    }
  }

  createDraft();
  return {
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    getSnapshot: () => snapshot,
    createDraft, openSession, selectSession, enqueue, clearPending, stopSession, steerSession, deleteSession, resolveApproval,
    setSessionMeta: (id, meta) => patch(id, meta),
    setError: (id, error) => patch(id, { error }),
  };
}
