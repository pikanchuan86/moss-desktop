const { app, BrowserWindow, shell, ipcMain, protocol, net, dialog, Tray, Menu, globalShortcut, Notification, nativeImage } = require("electron");
const path = require("node:path");
const fs = require("node:fs");
const crypto = require("node:crypto");
const { ensureInstallationToken } = require("./runtime-token.cjs");
const { runCommand, abortError } = require("./runtime-process.cjs");
const { BackendRuntime } = require("./runtime-backend.cjs");
const { uiLocation, isTrustedUrl, assertTrustedSender, isExternalHttpUrl, createProtocolHandler } = require("./runtime-security.cjs");

protocol.registerSchemesAsPrivileged([
  { scheme: "moss", privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true } },
]);

const isDev = !app.isPackaged;
const home = process.env.MOSS_HOME ? path.resolve(process.env.MOSS_HOME) : path.join(app.getPath("home"), ".moss");
if (process.env.MOSS_HOME) {
  const userData = path.join(home, "electron");
  fs.mkdirSync(userData, { recursive: true, mode: 0o700 });
  app.setPath("userData", userData);
}

const logFile = path.join(home, "logs", "chassis.log");
const repoRoot = () => (isDev ? path.resolve(__dirname, "../../..") : process.resourcesPath);
const chassisDir = () => path.join(repoRoot(), isDev ? "services/chassis" : "chassis");
const soulPath = () => path.join(repoRoot(), "assets/moss/SOUL.md");
const runtimeVenvPython = () => path.join(home, "venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");

let mainWindow = null;
let tray = null;
let chassisToken = "";
let runtime;
let isQuitting = false;
let mayQuit = false;
let quitTask = null;
const preparationProcesses = new Set();
let chassisState = { ok: false, phase: "idle", detail: "", python: "", apiBase: "", instanceId: "", logPath: logFile };

const safeText = (value) => (chassisToken ? String(value).split(chassisToken).join("[redacted]") : String(value));

function appendLog(line) {
  try {
    fs.mkdirSync(path.dirname(logFile), { recursive: true });
    fs.appendFileSync(logFile, `[${new Date().toISOString()}] ${safeText(line)}\n`, { encoding: "utf8", mode: 0o600 });
  } catch (_) { /* logging must not prevent cleanup */ }
}

function sendState(window, origin) {
  if (window && !window.isDestroyed() && isTrustedUrl(window.webContents.getURL(), origin)) {
    window.webContents.send("moss:chassis-state", chassisState);
  }
}

function ensureMossHome() {
  fs.mkdirSync(path.join(home, "logs"), { recursive: true });
  fs.mkdirSync(path.join(home, "data"), { recursive: true });
  chassisToken = ensureInstallationToken(home);
  const envExample = path.join(home, ".env");
  if (!fs.existsSync(envExample)) {
    fs.writeFileSync(
      envExample,
      "# 莫丝桌面 · 模型密钥(也可复用 ~/.hermes/.env)\n# STEP_KEY=\n# KIMI_API_KEY=\n# DEEPSEEK_KEY=\n# TAVILY_API_KEY=\n",
      { encoding: "utf8", mode: 0o600, flag: "wx" },
    );
  }
}

function runPreparation(command, args, options) {
  return runCommand(command, args, {
    ...options,
    onSpawn: (owned) => {
      preparationProcesses.add(owned);
      owned.completion.then(() => preparationProcesses.delete(owned));
    },
  });
}

const stopPreparationProcesses = () => Promise.all([...preparationProcesses].map((owned) => owned.stop()));

async function findBasePython(signal) {
  const userHome = app.getPath("home");
  const candidates = [
    process.env.MOSS_PYTHON,
    path.join(repoRoot(), ".venv/bin/python"),
    path.join(userHome, "数字员工/.venv/bin/python"),
    path.join(userHome, ".local/bin/python3.12"),
    path.join(userHome, ".local/bin/python3.11"),
    path.join(userHome, ".local/share/uv/python/cpython-3.12.13-macos-aarch64-none/bin/python3.12"),
    path.join(userHome, ".local/share/uv/python/cpython-3.11.15-macos-aarch64-none/bin/python3.11"),
    path.join(userHome, ".jianlian/chassis-venv/bin/python"),
    "/opt/homebrew/bin/python3.12", "/opt/homebrew/bin/python3.11",
    "/usr/local/bin/python3.12", "/usr/local/bin/python3.11",
    "python3.12", "python3.11", "python3",
  ].filter(Boolean);
  for (const bin of new Set(candidates)) {
    if (signal.aborted) throw abortError(signal);
    if (path.isAbsolute(bin) && !fs.existsSync(bin)) continue;
    try {
      const res = await runPreparation(bin, ["-c", "import sys; assert sys.version_info>=(3,10); print(sys.executable)"], { signal, timeoutMs: 5000 });
      if (res.code === 0) return res.stdout.trim() || bin;
    } catch (error) {
      if (signal.aborted || error.code === "MOSS_CHILD_STILL_RUNNING") throw error;
    }
  }
  throw new Error("本机未找到 Python 3.10+。请安装 python3.11 后重开莫丝。");
}

