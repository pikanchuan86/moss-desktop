import test from "node:test";
import assert from "node:assert/strict";
import { createSessionQueue } from "../src/lib/session-queue.js";

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const tick = () => new Promise((resolve) => setImmediate(resolve));
const view = (queue, id = queue.getSnapshot().activeSessionId) => queue.getSnapshot().sessions[id];

function fixture(overrides = {}, queueOptions = {}) {
  const chats = [];
  const cancelled = [];
  const deleted = [];
  const approvals = [];
  let sequence = 0;
  const api = {
    getSession: async () => ({ messages: [] }),
    createSession: async (title) => ({ id: `created-${++sequence}`, title }),
    deleteSession: async (id) => { deleted.push(id); },
    chat(options) {
      const done = deferred();
      const call = { ...options, done };
      chats.push(call);
      options.signal.addEventListener("abort", () => done.reject(new DOMException("aborted", "AbortError")), { once: true });
      return done.promise;
    },
    cancelRun: async (id) => { cancelled.push(id); return { ok: true, status: "cancelled" }; },
    getRun: async () => ({ status: "running" }),
    resolveApproval: async (...args) => { approvals.push(args); return { ok: true }; },
    ...overrides,
  };
  let activeClient = api;
  const queue = createSessionQueue({ getClient: () => activeClient, ...queueOptions });
  return { queue, api, chats, cancelled, deleted, approvals, setClient: (client) => { activeClient = client; } };
}

async function start(f, id, prompt = id, provider = "default") {
  await f.queue.openSession(id);
  const task = f.queue.enqueue({ sessionId: id, provider, prompt });
  await tick();
  return task;
}

test("A 运行时切换 B 排队，任务保留目标/provider/requestId，切回恢复快照", async () => {
  const f = fixture();
  const first = await start(f, "A", "question A", "default");
  f.chats[0].onRun("run-A", "A");
  await f.queue.openSession("B");
  const second = f.queue.enqueue({ sessionId: "B", provider: "fast", prompt: "question B", requestId: "request-B" });
  assert.deepEqual(f.queue.getSnapshot().pending, [{ sessionId: "B", provider: "fast", prompt: "question B", requestId: "request-B", regenerate: false }]);
  f.chats[0].onEvent({ type: "thinking", text: "reasoning A" }, "A");
  f.chats[0].onEvent({ type: "status", text: "working A" }, "A");
  f.chats[0].onEvent({ type: "tool", name: "shell", text: "running", args: { command: "pwd" } }, "A");
  f.chats[0].onEvent({ type: "text", text: "answer A" }, "A");
  assert.equal(view(f.queue).thinking, "");
  assert.equal(view(f.queue).status, "");
  assert.deepEqual(view(f.queue).liveTools, []);
  assert.deepEqual(view(f.queue).messages, []);
  assert.equal(view(f.queue).busy, false);
  await f.queue.openSession("A");
  assert.equal(view(f.queue).busy, true);
  assert.equal(view(f.queue).thinking, "reasoning A");
  assert.equal(view(f.queue).status, "working A");
  assert.equal(view(f.queue).messages.at(-1).content, "answer A");
  assert.equal(view(f.queue).liveTools[0].preview, "pwd");
  await f.queue.openSession("B");
  f.chats[0].done.resolve();
  await first.done;
  await tick();
  assert.equal(f.chats.length, 2);
  assert.equal(f.chats[1].sessionId, "B");
  assert.equal(f.chats[1].prompt, "question B");
  assert.equal(f.chats[1].provider, "fast");
  assert.equal(f.chats[1].requestId, "request-B");
  assert.equal(view(f.queue, "A").messages.at(-1).content, "answer A");
  f.chats[1].done.resolve();
  await second.done;
});

