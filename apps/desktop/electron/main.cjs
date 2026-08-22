const { app, BrowserWindow, shell, ipcMain } = require("electron");
const path = require("path");
const fs = require("fs");
const { spawn, spawnSync } = require("child_process");
const http = require("http");
const crypto = require("crypto");

const isDev = !app.isPackaged;
let mainWindow = null;
let chassisProc = null;
let chassisPort = 8791;
let chassisToken = "moss-desktop-dev";
let chassisState = {
  ok: false,
  phase: "idle",
  detail: "",
  python: "",
  logPath: "",
};
let isQuitting = false;

function mossHome() {
  return path.join(app.getPath("home"), ".moss");
}

function logPath() {
  return path.join(mossHome(), "logs", "chassis.log");
}

function appendLog(line) {
  try {
    const p = logPath();
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.appendFileSync(p, `[${new Date().toISOString()}] ${line}\n`, "utf8");
  } catch (_) {
    /* ignore */
  }
}

function setState(patch) {
  chassisState = { ...chassisState, ...patch, logPath: logPath() };
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("moss:chassis-state", chassisState);
  }
}

function ensureMossHome() {
  const home = mossHome();
  fs.mkdirSync(path.join(home, "logs"), { recursive: true });
  fs.mkdirSync(path.join(home, "data"), { recursive: true });
  const tokenPath = path.join(home, "token");
  if (fs.existsSync(tokenPath)) {
    chassisToken = fs.readFileSync(tokenPath, "utf8").trim() || chassisToken;
  } else {
    fs.writeFileSync(tokenPath, chassisToken, "utf8");
  }
  const envExample = path.join(home, ".env");
  if (!fs.existsSync(envExample)) {
    fs.writeFileSync(
      envExample,
      [
        "# 莫丝桌面 · 模型密钥(也可复用 ~/.hermes/.env)",
        "# STEP_KEY=",
        "# KIMI_API_KEY=",
        "# DEEPSEEK_KEY=",
        "# TAVILY_API_KEY=",
        "",
      ].join("\n"),
      "utf8"
    );
  }
  return home;
}

function repoRoot() {
  if (isDev) {
    return path.resolve(__dirname, "../../..");
  }
  return process.resourcesPath;
}

function chassisDir() {
  if (isDev) {
    return path.join(repoRoot(), "services/chassis");
  }
  return path.join(process.resourcesPath, "chassis");
}

function soulPath() {
  if (isDev) {
    return path.join(repoRoot(), "assets/moss/SOUL.md");
  }
  return path.join(process.resourcesPath, "assets/moss/SOUL.md");
}

function runtimeVenvPython() {
  return path.join(mossHome(), "venv", "bin", "python");
}

function findBasePython() {
  const home = app.getPath("home");
  const candidates = [
    process.env.MOSS_PYTHON,
    path.join(repoRoot(), ".venv/bin/python"),
    path.join(home, "数字员工/.venv/bin/python"),
    path.join(home, ".local/bin/python3.12"),
    path.join(home, ".local/bin/python3.11"),
    path.join(home, ".local/share/uv/python/cpython-3.12.13-macos-aarch64-none/bin/python3.12"),
    path.join(home, ".local/share/uv/python/cpython-3.11.15-macos-aarch64-none/bin/python3.11"),
    path.join(home, ".jianlian/chassis-venv/bin/python"),
    "/opt/homebrew/bin/python3.12",
    "/opt/homebrew/bin/python3.11",
    "/usr/local/bin/python3.12",
    "/usr/local/bin/python3.11",
    "python3.12",
    "python3.11",
    "python3",
  ].filter(Boolean);

  for (const bin of candidates) {
    try {
      const result = spawnSync(
        bin,
        ["-c", "import sys; assert sys.version_info>=(3,10); print(sys.executable)"],
        { encoding: "utf8" }
      );
      if (result.status === 0) {
        const exe = (result.stdout || "").trim() || bin;
        return exe;
      }
    } catch (_) {
      /* continue */
    }
  }
  return null;
}

function hashFile(filePath) {
  const data = fs.readFileSync(filePath);
  return crypto.createHash("sha256").update(data).digest("hex").slice(0, 16);
}

