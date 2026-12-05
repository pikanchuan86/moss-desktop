const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {
  appOrigin, uiLocation, isTrustedUrl, assertTrustedSender, createProtocolHandler,
} = require("../apps/desktop/electron/runtime-security.cjs");

const helperPath = path.resolve(__dirname, "../apps/desktop/electron");

test("UI origins use moss for packaged builds and an exact loopback development origin", () => {
  assert.deepEqual(uiLocation(false, "http://other-host"), { url: "moss://app/", origin: "moss://app" });
  assert.equal(uiLocation(true).origin, "http://127.0.0.1:5173");
  assert.equal(uiLocation(true, "http://127.0.0.1:5198/screen").origin, "http://127.0.0.1:5198");
  for (const url of ["file:///tmp/index.html", "data:text/html,hello", "https://example.com", "http://user:secret@127.0.0.1:5173"]) {
    assert.throws(() => uiLocation(true, url));
  }
  for (const url of ["file:///app/index.html", "null", "moss://evil/", "moss://app:99/", "moss://app.evil/", "moss://user@app/"]) {
    assert.equal(isTrustedUrl(url, "moss://app"), false);
  }
  assert.equal(appOrigin("moss://app/assets/main.js"), "moss://app");
  assert.equal(isTrustedUrl("http://127.0.0.1:51730/", "http://127.0.0.1:5173"), false);
});

test("IPC requires this window, its main frame and its exact origin", () => {
  const mainFrame = { url: "moss://app/" };
  const contents = { mainFrame };
  const window = { webContents: contents, isDestroyed: () => false };
  const event = { sender: contents, senderFrame: mainFrame };
  assert.doesNotThrow(() => assertTrustedSender(event, window, "moss://app"));
  assert.throws(() => assertTrustedSender({ ...event, sender: {} }, window, "moss://app"));
  assert.throws(() => assertTrustedSender({ ...event, senderFrame: { url: "moss://app/" } }, window, "moss://app"));
  for (const url of ["file:///app/index.html", "null", "moss://app.evil/", "http://127.0.0.1:5173"]) {
    mainFrame.url = url;
    assert.throws(() => assertTrustedSender(event, window, "moss://app"));
  }
});

test("protocol fetches only real packaged dist files and rejects traversal, symlinks and unsafe methods", async () => {
  const fetches = [];
  const files = new Set(["/package/dist/index.html", "/package/dist/assets/main.js"]);
  const fileSystem = {
    async realpath(file) {
      if (file === "/package/dist/leak") return "/private/token";
      if (file === "/package/dist" || files.has(file)) return file;
      throw new Error("ENOENT");
    },
    async stat(file) { return { isFile: () => files.has(file) }; },
  };
  const handler = createProtocolHandler("/package/dist", async (url, options) => {
    fetches.push({ url, options });
    return new Response("asset", { status: 200 });
  }, fileSystem);
  assert.equal((await handler({ url: "moss://app/", method: "GET" })).status, 200);
  assert.equal(fetches[0].url, "file:///package/dist/index.html");
  assert.equal((await handler({ url: "moss://app/assets/main.js?v=1", method: "HEAD" })).status, 200);
  for (const url of [
    "moss://app/../token", "moss://app/%2e%2e/token", "moss://app/%2e%2e%2ftoken",
    "moss://app/..%5ctoken", "moss://app/%00secret", "moss://app/%E0%A4%A", "moss://app/leak",
    "moss://evil/index.html", "file:///private/token", "moss://app/missing", "moss://app/assets/",
  ]) {
    assert.equal((await handler({ url, method: "GET" })).status, 404, url);
  }
  assert.equal((await handler({ url: "moss://app/", method: "POST" })).status, 405);
  assert.equal(fetches.length, 2, "invalid routes must not reach net.fetch");
});