test("切换不受慢历史请求和旧流回调覆盖", async () => {
  const history = deferred();
  const f = fixture({ getSession: async (id) => id === "A" ? history.promise : { messages: [{ id: "B-user", role: "user", content: "B history" }] } });
  const openA = f.queue.openSession("A");
  await f.queue.openSession("B");
  history.resolve({ messages: [{ id: "A-user", role: "user", content: "A history" }] });
  await openA;
  assert.equal(f.queue.getSnapshot().activeSessionId, "B");
  assert.equal(view(f.queue).messages[0].content, "B history");
  const task = f.queue.enqueue({ sessionId: "B", prompt: "new B" });
  await tick();
  f.chats[0].done.resolve();
  await task.done;
  f.chats[0].onEvent({ type: "status", text: "late event" }, "B");
  assert.equal(view(f.queue).status, "");
});

test("草稿创建和后续排队一起迁移到真实 ID，创建完成不切走当前会话", async () => {
  const creation = deferred();
  const f = fixture({ createSession: () => creation.promise });
  const draft = f.queue.getSnapshot().activeSessionId;
  const first = f.queue.enqueue({ sessionId: draft, provider: "default", prompt: "one" });
  await tick();
  const second = f.queue.enqueue({ sessionId: draft, provider: "advanced", prompt: "two" });
  await f.queue.openSession("B");
  creation.resolve({ id: "saved-A", title: "one" });
  await tick();
  assert.equal(f.queue.getSnapshot().activeSessionId, "B");
  assert.equal(f.chats[0].sessionId, "saved-A");
  assert.equal(f.queue.getSnapshot().pending[0].sessionId, "saved-A");
  f.chats[0].done.resolve();
  await first.done;
  await tick();
  assert.equal(f.chats[1].sessionId, "saved-A");
  assert.equal(f.chats[1].provider, "advanced");
  f.chats[1].done.resolve();
  await second.done;
  assert.equal(view(f.queue, "saved-A").messages.filter((m) => m.role === "user").length, 2);
});

test("停止当前可见 B 只移除 B pending，A 继续且不会被误停", async () => {
  const f = fixture();
  const a = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  await f.queue.openSession("B");
  const b = f.queue.enqueue({ sessionId: "B", prompt: "queued B" });
  const a2 = f.queue.enqueue({ sessionId: "A", prompt: "queued A" });
  await f.queue.stopSession();
  assert.equal((await b.done).status, "cancelled");
  assert.deepEqual(f.cancelled, []);
  assert.equal(f.chats[0].signal.aborted, false);
  assert.equal(view(f.queue, "A").busy, true);
  assert.equal(view(f.queue, "B").status, "已停止");
  f.chats[0].done.resolve();
  await a.done;
  await tick();
  assert.equal(f.chats[1].sessionId, "A");
  f.chats[1].done.resolve();
  await a2.done;
});

test("停止先清同会话队列，cancel 确认后仍等待流结束，最后只启动 B", async () => {
  const acknowledgement = deferred();
  const cancels = [];
  const f = fixture({ cancelRun: (id) => { cancels.push(id); return acknowledgement.promise; } });
  const a = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  const removed = f.queue.enqueue({ sessionId: "A", prompt: "must not run" });
  await f.queue.openSession("B");
  const b = f.queue.enqueue({ sessionId: "B", prompt: "next B" });
  f.queue.selectSession("A");
  const stopped = f.queue.stopSession();
  const stoppedAgain = f.queue.stopSession();
  assert.deepEqual(cancels, ["run-A"]);
  assert.equal((await removed.done).status, "cancelled");
  assert.equal(view(f.queue).status, "停止中…");
  assert.throws(() => f.queue.enqueue({ sessionId: "A", prompt: "too early" }), /正在停止/);
  acknowledgement.resolve({ ok: true, status: "cancelled" });
  await tick();
  assert.equal(view(f.queue).busy, true);
  assert.equal(f.chats.length, 1);
  assert.equal(f.chats[0].signal.aborted, false);
  f.chats[0].onEvent({ type: "text", text: "must not update" }, "A");
  f.chats[0].done.resolve();
  assert.equal((await stopped).status, "cancelled");
  await stoppedAgain;
  await a.done;
  await tick();
  assert.equal(view(f.queue, "A").status, "已停止");
  assert.equal(view(f.queue, "A").messages.at(-1).content, "（已停止）");
  assert.equal(f.chats[1].sessionId, "B");
  f.chats[1].done.resolve();
  await b.done;
});