function ensureRuntimeVenv() {
  const reqs = path.join(chassisDir(), "requirements.txt");
  if (!fs.existsSync(reqs)) {
    throw new Error(`找不到依赖清单: ${reqs}`);
  }
  const venvPy = runtimeVenvPython();
  const marker = path.join(mossHome(), "venv", ".reqs-hash");
  const want = hashFile(reqs);
  const fastapiOk =
    fs.existsSync(venvPy) &&
    spawnSync(venvPy, ["-c", "import fastapi,uvicorn,httpx"], { encoding: "utf8" }).status === 0;
  const sameReqs = fs.existsSync(marker) && fs.readFileSync(marker, "utf8").trim() === want;

  if (fastapiOk && sameReqs) {
    return venvPy;
  }

  setState({ phase: "bootstrap", detail: "正在准备本机 Python 运行环境…", ok: false });
  appendLog("bootstrap runtime venv");

  const base = findBasePython();
  if (!base) {
    throw new Error("本机未找到 Python 3.10+。请安装 python3.11 后重开莫丝。");
  }
  appendLog(`base python: ${base}`);

  const venvDir = path.join(mossHome(), "venv");
  if (!fs.existsSync(venvPy)) {
    setState({ phase: "bootstrap", detail: "创建 ~/.moss/venv …" });
    const created = spawnSync(base, ["-m", "venv", venvDir], { encoding: "utf8" });
    if (created.status !== 0) {
      throw new Error(`创建 venv 失败: ${(created.stderr || created.stdout || "").slice(0, 400)}`);
    }
  }

  setState({ phase: "bootstrap", detail: "安装底盘依赖（首次可能需一两分钟）…" });
  const pip = spawnSync(
    venvPy,
    ["-m", "pip", "install", "-U", "pip", "-r", reqs],
    {
      encoding: "utf8",
      env: { ...process.env, PIP_DISABLE_PIP_VERSION_CHECK: "1" },
      timeout: 300000,
    }
  );
  appendLog(`pip status=${pip.status}`);
  if (pip.stdout) appendLog(pip.stdout.slice(-2000));
  if (pip.stderr) appendLog(pip.stderr.slice(-2000));
  if (pip.status !== 0) {
    throw new Error(`安装依赖失败，详见 ${logPath()}`);
  }
  fs.writeFileSync(marker, want, "utf8");
  return venvPy;
}

