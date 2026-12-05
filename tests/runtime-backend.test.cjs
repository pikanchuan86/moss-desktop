const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { BackendRuntime } = require("../apps/desktop/electron/runtime-backend.cjs");
const { runCommand } = require("../apps/desktop/electron/runtime-process.cjs");

const turn = () => new Promise((resolve) => setImmediate(resolve));
async function until(predicate) {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (predicate()) return;
    await turn();
  }
  assert.fail("mock did not reach expected state");
}

function fakeChild(pid) {
  const child = new EventEmitter();
  child.pid = pid;
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.signals = [];
  child.exitCode = null;
  child.kill = (signal) => { child.signals.push(signal); return true; };
  child.exit = (code = 0, signal = null) => {
    child.exitCode = code;
    child.emit("exit", code, signal);
    child.emit("close", code, signal);
  };
  return child;
}

function setup(overrides = {}) {
  const calls = [];
  const requests = [];
  const kills = [];
  const states = [];
  let sequence = 0;
  const harness = { calls, requests, kills, states, autoExit: true };
  harness.runtime = new BackendRuntime({
    home: "/isolated/moss", cwd: "/packaged/chassis", soulPath: "/packaged/SOUL.md",
    allowedOrigins: "moss://app,http://127.0.0.1:5173",
    env: { PATH: "/bin", DEFAULT_PROVIDER: "preserve-me" },
    preparePython: async () => "/isolated/venv/bin/python",
    getToken: () => "private-installation-token",
    createInstanceId: () => `instance-${++sequence}`,
    readyTimeoutMs: 200, healthTimeoutMs: 200, requestTimeoutMs: 50,
    retryMs: 1, graceMs: 20, forceMs: 50,
    platform: "darwin",
    spawn(command, args, options) {
      const child = fakeChild(5000 + calls.length);
      calls.push({ command, args, options, child });
      child.kill = (signal) => {
        child.signals.push(signal);
        if (harness.autoExit) queueMicrotask(() => child.exit(0, signal));
        return true;
      };
      return child;
    },
    killGroup(pid, signal) {
      kills.push({ pid, signal });
      const call = calls.find((entry) => entry.child.pid === -pid);
      if (call) queueMicrotask(() => call.child.exit(null, signal));
    },
    httpGet(options, callback) {
      requests.push(options);
      const request = new EventEmitter();
      request.destroy = () => {};
      queueMicrotask(() => {
        const response = new EventEmitter();
        response.statusCode = harness.status || 200;
        response.setEncoding = () => {};
        response.destroy = () => {};
        callback(response);
        response.emit("data", JSON.stringify(harness.health || {
          product: "moss", instanceId: calls.at(-1).options.env.MOSS_INSTANCE_ID,
        }));
        response.emit("end");
      });
      return request;
    },
    onState: (state) => states.push(state),
    ...overrides,
  });
  harness.ready = (index = calls.length - 1, patch = {}) => {
    const call = calls[index];
    call.child.stdout.emit("data", Buffer.from(`MOSS_READY ${JSON.stringify({
      port: 42000 + index,
      instanceId: call.options.env.MOSS_INSTANCE_ID,
      ...patch,
    })}\n`));
  };
  harness.start = async () => {
    const pending = harness.runtime.start();
    await until(() => calls.length === 1);
    harness.ready();
    await pending;
  };
  return harness;
}

test("port 0 handshake and authenticated identity gate ready without finding other listeners", async () => {
  const h = setup();
  // An unrelated listener is deliberately outside the list of children we own.
  const otherListener = fakeChild(8791);
  const pending = h.runtime.start();
  await until(() => h.calls.length === 1);
  const call = h.calls[0];
  assert.equal(call.command, "/isolated/venv/bin/python");
  assert.deepEqual(call.args, ["app.py"]);
  assert.equal(call.options.env.MOSS_PORT, "0");
  assert.equal(call.options.env.MOSS_TOKEN, "private-installation-token");
  assert.equal(call.options.env.MOSS_HOME, "/isolated/moss");
  assert.equal(call.options.env.MOSS_ALLOWED_ORIGINS, "moss://app,http://127.0.0.1:5173");
  assert.equal(call.options.env.DEFAULT_PROVIDER, "preserve-me");
  assert.equal(call.options.detached, true);
  assert.equal(h.runtime.state.apiBase, "");
  assert.equal(h.requests.length, 0);
  call.child.stdout.emit("data", Buffer.from('MOSS_READY {"port":42000,'));
  assert.equal(h.requests.length, 0, "partial stdout lines cannot trigger HTTP");
  call.child.stdout.emit("data", Buffer.from('"instanceId":"instance-1"}\r\n'));
  await pending;
  assert.equal(h.requests[0].port, 42000);
  assert.equal(h.requests[0].headers.Authorization, "Bearer private-installation-token");
  assert.equal(h.runtime.state.apiBase, "http://127.0.0.1:42000");
  assert.equal(h.runtime.state.phase, "ready");
  await h.runtime.stop();
  assert.deepEqual(call.child.signals, ["SIGTERM"]);
  assert.deepEqual(h.kills, []);
  assert.deepEqual(otherListener.signals, []);
  assert.equal(h.calls.length, 1, "never invokes lsof/kill or another discovery executable");
});