test("流先结束也必须等 cancel 回收确认才释放 busy", async () => {
  const acknowledgement = deferred();
  const f = fixture({ cancelRun: () => acknowledgement.promise });
  const task = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  const stop = f.queue.stopSession();
  f.chats[0].done.resolve();
  await tick();
  assert.equal(view(f.queue).busy, true);
  assert.equal(view(f.queue).status, "停止中…");
  acknowledgement.resolve({ ok: true, status: "cancelled" });
  await stop;
  await task.done;
  assert.equal(view(f.queue).busy, false);
  assert.equal(view(f.queue).status, "已停止");
});

test("runId 之前停止，收到 ID 后补 cancel 且不提前中断流", async () => {
  const acknowledgement = deferred();
  const cancels = [];
  const f = fixture({ cancelRun: (id) => { cancels.push(id); return acknowledgement.promise; } });
  const task = await start(f, "A");
  const stop = f.queue.stopSession();
  assert.deepEqual(cancels, []);
  assert.equal(f.chats[0].signal.aborted, false);
  f.chats[0].onRun("late-run", "A");
  assert.deepEqual(cancels, ["late-run"]);
  assert.equal(view(f.queue).stopping, true);
  acknowledgement.resolve({ ok: true, status: "cancelled" });
  f.chats[0].onEvent({ type: "cancelled" }, "A");
  f.chats[0].done.resolve();
  await stop;
  assert.equal((await task.done).status, "cancelled");
});

test("取消已完成任务显示已完成，不伪造已停止标记", async () => {
  const f = fixture({ cancelRun: async () => ({ ok: true, status: "ok" }) });
  const task = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  f.chats[0].onEvent({ type: "text", text: "finished" }, "A");
  const stopped = f.queue.stopSession();
  f.chats[0].done.resolve();
  assert.equal((await stopped).status, "completed");
  await task.done;
  assert.equal(view(f.queue).status, "已完成");
  assert.equal(view(f.queue).messages.at(-1).content, "finished");
});

test("cancel 网络失败使用 GET 验证；无确认时释放 busy 并明确停止未确认", async () => {
  const f = fixture({ cancelRun: async () => { throw new Error("offline"); }, getRun: async () => ({ status: "running" }) }, { cancelFallbackMs: 5 });
  const task = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  const stopped = await f.queue.stopSession();
  assert.equal(stopped.status, "unconfirmed");
  assert.equal(f.chats[0].signal.aborted, true);
  assert.equal(view(f.queue).busy, false);
  assert.equal(view(f.queue).status, "停止未确认");
  assert.match(view(f.queue).error, /offline/);
  await task.done;
});

test("cancel 请求失败但 GET 已回收，停止仍能正确确认", async () => {
  const f = fixture({ cancelRun: async () => { throw new Error("response lost"); }, getRun: async () => ({ status: "cancelled" }) });
  const task = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  const stop = f.queue.stopSession();
  f.chats[0].done.resolve();
  await stop;
  assert.equal((await task.done).status, "cancelled");
  assert.equal(view(f.queue).error, "");
});

test("没有 runId 的停止走 Abort 后备，不假报已停止", async () => {
  const f = fixture({}, { cancelFallbackMs: 5 });
  const task = await start(f, "A");
  const stopped = await f.queue.stopSession();
  assert.equal(stopped.status, "unconfirmed");
  assert.equal(f.chats[0].signal.aborted, true);
  assert.deepEqual(f.cancelled, []);
  assert.equal(f.queue.getSnapshot().busy, false);
  await task.done;
});