function waitHealth(port, token, tries = 80) {
  return new Promise((resolve, reject) => {
    let left = tries;
    const tick = () => {
      const req = http.get(
        {
          host: "127.0.0.1",
          port,
          path: "/health",
          headers: { Authorization: `Bearer ${token}` },
          timeout: 1000,
        },
        (res) => {
          res.resume();
          if (res.statusCode === 200) resolve();
          else retry();
        }
      );
      req.on("error", retry);
      req.on("timeout", () => {
        req.destroy();
        retry();
      });
    };
    const retry = () => {
      left -= 1;
      if (left <= 0) reject(new Error("底盘健康检查超时"));
      else setTimeout(tick, 250);
    };
    tick();
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function stopChassis() {
  if (chassisProc) {
    try {
      chassisProc.kill("SIGTERM");
    } catch (_) {
      /* ignore */
    }
    chassisProc = null;
  }
}

/** 清掉占用端口的残留底盘,避免「健康检查命中旧进程、新进程绑口失败」的假在线。 */
function freeChassisPort(port) {
  try {
    const listed = spawnSync("lsof", ["-tiTCP:" + port, "-sTCP:LISTEN"], {
      encoding: "utf8",
    });
    const pids = String(listed.stdout || "")
      .split(/\s+/)
      .map((s) => s.trim())
      .filter(Boolean)
      .map((s) => Number(s))
      .filter((n) => Number.isFinite(n) && n > 0 && n !== process.pid);
    for (const pid of pids) {
      try {
        appendLog(`free port ${port}: SIGTERM pid=${pid}`);
        process.kill(pid, "SIGTERM");
      } catch (_) {
        /* ignore */
      }
    }
  } catch (err) {
    appendLog(`freeChassisPort error: ${err && err.message ? err.message : err}`);
  }
}

function chassisStillAlive() {
  return Boolean(chassisProc && chassisProc.exitCode == null && !chassisProc.killed);
}

async function startChassis() {
  ensureMossHome();
  chassisState.logPath = logPath();
  setState({ phase: "starting", detail: "正在启动底盘…", ok: false });

  stopChassis();
  freeChassisPort(chassisPort);
  await sleep(350);

  let python;
  try {
    python = ensureRuntimeVenv();
  } catch (err) {
    setState({ phase: "error", detail: String(err.message || err), ok: false });
    throw err;
  }

  const cwd = chassisDir();
  const env = {
    ...process.env,
    MOSS_HOME: mossHome(),
    MOSS_PORT: String(chassisPort),
    MOSS_TOKEN: chassisToken,
    MOSS_SOUL: soulPath(),
    PYTHONUNBUFFERED: "1",
    PATH: `${path.dirname(python)}:${process.env.PATH || ""}`,
  };

  appendLog(`spawn ${python} app.py cwd=${cwd} port=${chassisPort}`);
  setState({ phase: "starting", detail: "底盘进程启动中…", python, ok: false });

  let exitedEarly = null;
  chassisProc = spawn(python, ["app.py"], {
    cwd,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });

  chassisProc.stdout.on("data", (buf) => {
    const text = buf.toString().trim();
    appendLog(`[out] ${text}`);
  });
  chassisProc.stderr.on("data", (buf) => {
    const text = buf.toString().trim();
    appendLog(`[err] ${text}`);
  });
  chassisProc.on("exit", (code, signal) => {
    appendLog(`chassis exited code=${code} signal=${signal}`);
    exitedEarly = { code, signal };
    chassisProc = null;
    if (!isQuitting) {
      setState({
        phase: "error",
        detail: `底盘进程退出 (code=${code})，见日志 ${logPath()}`,
        ok: false,
      });
    }
  });

  try {
    await waitHealth(chassisPort, chassisToken);
    if (!chassisStillAlive()) {
      const why = exitedEarly
        ? `code=${exitedEarly.code} signal=${exitedEarly.signal}`
        : "unknown";
      throw new Error(`底盘启动后立即退出 (${why})，常见原因是端口被占用`);
    }
    setState({ phase: "ready", detail: "底盘在线", python, ok: true });
    appendLog("chassis ready");
  } catch (err) {
    stopChassis();
    setState({
      phase: "error",
      detail: `${err.message || err}；日志 ${logPath()}`,
      ok: false,
      python,
    });
    throw err;
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1180,
    height: 760,
    minWidth: 880,
    minHeight: 560,
    titleBarStyle: "hiddenInset",
    trafficLightPosition: { x: 16, y: 16 },
    backgroundColor: "#ffffff",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });

  mainWindow.webContents.on("will-navigate", (event, url) => {
    const current = mainWindow.webContents.getURL();
    if (url !== current && !url.startsWith("file:")) {
      event.preventDefault();
      shell.openExternal(url);
    }
  });

  mainWindow.webContents.on("did-finish-load", () => {
    mainWindow.webContents.send("moss:chassis-state", chassisState);
  });

  if (isDev) {
    mainWindow.loadURL("http://127.0.0.1:5173");
  } else {
    mainWindow.loadFile(path.join(__dirname, "../dist/index.html"));
  }
}

app.whenReady().then(async () => {
  try {
    await startChassis();
  } catch (err) {
    appendLog(`start failed: ${err && err.stack ? err.stack : err}`);
    console.error(err);
  }
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", () => {
  isQuitting = true;
  stopChassis();
});

ipcMain.handle("moss:config", async () => ({
  port: chassisPort,
  token: chassisToken,
  apiBase: `http://127.0.0.1:${chassisPort}`,
  mossHome: mossHome(),
  chassis: chassisState,
}));

ipcMain.handle("moss:chassis-state", async () => chassisState);

ipcMain.handle("moss:restart-chassis", async () => {
  try {
    await startChassis();
    return { ok: true, chassis: chassisState };
  } catch (err) {
    return { ok: false, error: String(err.message || err), chassis: chassisState };
  }
});