for (const health of [
  { product: "other-service", instanceId: "instance-1" },
  { product: "moss", instanceId: "stale-instance" },
  { ok: true },
]) {
  test(`200 /health rejects wrong identity ${JSON.stringify(health)}`, async () => {
    const h = setup();
    h.health = health;
    const pending = h.runtime.start();
    await until(() => h.calls.length === 1);
    h.ready();
    await assert.rejects(pending, /身份不匹配/);
    assert.equal(h.runtime.state.apiBase, "");
    assert.equal(h.runtime.state.ok, false);
    assert.equal(h.runtime.state.phase, "error");
    assert.deepEqual(h.calls[0].child.signals, ["SIGTERM"]);
    assert.equal(h.states.some((state) => state.phase === "ready"), false);
  });
}

test("wrong MOSS_READY identity is rejected before making a health request", async () => {
  const h = setup();
  const pending = h.runtime.start();
  await until(() => h.calls.length === 1);
  h.ready(0, { instanceId: "unowned" });
  await assert.rejects(pending, /握手.*不匹配/);
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.calls[0].child.signals, ["SIGTERM"]);
});

test("concurrent restarts wait for every owned exit and stale exit cannot erase a new instance", async () => {
  const h = setup();
  await h.start();
  h.autoExit = false;
  const firstRestart = h.runtime.restart();
  const secondRestart = h.runtime.restart();
  await until(() => h.calls[0].child.signals.length === 1);
  assert.equal(h.calls.length, 1, "cannot spawn before old process exits");
  assert.equal(h.runtime.state.apiBase, "");
  h.calls[0].child.exit();
  await until(() => h.calls.length === 2);
  h.ready(1);
  await firstRestart;
  await until(() => h.calls[1].child.signals.length === 1);
  assert.equal(h.calls.length, 2);
  h.calls[1].child.exit();
  await until(() => h.calls.length === 3);
  h.ready(2);
  await secondRestart;
  h.calls[0].child.emit("exit", 9, "SIGKILL");
  await turn();
  assert.equal(h.runtime.state.instanceId, "instance-3");
  assert.equal(h.runtime.state.apiBase, "http://127.0.0.1:42002");
  assert.equal(h.runtime.current.owned.child, h.calls[2].child);
  h.autoExit = true;
  await h.runtime.stop();
  assert.deepEqual(h.kills, []);
});

test("shutdown escalates only its detached child group after the grace period", async () => {
  const h = setup({ graceMs: 5 });
  await h.start();
  h.autoExit = false;
  const pending = h.runtime.stop();
  await turn();
  assert.deepEqual(h.calls[0].child.signals, ["SIGTERM"]);
  assert.equal(h.kills.length, 0);
  await pending;
  assert.deepEqual(h.kills, [{ pid: -5000, signal: "SIGKILL" }]);
  assert.equal(h.runtime.current, null);
  assert.equal(h.runtime.state.phase, "stopped");
});

test("failed forced exit blocks restart rather than releasing ownership", async () => {
  const h = setup({ graceMs: 2, forceMs: 2, killGroup: () => {} });
  await h.start();
  h.autoExit = false;
  await assert.rejects(h.runtime.restart(), /未能退出/);
  assert.equal(h.calls.length, 1);
  assert.equal(h.runtime.current.owned.child, h.calls[0].child);
  assert.equal(h.runtime.state.apiBase, "");
  h.calls[0].child.exit();
  await h.runtime.stop();
});