test("创建会话期间停止会等待创建完成，不启动聊天也不删已有会话", async () => {
  const creation = deferred();
  const f = fixture({ createSession: () => creation.promise });
  const draft = f.queue.getSnapshot().activeSessionId;
  const task = f.queue.enqueue({ sessionId: draft, prompt: "first" });
  await tick();
  const queued = f.queue.enqueue({ sessionId: draft, prompt: "second" });
  const stop = f.queue.stopSession(draft);
  assert.equal(view(f.queue).busy, true);
  creation.resolve({ id: "created", title: "first" });
  assert.equal((await stop).status, "cancelled");
  await task.done;
  assert.equal((await queued.done).status, "cancelled");
  assert.equal(f.chats.length, 0);
  assert.deepEqual(f.deleted, []);
  assert.equal(view(f.queue, "created").busy, false);
});

test("创建失败释放 busy，其他会话排队继续并在执行时获取当前 client", async () => {
  const creation = deferred();
  const f = fixture({ createSession: () => creation.promise });
  const draft = f.queue.getSnapshot().activeSessionId;
  const first = f.queue.enqueue({ sessionId: draft, prompt: "create fail" });
  await tick();
  await f.queue.openSession("B");
  const next = f.queue.enqueue({ sessionId: "B", prompt: "works" });
  const replacementCalls = [];
  f.setClient({ ...f.api, chat: async (options) => { replacementCalls.push(options); } });
  creation.reject(new Error("create offline"));
  assert.equal((await first.done).status, "error");
  assert.equal((await next.done).status, "completed");
  assert.equal(replacementCalls[0].sessionId, "B");
  assert.equal(view(f.queue, draft).busy, false);
  assert.match(view(f.queue, draft).error, /create offline/);
  assert.equal(f.queue.getSnapshot().busy, false);
});

test("历史/网络失败都释放队列，刷新列表失败也不能卡住 busy", async () => {
  const f = fixture({ getSession: async (id) => { if (id === "A") throw new Error("history offline"); return { messages: [] }; } }, { onSettled: async () => { throw new Error("list offline"); } });
  f.queue.selectSession("A");
  const a = f.queue.enqueue({ sessionId: "A", prompt: "history fails" });
  await f.queue.openSession("B");
  const b = f.queue.enqueue({ sessionId: "B", prompt: "network fails" });
  assert.equal((await a.done).status, "error");
  await tick();
  f.chats[0].onRun("run-B", "B");
  f.chats[0].done.reject(new Error("stream offline"));
  assert.equal((await b.done).status, "error");
  assert.deepEqual(f.cancelled, ["run-B"]);
  assert.equal(f.queue.getSnapshot().busy, false);
  assert.match(view(f.queue, "A").error, /history offline/);
  assert.match(view(f.queue, "B").error, /stream offline/);
  assert.equal(view(f.queue, "B").messages.filter((m) => m.role === "assistant").length, 0);
});

test("删除运行会话先取消、等待流清理，再删除，仅移除所属队列", async () => {
  const ack = deferred();
  const f = fixture({ cancelRun: () => ack.promise });
  const a = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  const doomed = f.queue.enqueue({ sessionId: "A", prompt: "doomed" });
  await f.queue.openSession("B");
  const b = f.queue.enqueue({ sessionId: "B", prompt: "survives" });
  const deletion = f.queue.deleteSession("A");
  assert.equal((await doomed.done).status, "cancelled");
  assert.deepEqual(f.deleted, []);
  ack.resolve({ status: "cancelled" });
  await tick();
  assert.deepEqual(f.deleted, []);
  f.chats[0].done.resolve();
  await a.done;
  assert.equal(await deletion, "A");
  assert.deepEqual(f.deleted, ["A"]);
  assert.equal(view(f.queue, "A"), undefined);
  assert.equal(f.queue.getSnapshot().activeSessionId, "B");
  await tick();
  f.chats[1].done.resolve();
  await b.done;
});