async function ensureRuntimeVenv(signal, setState) {
  await stopPreparationProcesses();
  if (signal.aborted) throw abortError(signal);
  ensureMossHome();
  const reqs = path.join(chassisDir(), "requirements.txt");
  if (!fs.existsSync(reqs)) throw new Error(`找不到依赖清单: ${reqs}`);
  const venvPy = runtimeVenvPython();
  const marker = path.join(home, "venv", ".reqs-hash");
  const want = crypto.createHash("sha256").update(fs.readFileSync(reqs)).digest("hex").slice(0, 16);
  let importsOk = false;
  if (fs.existsSync(venvPy)) {
    try {
      importsOk = (await runPreparation(venvPy, ["-c", "import fastapi,uvicorn,httpx"], { signal, timeoutMs: 10000 })).code === 0;
    } catch (error) {
      if (signal.aborted || error.code === "MOSS_CHILD_STILL_RUNNING") throw error;
    }
  }
  if (importsOk && fs.existsSync(marker) && fs.readFileSync(marker, "utf8").trim() === want) return venvPy;

  setState({ phase: "bootstrap", detail: "正在准备本机 Python 运行环境…", ok: false });
  appendLog("bootstrap runtime venv");
  const base = await findBasePython(signal);
  if (!fs.existsSync(venvPy)) {
    setState({ phase: "bootstrap", detail: "正在创建本机 Python 虚拟环境…" });
    const created = await runPreparation(base, ["-m", "venv", path.join(home, "venv")], { signal, timeoutMs: 60000, onOutput: appendLog });
    if (created.code !== 0) throw new Error(`创建 venv 失败，详见 ${logFile}`);
  }

  setState({ phase: "bootstrap", detail: "安装底盘依赖（首次可能需一两分钟）…" });
  const pip = await runPreparation(venvPy, ["-m", "pip", "install", "-U", "pip", "-r", reqs], {
    signal, timeoutMs: 300000, env: { ...process.env, PIP_DISABLE_PIP_VERSION_CHECK: "1" }, onOutput: appendLog,
  });
  appendLog(`pip status=${pip.code}`);
  if (pip.code !== 0) throw new Error(`安装依赖失败，详见 ${logFile}`);
  fs.writeFileSync(marker, want, "utf8");
  return venvPy;
}

function showMainWindow(ui) {
  if (!mainWindow || mainWindow.isDestroyed()) {
    if (!isQuitting) createWindow(ui);
    return;
  }
  if (mainWindow.isMinimized?.()) mainWindow.restore?.();
  mainWindow.show?.();
  mainWindow.focus?.();
}

function toggleMainWindow(ui) {
  if (mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible?.() && mainWindow.isFocused?.()) {
    mainWindow.hide?.();
  } else {
    showMainWindow(ui);
  }
}

function setupTrayAndShortcuts(ui) {
  try {
    if (Tray && Menu && nativeImage && !tray) {
      const iconPath = path.join(repoRoot(), "assets/moss/icon-1024.png");
      const img = fs.existsSync?.(iconPath) ? nativeImage.createFromPath(iconPath).resize({ width: 16, height: 16 }) : nativeImage.createEmpty();
      tray = new Tray(img);
      tray.setTitle?.("MOSS");
      tray.setToolTip?.("莫丝 · 桌面数字员工 (⌘⇧M)");
      tray.setContextMenu(Menu.buildFromTemplate([
        { label: "打开 / 隐藏莫丝 (⌘⇧M)", click: () => toggleMainWindow(ui) },
        { label: "重启底盘", click: () => { void runtime.restart().catch((e) => appendLog(`tray restart failed: ${e.message}`)); } },
        { type: "separator" },
        { label: "退出莫丝", click: () => app.quit() },
      ]));
      tray.on?.("click", () => toggleMainWindow(ui));
    }
  } catch (e) { appendLog(`tray setup skipped: ${e.message}`); }
  try {
    globalShortcut?.register?.("CommandOrControl+Shift+M", () => toggleMainWindow(ui));
  } catch (e) { appendLog(`shortcut register skipped: ${e.message}`); }
}