test("quitting cancels startup while waiting for handshake and awaits owned exit", async () => {
  const h = setup();
  const starting = h.runtime.start();
  const rejection = assert.rejects(starting, /退出/);
  await until(() => h.calls.length === 1);
  await h.runtime.stop();
  await rejection;
  assert.deepEqual(h.calls[0].child.signals, ["SIGTERM"]);
  assert.equal(h.runtime.state.phase, "stopped");
  assert.equal(h.requests.length, 0);
  await assert.rejects(h.runtime.restart(), /退出/);
});

test("quitting aborts asynchronous environment preparation before spawning backend", async () => {
  let preparing = false;
  const h = setup({
    preparePython: (signal) => new Promise((_, reject) => {
      preparing = true;
      signal.addEventListener("abort", () => reject(signal.reason), { once: true });
    }),
  });
  const starting = h.runtime.start();
  const rejection = assert.rejects(starting, /退出/);
  await until(() => preparing);
  await h.runtime.stop();
  await rejection;
  assert.equal(h.calls.length, 0);
});

test("asynchronous bootstrap command stays responsive and only terminates its own group on timeout", async () => {
  const child = fakeChild(6000);
  const kills = [];
  let yielded = false;
  const pending = runCommand("python", ["-m", "pip"], { timeoutMs: 20 }, {
    spawn: () => child, platform: "darwin", graceMs: 2, forceMs: 20,
    killGroup: (pid, signal) => {
      kills.push({ pid, signal });
      queueMicrotask(() => child.exit(null, signal));
    },
  });
  const rejection = assert.rejects(pending, /超时/);
  await turn();
  yielded = true;
  assert.equal(child.signals.length, 0);
  await rejection;
  assert.equal(yielded, true);
  assert.deepEqual(child.signals, ["SIGTERM"]);
  assert.deepEqual(kills, [{ pid: -6000, signal: "SIGKILL" }]);
});

test("bootstrap waits for stdout to drain after exit", async () => {
  const child = fakeChild(6001);
  let settled = false;
  const pending = runCommand("python", ["-c", "print path"], { timeoutMs: 100 }, { spawn: () => child });
  pending.then(() => { settled = true; });
  child.emit("exit", 0, null);
  await turn();
  assert.equal(settled, false);
  child.stdout.emit("data", Buffer.from("/real/python\n"));
  child.emit("close", 0, null);
  assert.equal((await pending).stdout, "/real/python\n");
});

test("health authentication failure is terminal and never publishes ready", async () => {
  const h = setup();
  h.status = 401;
  const pending = h.runtime.start();
  await until(() => h.calls.length === 1);
  h.ready();
  await assert.rejects(pending, /认证失败/);
  assert.equal(h.requests.length, 1);
  assert.equal(h.runtime.state.ok, false);
  assert.equal(h.runtime.current, null);
});

test("missing newline on startup handshake times out and reclaims its own child", async () => {
  const h = setup({ readyTimeoutMs: 10 });
  const pending = h.runtime.start();
  const rejection = assert.rejects(pending, /握手超时/);
  await until(() => h.calls.length === 1);
  h.calls[0].child.stdout.emit("data", Buffer.from('MOSS_READY {"port":42000,"instanceId":"instance-1"}'));
  await rejection;
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.calls[0].child.signals, ["SIGTERM"]);
});

test("shutdown aborts an in-flight health request rather than allowing a late ready", async () => {
  let request;
  let requested = false;
  let destroyed = false;
  const h = setup({ httpGet(_options, _callback) {
    requested = true;
    request = new EventEmitter();
    request.destroy = () => { destroyed = true; };
    return request;
  } });
  const starting = h.runtime.start();
  const rejection = assert.rejects(starting, /退出/);
  await until(() => h.calls.length === 1);
  h.ready();
  await until(() => requested);
  await h.runtime.stop();
  await rejection;
  assert.equal(destroyed, true);
  request.emit("error", new Error("late socket error"));
  assert.equal(h.runtime.state.phase, "stopped");
  assert.equal(h.states.some((state) => state.phase === "ready"), false);
});

test("failed spawn is handled without ever signaling an unknown PID", async () => {
  const child = fakeChild(undefined);
  const kills = [];
  const pending = runCommand("missing-python", [], {}, {
    spawn: () => { queueMicrotask(() => child.emit("error", new Error("ENOENT"))); return child; },
    killGroup: (...args) => kills.push(args),
  });
  await assert.rejects(pending, /ENOENT/);
  assert.deepEqual(kills, []);
  assert.deepEqual(child.signals, []);
});
