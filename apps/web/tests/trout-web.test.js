import test from "node:test";
import assert from "node:assert/strict";
import { createSessionQueue } from "../src/lib/session-queue.js";
import { renderMarkdown } from "../src/lib/markdown.js";
import { createCloudClient } from "../src/lib/api.js";

const deferred = () => {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};

test("session queue runs 4 sessions concurrently, supports steer & isolated stop", async () => {
  const gates = new Map();
  const steered = [];
  const cancelled = [];
  let seq = 0;

  const client = {
    async createSession(title) {
      seq += 1;
      return { id: `s-${seq}`, title };
    },
    async getSession(id) {
      return { id, messages: [] };
    },
    async chat({ sessionId, prompt, onRun, onEvent, signal }) {
      const runId = `run-${sessionId}`;
      onRun(runId);
      const gate = deferred();
      gates.set(sessionId, { gate, onEvent });
      signal?.addEventListener("abort", () => gate.resolve("aborted"));
      await gate.promise;
      if (!signal?.aborted) {
        onEvent({ type: "text", text: `reply:${prompt}` });
        onEvent({ type: "done", meta: { citations: [{ title: "官网", url: "https://example.com" }] } });
      }
    },
    async steerRun(runId, text) {
      steered.push({ runId, text });
      return { ok: true };
    },
    async cancelRun(runId) {
      cancelled.push(runId);
      const sid = runId.replace(/^run-/, "");
      gates.get(sid)?.gate.resolve("cancelled");
      return { status: "cancelled" };
    },
    async deleteSession() {
      return { ok: true };
    },
  };

  const q = createSessionQueue({ getClient: () => client, maxConcurrent: 4 });
  const drafts = [q.getSnapshot().activeSessionId, q.createDraft(), q.createDraft(), q.createDraft()];
  const tasks = drafts.map((sid, idx) => q.enqueue({ sessionId: sid, prompt: `任务-${idx + 1}` }));

  // 等待 4 个并发任务都进入运行态
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(q.getSnapshot().activeCount, 4);

  // 对会话 s-1 实时纠偏（steer），不影响其他会话
  const okSteer = await q.steerSession("s-1", "聚焦短视频渠道");
  assert.equal(okSteer, true);
  assert.deepEqual(steered, [{ runId: "run-s-1", text: "聚焦短视频渠道" }]);

  // 停止 s-2，仅 s-2 取消，其余 3 个会话继续正常完成
  const stopRes = await q.stopSession("s-2");
  assert.equal(stopRes.status, "cancelled");
  assert.deepEqual(cancelled, ["run-s-2"]);

  for (const sid of ["s-1", "s-3", "s-4"]) gates.get(sid).gate.resolve("ok");
  const results = await Promise.all(tasks.map((t) => t.done));
  assert.equal(results.filter((r) => r.status === "completed").length, 3);
  assert.equal(results.filter((r) => r.status === "cancelled").length, 1);

  const s1Msgs = q.getSnapshot().sessions["s-1"].messages;
  const s1Assistant = s1Msgs.find((m) => m.role === "assistant");
  assert.equal(s1Assistant.citations.length, 1);

  // 退出登录 resetAll 必须清空所有会话状态，不残留给下一用户
  q.resetAll();
  assert.equal(Object.keys(q.getSnapshot().sessions).length, 1);
  assert.equal(q.getSnapshot().activeCount, 0);
});

test("renderMarkdown supports tables, quotes, code blocks and escapes XSS", () => {
  const md = [
    "# 竞品对比",
    "",
    "| 指标 | 我方 | 竞品 |",
    "| --- | --- | --- |",
    "| 定价 | 99元 | 199元 |",
    "",
    "> 结论先行：价格更具优势",
    "",
    "<script>alert('xss')</script>",
    "",
    "```json\n{\"ok\": true}\n```",
  ].join("\n");
  const html = renderMarkdown(md);
  assert.match(html, /<table class="md-table">/);
  assert.match(html, /<blockquote class="md-quote">/);
  assert.match(html, /&lt;script&gt;alert/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /md-code-wrap/);
});

test("createCloudClient attaches Bearer header and parses NDJSON run stream", async () => {
  const originalFetch = globalThis.fetch;
  let capturedAuth = "";
  globalThis.fetch = async (_url, init) => {
    capturedAuth = init.headers.Authorization || "";
    const stream = new ReadableStream({
      start(controller) {
        const enc = new TextEncoder();
        controller.enqueue(enc.encode('{"type":"status","text":"检索情报中"}\n'));
        controller.enqueue(enc.encode('{"type":"text","text":"已完成分析"}\n'));
        controller.enqueue(enc.encode('{"type":"done","meta":{"citations":[]}}\n'));
        controller.close();
      },
    });
    return new Response(stream, {
      status: 200,
      headers: {
        "Content-Type": "application/x-ndjson",
        "X-Trout-Run-Id": "run-xyz",
        "X-Trout-Session-Id": "sess-xyz",
      },
    });
  };
  try {
    const client = createCloudClient({ baseUrl: "http://example.local", getToken: () => "tok-123" });
    const events = [];
    let seenRun = "";
    const sid = await client.chat({
      sessionId: "sess-xyz",
      prompt: "分析市场",
      onRun: (r) => { seenRun = r; },
      onEvent: (ev) => events.push(ev),
    });
    assert.equal(capturedAuth, "Bearer tok-123");
    assert.equal(seenRun, "run-xyz");
    assert.equal(sid, "sess-xyz");
    assert.equal(events.length, 3);
    assert.equal(events[1].text, "已完成分析");
  } finally {
    globalThis.fetch = originalFetch;
  }
});