function createWindow(ui) {
  const window = new BrowserWindow({
    width: 1320, height: 840, minWidth: 940, minHeight: 600,
    titleBarStyle: "hiddenInset", trafficLightPosition: { x: 16, y: 16 }, backgroundColor: "#ffffff", show: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true, webviewTag: false,
    },
  });
  mainWindow = window;
  const openExternal = (url) => {
    if (isExternalHttpUrl(url)) shell.openExternal(url).catch((e) => appendLog(`open link failed: ${e.message}`));
  };
  const wc = window.webContents;
  wc.setWindowOpenHandler(({ url }) => { if (!isTrustedUrl(url, ui.origin)) openExternal(url); return { action: "deny" }; });
  wc.on("will-navigate", (e, url) => { if (!isTrustedUrl(url, ui.origin)) { e.preventDefault(); openExternal(url); } });
  wc.on("will-frame-navigate", (e) => { if (!e.isMainFrame && !isTrustedUrl(e.url, ui.origin)) e.preventDefault(); });
  wc.on("will-redirect", (e, url) => { if (!isTrustedUrl(url, ui.origin)) e.preventDefault(); });
  wc.on("will-attach-webview", (e) => e.preventDefault());
  wc.on("did-finish-load", () => sendState(window, ui.origin));
  window.on("closed", () => { if (mainWindow === window) mainWindow = null; });
  window.loadURL(ui.url).catch((e) => appendLog(`UI load failed: ${e.message}`));
  return window;
}

function runApp() {
  const ui = uiLocation(isDev, process.env.MOSS_UI_URL);
  const allowedOrigins = [...new Set(isDev ? ["moss://app", ui.origin] : ["moss://app"])].join(",");
  runtime = new BackendRuntime({
    home, cwd: chassisDir(), soulPath: soulPath(), allowedOrigins,
    preparePython: ensureRuntimeVenv,
    getToken: () => chassisToken,
    log: appendLog,
    onState: (state) => {
      chassisState = { ...state, detail: safeText(state.detail), logPath: logFile };
      sendState(mainWindow, ui.origin);
    },
  });

  const trusted = (handler) => async (event, ...args) => { assertTrustedSender(event, mainWindow, ui.origin); return handler(...args); };
  ipcMain.handle("moss:config", trusted(() => ({
    port: chassisState.apiBase ? Number(new URL(chassisState.apiBase).port) : null,
    token: chassisToken, apiBase: chassisState.apiBase, instanceId: chassisState.instanceId,
    appVersion: app.getVersion(), mossHome: home, chassis: chassisState,
  })));
  ipcMain.handle("moss:chassis-state", trusted(() => chassisState));
  ipcMain.handle("moss:restart-chassis", trusted(async () => {
    try { await runtime.restart(); return { ok: true, chassis: chassisState }; }
    catch (error) { return { ok: false, error: safeText(error.message || error), chassis: chassisState }; }
  }));
  ipcMain.handle("moss:pick-directory", trusted(async () => {
    if (!dialog?.showOpenDialog) return "";
    const res = await dialog.showOpenDialog(mainWindow, { properties: ["openDirectory", "createDirectory"] });
    return res.canceled ? "" : (res.filePaths?.[0] || "");
  }));
  ipcMain.handle("moss:notify", trusted(({ title = "莫丝", body = "" } = {}) => {
    if (!Notification?.isSupported?.()) return false;
    const note = new Notification({ title: String(title).slice(0, 80), body: String(body).slice(0, 200) });
    note.on?.("click", () => showMainWindow(ui));
    note.show();
    return true;
  }));

  app.on("second-instance", () => showMainWindow(ui));
  app.whenReady().then(() => {
    protocol.handle("moss", createProtocolHandler(path.join(__dirname, "../dist"), net.fetch.bind(net)));
    createWindow(ui);
    setupTrayAndShortcuts(ui);
    void runtime.start().catch((e) => appendLog(`start failed: ${e.message || e}`));
    app.on("activate", () => { if (!isQuitting && BrowserWindow.getAllWindows().length === 0) createWindow(ui); });
  }).catch((e) => { appendLog(`application startup failed: ${e.message || e}`); app.quit(); });

  app.on("window-all-closed", () => { if (process.platform !== "darwin") app.quit(); });
  app.on("before-quit", (event) => {
    if (mayQuit) return;
    event.preventDefault();
    if (quitTask) return;
    isQuitting = true;
    try { globalShortcut?.unregisterAll?.(); } catch (_) {}
    quitTask = runtime.stop().then(stopPreparationProcesses).then(() => {
      mayQuit = true;
      app.quit();
    }).catch((error) => {
      appendLog(`shutdown failed: ${error.message || error}`);
      chassisState = { ...chassisState, ok: false, phase: "error", detail: safeText(error.message), apiBase: "" };
      sendState(mainWindow, ui.origin);
      quitTask = null;
    });
  });
}

if (app.requestSingleInstanceLock()) runApp();
else app.quit();
