import test from "node:test";
import assert from "node:assert/strict";
import { createSessionQueue } from "../src/lib/session-queue.js";
import { renderMarkdown } from "../src/lib/markdown.js";

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const tick = () => new Promise((resolve) => setImmediate(resolve));

test("多会话真并发：A 与 B 同时执行，停止 A 不影响 B，B 完成后触发通知", async () => {
  const chats = [];
  const steers = [];
  const approvals = [];
  const completed = [];
  const api = {
    getSession: async () => ({ messages: [] }),
    createSession: async (title) => ({ id: `s-${title}`, title }),
    deleteSession: async () => {},
    cancelRun: async () => ({ ok: true, status: "cancelled" }),
    getRun: async () => ({ status: "running" }),
    steerRun: async (runId, text) => { steers.push({ runId, text }); return { ok: true }; },
    resolveApproval: async (...args) => { approvals.push(args); return { ok: true }; },
    chat(options) {
      const done = deferred();
      chats.push({ ...options, done });
      options.signal.addEventListener("abort", () => done.reject(new DOMException("aborted", "AbortError")), { once: true });
      return done.promise;
    },
  };
  const queue = createSessionQueue({
    getClient: () => api,
    maxConcurrent: 4,
    onCompleted: (info) => completed.push(info),
  });

  await queue.openSession("A");
  const taskA = queue.enqueue({ sessionId: "A", prompt: "long A" });
  await queue.openSession("B");
  const taskB = queue.enqueue({ sessionId: "B", prompt: "long B" });
  await tick();

  assert.equal(chats.length, 2, "A and B must run concurrently");
  assert.equal(queue.getSnapshot().activeCount, 2);
  chats[0].onRun("run-A", "A");
  chats[1].onRun("run-B", "B");

  // Mid-run steer on B
  assert.equal(await queue.steerSession("B", "请重点看性能"), true);
  assert.deepEqual(steers, [{ runId: "run-B", text: "请重点看性能" }]);

  // Session-scoped approval on B
  chats[1].onEvent({ type: "approval", approvalId: "ap-1", runId: "run-B", kind: "shell", canAllowSession: true }, "B");
  await queue.resolveApproval("B", "ap-1", true, "session");
  assert.deepEqual(approvals, [["run-B", "ap-1", true, "session"]]);

  // Stop A while keeping B active
  const stopA = queue.stopSession("A");
  chats[0].done.resolve();
  assert.equal((await stopA).status, "cancelled");
  await taskA.done;
  assert.equal(queue.getSnapshot().sessions.B.busy, true);

  // Switch active to A so B completes in background and fires notification
  queue.selectSession("A");
  chats[1].onEvent({ type: "text", text: "B done result" }, "B");
  chats[1].done.resolve();
  await taskB.done;
  await tick();
  assert.equal(completed.length, 1);
  assert.equal(completed[0].sessionId, "B");
  assert.equal(completed[0].active, false);
  assert.match(completed[0].preview, /B done result/);
});

test("Markdown 支持表格、引用、Diff 高亮并防 XSS", () => {
  const html = renderMarkdown([
    "> 引用 <script>alert(1)</script>",
    "",
    "| 项目 | 状态 |",
    "| --- | --- |",
    "| 并发 | 完成 |",
    "",
    "```diff",
    "-old",
    "+new",
    "```",
  ].join("\n"));
  assert.match(html, /<blockquote class="md-quote">/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /<table class="md-table">/);
  assert.match(html, /class="diff-del"/);
  assert.match(html, /class="diff-add"/);
});