test("删除与历史加载竞态不恢复已删除会话，新对话也不删除别人", async () => {
  const history = deferred();
  const f = fixture({ getSession: () => history.promise });
  const opening = f.queue.openSession("A");
  const draft = f.queue.createDraft();
  assert.deepEqual(f.deleted, []);
  await f.queue.deleteSession("A");
  history.resolve({ messages: [{ id: "late", role: "user", content: "old" }] });
  await opening;
  assert.equal(view(f.queue, "A"), undefined);
  assert.equal(f.queue.getSnapshot().activeSessionId, draft);
  assert.deepEqual(view(f.queue).messages, []);
});

test("创建中的草稿删除使用真实 ID，切换到 B 后不会误删 B", async () => {
  const creation = deferred();
  const f = fixture({ createSession: () => creation.promise });
  const draft = f.queue.getSnapshot().activeSessionId;
  const task = f.queue.enqueue({ sessionId: draft, prompt: "first" });
  await tick();
  const deletion = f.queue.deleteSession(draft);
  await f.queue.openSession("B");
  creation.resolve({ id: "new-A", title: "first" });
  await task.done;
  assert.equal(await deletion, "new-A");
  assert.deepEqual(f.deleted, ["new-A"]);
  assert.equal(f.chats.length, 0);
  assert.equal(f.queue.getSnapshot().activeSessionId, "B");
});

test("Abort 后迟到的 runId 继续 cancel，确认前禁止重发，旧回调不污染新任务", async () => {
  const f = fixture({}, { cancelFallbackMs: 5 });
  const first = await start(f, "A");
  const oldCall = f.chats[0];
  await f.queue.stopSession();
  await first.done;
  assert.throws(() => f.queue.enqueue({ sessionId: "A", prompt: "too soon" }), /尚未确认/);
  oldCall.onRun("late-old-run", "A");
  await tick();
  const next = f.queue.enqueue({ sessionId: "A", prompt: "new run" });
  await tick();
  f.chats[1].onRun("new-run", "A");
  oldCall.onRun("late-old-run", "A");
  oldCall.onEvent({ type: "run", meta: { runId: "late-old-run" } }, "A");
  oldCall.onEvent({ type: "text", text: "old text" }, "A");
  await tick();
  assert.deepEqual(f.cancelled, ["late-old-run"]);
  assert.equal(view(f.queue).runId, "new-run");
  assert.equal(view(f.queue).busy, true);
  assert.equal(view(f.queue).messages.at(-1).content, "");
  f.chats[1].done.resolve();
  await next.done;
});

test("未确认停止不能继续删除会话，后端删除失败保留会话", async () => {
  const f = fixture({ cancelRun: async () => { throw new Error("offline"); } }, { cancelFallbackMs: 5 });
  const task = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  await assert.rejects(f.queue.deleteSession("A"), /尚未确认/);
  await task.done;
  assert.deepEqual(f.deleted, []);
  assert.equal(view(f.queue).deleting, false);
  assert.equal(f.queue.getSnapshot().activeSessionId, "A");
  await assert.rejects(f.queue.deleteSession("A"), /尚未确认/);
  assert.deepEqual(f.deleted, []);
  f.api.cancelRun = async () => ({ status: "cancelled" });
  assert.equal((await f.queue.stopSession("A")).status, "cancelled");
  assert.equal(view(f.queue).status, "已停止");
  assert.equal(await f.queue.deleteSession("A"), "A");
  assert.deepEqual(f.deleted, ["A"]);
  const failure = fixture({ deleteSession: async () => { throw new Error("delete offline"); } });
  await failure.queue.openSession("saved-session");
  await assert.rejects(failure.queue.deleteSession("saved-session"), /delete offline/);
  assert.equal(view(failure.queue).deleting, false);
  assert.equal(failure.queue.getSnapshot().activeSessionId, "saved-session");
});

