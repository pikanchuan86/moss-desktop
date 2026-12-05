import test from "node:test";
import assert from "node:assert/strict";
import { createClient, loadConfig } from "../src/lib/api.js";

const config = { apiBase: "http://127.0.0.1:54321", token: "fixture-temporary-token" };
const jsonResponse = (data, status = 200) => new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });

const mockedWindows = new WeakSet();
function mockWindow(t, environment) {
  if (!mockedWindows.has(t)) {
    mockedWindows.add(t);
    const previous = Object.getOwnPropertyDescriptor(globalThis, "window");
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, "window", previous);
      else delete globalThis.window;
    });
  }
  Object.defineProperty(globalThis, "window", { configurable: true, writable: true, value: environment });
}

function browser(hash = "", saved) {
  const storage = new Map(saved ? [["moss.dev.config", JSON.stringify(saved)]] : []);
  const replacements = [];
  const environment = {
    location: { hash, pathname: "/", search: "?dev=1" },
    history: { replaceState(_state, _title, value) { replacements.push(value); environment.location.hash = value.includes("#") ? value.slice(value.indexOf("#")) : ""; } },
    sessionStorage: { getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    localStorage: { getItem() { throw new Error("token must not use localStorage"); }, setItem() { throw new Error("token must not use localStorage"); } },
  };
  return { environment, storage, replacements };
}

test("浏览器无默认端口或固定 token；不读取长期 localStorage", async (t) => {
  const env = browser();
  t.mock.method(globalThis, "fetch", () => { throw new Error("must not connect"); });
  mockWindow(t,env.environment);
  const result = await loadConfig();
  assert.equal(result.apiBase, "");
  assert.equal(result.token, "");
  assert.throws(() => createClient(result), /尚未就绪/);
});

test("fragment 临时配置验证本机 origin、清理 URL 且在本标签复用", async (t) => {
  const fragment = `#mossApi=${encodeURIComponent(config.apiBase)}&mossToken=${encodeURIComponent(config.token)}&tab=chat`;
  const env = browser(fragment);
  mockWindow(t,env.environment);
  const first = await loadConfig();
  assert.equal(first.apiBase, config.apiBase);
  assert.equal(first.token, config.token);
  assert.deepEqual(env.replacements, ["/?dev=1#tab=chat"]);
  const second = await loadConfig();
  assert.equal(second.token, config.token);
  assert.equal(env.storage.size, 1);
  const reload = browser("", JSON.parse(env.storage.get("moss.dev.config")));
  mockWindow(t,reload.environment);
  assert.equal((await loadConfig()).apiBase, config.apiBase);
});

test("拒绝远端、伪 localhost、带路径或凭证的临时 API 地址并清掉 token fragment", async (t) => {
  for (const address of ["https://example.com", "http://localhost.evil.test", "http://127.0.0.1.evil.test", "file:///tmp/api", "http://user:pass@localhost:1234", "http://localhost:1234/api", "http://localhost:1234/?api=x"]) {
    const env = browser(`#mossApi=${encodeURIComponent(address)}&mossToken=fixture-secret`);
    mockWindow(t,env.environment);
    await assert.rejects(loadConfig(), /本机/);
    assert.equal(env.storage.size, 0);
    assert.equal(env.replacements[0], "/?dev=1");
    assert.throws(() => createClient({ apiBase: address, token: "fake" }), /本机/);
  }
});

test("Electron 初期配置可为空，ready 后 getConfig 返回动态端口且优先于 fragment", async (t) => {
  let current = { apiBase: "", token: "", chassis: { phase: "starting" } };
  const env = browser("#mossApi=https%3A%2F%2Fevil.test&mossToken=wrong");
  env.environment.moss = { getConfig: async () => current };
  mockWindow(t,env.environment);
  assert.equal((await loadConfig()).apiBase, "");
  current = { ...config, appVersion: "fixture" };
  assert.deepEqual(await loadConfig(), current);
  assert.deepEqual(env.replacements, []);
});

test("所有 JSON 请求使用配置 token，包括 health/cancel/approval；会话和运行 ID 转义", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push({ url, ...options });
    return jsonResponse({ ok: true, status: "cancelled" });
  });
  const api = createClient(config);
  await api.health();
  await api.listSessions();
  await api.createSession("fixture session");
  await api.getSession("session/a");
  await api.deleteSession("session/a");
  await api.getRun("run/a");
  await api.cancelRun("run/a");
  await api.resolveApproval("run/a", "approval/b", false);
  assert.ok(calls.every((call) => call.headers.Authorization === `Bearer ${config.token}`));
  assert.equal(calls[0].url, `${config.apiBase}/health`);
  assert.equal(calls[3].url, `${config.apiBase}/sessions/session%2Fa`);
  assert.equal(calls[6].url, `${config.apiBase}/runs/run%2Fa/cancel`);
  assert.equal(calls[6].method, "POST");
  assert.equal(calls[7].url, `${config.apiBase}/runs/run%2Fa/approvals/approval%2Fb`);
  assert.deepEqual(JSON.parse(calls[7].body), { approved: false });
});