function mockedMain({ ownsLock = true, isPackaged = true, uiUrl } = {}) {
  const events = [];
  const windows = [];
  const handlers = new Map();
  const schemes = [];
  let runtime;
  const app = new EventEmitter();
  app.isPackaged = isPackaged;
  app.getPath = () => "/mock-user";
  app.setPath = (name, value) => events.push(["setPath", name, value]);
  app.requestSingleInstanceLock = () => ownsLock;
  app.getVersion = () => "9.8.7";
  app.isReady = () => true;
  app.whenReady = () => Promise.resolve();
  app.quitCalls = 0;
  app.quit = () => { app.quitCalls++; };
  class Window extends EventEmitter {
    constructor(options) {
      super();
      this.options = options;
      this.url = "";
      this.webContents = new EventEmitter();
      this.webContents.mainFrame = { url: "" };
      this.webContents.getURL = () => this.url;
      this.webContents.send = (...args) => events.push(["send", ...args]);
      this.webContents.setWindowOpenHandler = (handler) => { this.openHandler = handler; };
      windows.push(this);
      events.push(["window"]);
    }
    isDestroyed() { return false; }
    loadURL(url) { this.url = url; this.webContents.mainFrame.url = url; return Promise.resolve(); }
    static getAllWindows() { return windows; }
  }
  class Runtime {
    constructor(options) { this.options = options; runtime = this; }
    start() { events.push(["start"]); return Promise.resolve(); }
    restart() { events.push(["restart"]); return Promise.resolve(); }
    stop() { events.push(["stop"]); return new Promise((resolve) => { this.finishStop = resolve; }); }
  }
  const fakeFs = {
    mkdirSync: (...args) => events.push(["mkdir", ...args]),
    appendFileSync: () => {},
  };
  const electron = {
    app, BrowserWindow: Window,
    ipcMain: { handle: (name, callback) => handlers.set(name, callback) },
    shell: { openExternal: (url) => { events.push(["external", url]); return Promise.resolve(); } },
    protocol: {
      registerSchemesAsPrivileged: (value) => schemes.push(...value),
      handle: (scheme, handler) => events.push(["protocol", scheme, handler]),
    },
    net: { fetch: async () => new Response("asset") },
  };
  const context = {
    require(name) {
      if (name === "electron") return electron;
      if (name === "node:fs") return fakeFs;
      if (name === "./runtime-backend.cjs") return { BackendRuntime: Runtime };
      if (name === "./runtime-token.cjs") return { ensureInstallationToken: () => { throw new Error("must not read real token"); } };
      if (name.startsWith("./")) return require(path.join(helperPath, name));
      return require(name);
    },
    process: { env: { MOSS_HOME: "/mock-isolated-moss", ...(uiUrl ? { MOSS_UI_URL: uiUrl } : {}) }, platform: "darwin", resourcesPath: "/package/resources" },
    __dirname: helperPath,
    URL, Promise,
  };
  vm.runInNewContext(fs.readFileSync(path.join(helperPath, "main.cjs"), "utf8"), context);
  return { app, events, windows, handlers, schemes, get runtime() { return runtime; } };
}