test("队列上限与清空按会话计算，不影响正在执行的请求", async () => {
  const f = fixture({}, { maxPending: 2 });
  const a = await start(f, "A");
  const a2 = f.queue.enqueue({ sessionId: "A", prompt: "A2" });
  await f.queue.openSession("B");
  const b = f.queue.enqueue({ sessionId: "B", prompt: "B" });
  assert.throws(() => f.queue.enqueue({ sessionId: "B", prompt: "full" }), /排队已满/);
  assert.equal(f.queue.clearPending("B"), 1);
  assert.equal((await b.done).status, "cancelled");
  assert.equal(f.queue.getSnapshot().pending[0].sessionId, "A");
  f.chats[0].done.resolve();
  await a.done;
  await tick();
  assert.equal(f.chats[1].prompt, "A2");
  f.chats[1].done.resolve();
  await a2.done;
});

test("重新生成使用同一调度器且保留用户轮次，不跨会话替换回复", async () => {
  const f = fixture({ getSession: async () => ({ messages: [
    { id: "u1", role: "user", content: "first" },
    { id: "a1", role: "assistant", content: "answer" },
  ] }) });
  await f.queue.openSession("A");
  const task = f.queue.enqueue({ sessionId: "A", provider: "advanced", regenerate: true });
  await tick();
  await f.queue.openSession("B");
  f.chats[0].onEvent({ type: "text", text: "regenerated A" }, "A");
  f.chats[0].done.resolve();
  await task.done;
  assert.equal(f.chats[0].regenerate, true);
  assert.equal(f.chats[0].provider, "advanced");
  assert.equal(view(f.queue, "A").messages.length, 2);
  assert.equal(view(f.queue, "A").messages.at(-1).content, "regenerated A");
  assert.equal(view(f.queue, "B").messages.at(-1).content, "answer");
});

test("审批按会话恢复、只提交一次，resolved/停止会清除", async () => {
  const acknowledgement = deferred();
  const posted = [];
  const f = fixture({ resolveApproval: (...args) => { posted.push(args); return acknowledgement.promise; } });
  const task = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  f.chats[0].onEvent({ type: "approval", runId: "run-A", approvalId: "permission-1", kind: "shell", title: "Run pwd", detail: "pwd" }, "A");
  await f.queue.openSession("B");
  assert.deepEqual(view(f.queue).approvals, []);
  f.queue.selectSession("A");
  assert.equal(view(f.queue).approvals[0].detail, "pwd");
  const first = f.queue.resolveApproval("A", "permission-1", true);
  await f.queue.resolveApproval("A", "permission-1", true);
  assert.deepEqual(posted, [["run-A", "permission-1", true]]);
  f.chats[0].onEvent({ type: "approval_resolved", approvalId: "permission-1" }, "A");
  acknowledgement.resolve({ ok: true });
  await first;
  assert.deepEqual(view(f.queue).approvals, []);
  f.chats[0].onEvent({ type: "approval", runId: "run-A", approvalId: "permission-2", detail: "diff" }, "A");
  const stop = f.queue.stopSession();
  assert.deepEqual(view(f.queue).approvals, []);
  f.chats[0].done.resolve();
  await stop;
  await task.done;
});

test("审批拒绝与网络失败只影响所属会话，并允许重试", async () => {
  let first = true;
  const f = fixture({ resolveApproval: async () => { if (first) { first = false; throw new Error("approval offline"); } return { ok: true }; } });
  const task = await start(f, "A");
  f.chats[0].onRun("run-A", "A");
  f.chats[0].onEvent({ type: "approval", runId: "run-A", approvalId: "p", kind: "protected_file", detail: "-old\n+new" }, "A");
  await f.queue.openSession("B");
  await f.queue.resolveApproval("A", "p", false);
  assert.equal(view(f.queue).error, "");
  assert.equal(view(f.queue, "A").approvals[0].resolving, false);
  assert.match(view(f.queue, "A").error, /approval offline/);
  await f.queue.resolveApproval("A", "p", false);
  assert.deepEqual(view(f.queue, "A").approvals, []);
  f.chats[0].done.resolve();
  await task.done;
});