test("chat 在等待读取前报告 header runId，保留默认 provider 与 requestId", async (t) => {
  let stream;
  let sent;
  t.mock.method(globalThis, "fetch", async (_url, options) => {
    sent = options;
    return new Response(new ReadableStream({ start(controller) { stream = controller; } }), {
      headers: { "X-Moss-Run-Id": "run-header", "X-Moss-Session-Id": "A" },
    });
  });
  const api = createClient(config);
  const runs = [];
  const events = [];
  const done = api.chat({ sessionId: "A", prompt: "test", requestId: "request-1", onRun: (...args) => runs.push(args), onEvent: (...args) => events.push(args) });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(runs, [["run-header", "A"]]);
  assert.deepEqual(events, []);
  const body = JSON.parse(sent.body);
  assert.equal(body.model.provider, "default");
  assert.equal(body.metadata.requestId, "request-1");
  assert.equal(sent.headers.Authorization, `Bearer ${config.token}`);
  stream.enqueue(new TextEncoder().encode('{"type":"run","meta":{"runId":"run-header"}}\n{"type":"text","text":"好"}'));
  stream.close();
  assert.equal(await done, "A");
  assert.equal(runs.length, 1);
  assert.equal(events[1][0].text, "好");
});

test("分块 UTF-8/NDJSON 和末行无换行正常，run 事件可补没有暴露的 header", async (t) => {
  const bytes = new TextEncoder().encode('{"type":"run","meta":{"runId":"event-run"}}\n\n{"type":"thinking","text":"思考"}\n{"type":"text","text":"答案"}');
  t.mock.method(globalThis, "fetch", async () => new Response(new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  })));
  const runs = [];
  const events = [];
  await createClient(config).chat({ sessionId: "A", prompt: "x", onRun: (id) => runs.push(id), onEvent: (event) => events.push(event) });
  assert.deepEqual(runs, ["event-run"]);
  assert.deepEqual(events.map((e) => e.type), ["run", "thinking", "text"]);
  assert.equal(events.at(-1).text, "答案");
});

test("JSON HTTP 错误、流损坏和回调异常必须向调度器报错，且释放 reader", async (t) => {
  t.mock.method(globalThis, "fetch", async () => new Response("unauthorized", { status: 401 }));
  const api = createClient(config);
  await assert.rejects(api.health(), /unauthorized/);
  await assert.rejects(api.chat({ sessionId: "A", prompt: "test" }), /unauthorized/);
  let cancelled = 0;
  t.mock.method(globalThis, "fetch", async () => new Response(new ReadableStream({
    start(controller) { controller.enqueue(new TextEncoder().encode("not-json\n")); },
    cancel() { cancelled += 1; },
  })));
  await assert.rejects(api.chat({ sessionId: "A", prompt: "test" }), SyntaxError);
  assert.equal(cancelled, 1);
  t.mock.method(globalThis, "fetch", async () => new Response('{"type":"status","text":"hi"}\n'));
  await assert.rejects(api.chat({ sessionId: "A", prompt: "test", onEvent: () => { throw new Error("callback failed"); } }), /callback failed/);
});