test("main owns a single lock, shows the window before runtime start and publishes version/config", async () => {
  const h = mockedMain();
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(h.events.findIndex(([name]) => name === "window") < h.events.findIndex(([name]) => name === "start"));
  assert.equal(h.windows[0].url, "moss://app/");
  assert.equal(h.windows[0].options.webPreferences.sandbox, true);
  assert.equal(h.schemes[0].privileges.standard, true);
  assert.equal(h.schemes[0].privileges.secure, true);
  assert.equal(h.schemes[0].privileges.supportFetchAPI, true);
  const contents = h.windows[0].webContents;
  const event = { sender: contents, senderFrame: contents.mainFrame };
  let config = await h.handlers.get("moss:config")(event);
  assert.equal(config.apiBase, "");
  assert.equal(config.appVersion, "9.8.7");
  assert.equal(config.mossHome, "/mock-isolated-moss");
  h.runtime.options.onState({ ok: true, phase: "ready", apiBase: "http://127.0.0.1:45678", instanceId: "the-instance" });
  config = await h.handlers.get("moss:config")(event);
  assert.equal(config.apiBase, "http://127.0.0.1:45678");
  assert.equal(config.port, 45678);
  assert.equal(config.instanceId, "the-instance");
  assert.equal(h.events.filter(([name]) => name === "send").at(-1)[1], "moss:chassis-state");
  for (const handler of h.handlers.values()) {
    await assert.rejects(handler({ sender: {}, senderFrame: { url: "moss://app/" } }), /IPC/);
  }
  let prevented = false;
  h.app.emit("before-quit", { preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(h.app.quitCalls, 0, "quit must await backend cleanup");
  h.app.emit("before-quit", { preventDefault() {} });
  assert.equal(h.events.filter(([name]) => name === "stop").length, 1);
  h.runtime.finishStop();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.app.quitCalls, 1);
  let preventedAfterStop = false;
  h.app.emit("before-quit", { preventDefault() { preventedAfterStop = true; } });
  assert.equal(preventedAfterStop, false);
});

test("secondary instance exits without runtime or token initialization", async () => {
  const h = mockedMain({ ownsLock: false });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.app.quitCalls, 1);
  assert.equal(h.windows.length, 0);
  assert.equal(h.runtime, undefined);
  assert.equal(h.handlers.size, 0);
});

test("development override sets the exact allowed origin and blocks file/external renderer navigation", async () => {
  const h = mockedMain({ isPackaged: false, uiUrl: "http://127.0.0.1:5198/" });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.runtime.options.allowedOrigins, "moss://app,http://127.0.0.1:5198");
  const window = h.windows[0];
  assert.equal(window.url, "http://127.0.0.1:5198/");
  for (const url of ["file:///tmp/leak", "javascript:alert(1)", "http://127.0.0.1:5199/"]) {
    let prevented = false;
    window.webContents.emit("will-navigate", { preventDefault() { prevented = true; } }, url);
    assert.equal(prevented, true);
  }
  assert.equal(h.events.some(([name, url]) => name === "external" && url.startsWith("file:")), false);
  assert.equal(window.openHandler({ url: "javascript:alert(1)" }).action, "deny");
  let redirected = false;
  window.webContents.emit("will-redirect", { preventDefault() { redirected = true; } }, "https://attacker.invalid");
  assert.equal(redirected, true);
  let subframePrevented = false;
  window.webContents.emit("will-frame-navigate", {
    url: "file:///tmp/other-page", isMainFrame: false,
    preventDefault() { subframePrevented = true; },
  });
  assert.equal(subframePrevented, true);
});

test("preload exposes only named calls to the main frame and unsubscribes without leaking IPC events", () => {
  const source = fs.readFileSync(path.join(helperPath, "preload.cjs"), "utf8");
  const renderer = new EventEmitter();
  const invokes = [];
  renderer.invoke = (channel) => { invokes.push(channel); return Promise.resolve(); };
  let bridge;
  const requireElectron = () => ({ contextBridge: { exposeInMainWorld: (_name, value) => { bridge = value; } }, ipcRenderer: renderer });
  vm.runInNewContext(source, { require: requireElectron, process: { isMainFrame: false } });
  assert.equal(bridge, undefined);
  vm.runInNewContext(source, { require: requireElectron, process: { isMainFrame: true } });
  bridge.getConfig();
  assert.deepEqual(invokes, ["moss:config"]);
  let received;
  const unsubscribe = bridge.onChassisState((...args) => { received = args; });
  const state = { phase: "ready" };
  renderer.emit("moss:chassis-state", { privileged: "event" }, state);
  assert.deepEqual(received, [state]);
  unsubscribe();
  assert.equal(renderer.listenerCount("moss:chassis-state"), 0);
});
