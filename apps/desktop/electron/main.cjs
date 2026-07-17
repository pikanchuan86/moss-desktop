const { app, BrowserWindow, shell, ipcMain } = require("electron");
const path = require("path");
const fs = require("fs");
const { spawn } = require("child_process");
const http = require("http");

const isDev = !app.isPackaged;
let mainWindow = null;
let chassisProc = null;
let chassisPort = 8791;
let chassisToken = "moss-desktop-dev";

function mossHome() {
  return path.join(app.getPath("home"), ".moss");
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

function findPython() {
  const candidates = [
    process.env.MOSS_PYTHON,
    path.join(repoRoot(), ".venv/bin/python"),
    path.join(process.env.HOME || "", ".local/bin/python3.11"),
    path.join(process.env.HOME || "", ".local/share/uv/python/cpython-3.11.15-macos-aarch64-none/bin/python3.11"),
    "/usr/bin/python3",
    "python3",
  ].filter(Boolean);
  for (const bin of candidates) {
    try {
      const result = require("child_process").spawnSync(bin, ["-c", "import sys; assert sys.version_info>=(3,10)"], {
        encoding: "utf8",
      });
      if (result.status === 0) return bin;
    } catch (_) {
      /* continue */
    }
  }
  return null;
}

function waitHealth(port, token, tries = 40) {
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
      if (left <= 0) reject(new Error("chassis health timeout"));
      else setTimeout(tick, 250);
    };
    tick();
  });
}

async function startChassis() {
  ensureMossHome();
  const python = findPython();
  if (!python) {
    throw new Error("需要 Python 3.10+（建议安装 python3.11）");
  }
  const cwd = chassisDir();
  const env = {
    ...process.env,
    MOSS_HOME: mossHome(),
    MOSS_PORT: String(chassisPort),
    MOSS_TOKEN: chassisToken,
    MOSS_SOUL: soulPath(),
    PYTHONUNBUFFERED: "1",
  };
  chassisProc = spawn(python, ["app.py"], {
    cwd,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  chassisProc.stdout.on("data", (buf) => {
    if (isDev) console.log("[chassis]", buf.toString().trim());
  });
  chassisProc.stderr.on("data", (buf) => {
    console.error("[chassis]", buf.toString().trim());
  });
  chassisProc.on("exit", (code) => {
    console.error("chassis exited", code);
    chassisProc = null;
  });
  await waitHealth(chassisPort, chassisToken);
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1180,
    height: 760,
    minWidth: 880,
    minHeight: 560,
    titleBarStyle: "hiddenInset",
    trafficLightPosition: { x: 16, y: 16 },
    backgroundColor: "#0f1419",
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
  if (chassisProc) {
    chassisProc.kill("SIGTERM");
    chassisProc = null;
  }
});

ipcMain.handle("moss:config", async () => ({
  port: chassisPort,
  token: chassisToken,
  apiBase: `http://127.0.0.1:${chassisPort}`,
  mossHome: mossHome(),
}));
