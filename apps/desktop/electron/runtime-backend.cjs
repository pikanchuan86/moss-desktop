const http = require("node:http");
const crypto = require("node:crypto");
const { StringDecoder } = require("node:string_decoder");
const { abortError, spawnOwned } = require("./runtime-process.cjs");

function waitForReady(owned, instanceId, { signal, timeoutMs, log }) {
  return new Promise((resolve, reject) => {
    let pending = "";
    let settled = false;
    const decoder = new StringDecoder("utf8");
    const finish = (error, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      owned.child.stdout.removeListener("data", onData);
      if (error) reject(error);
      else resolve(value);
    };
    const onAbort = () => finish(abortError(signal));
    const onData = (buffer) => {
      pending += decoder.write(buffer);
      let end;
      while ((end = pending.indexOf("\n")) >= 0 && !settled) {
        const line = pending.slice(0, end).replace(/\r$/, "");
        pending = pending.slice(end + 1);
        if (!line.startsWith("MOSS_READY ")) {
          if (line) log(`[out] ${line}`);
          continue;
        }
        try {
          const ready = JSON.parse(line.slice("MOSS_READY ".length));
          if (!Number.isInteger(ready.port) || ready.port < 1 || ready.port > 65535 || ready.instanceId !== instanceId) {
            throw new Error("底盘启动握手身份或端口不匹配");
          }
          finish(null, ready.port);
        } catch (error) {
          finish(new Error(`底盘启动握手无效: ${error instanceof SyntaxError ? "JSON 格式错误" : error.message}`));
        }
      }
      if (pending.length > 65536) finish(new Error("底盘启动输出超过单行限制"));
    };
    const timer = setTimeout(() => finish(new Error("等待底盘启动握手超时")), timeoutMs);
    signal.addEventListener("abort", onAbort, { once: true });
    owned.child.stdout.on("data", onData);
    owned.completion.then(() => finish(new Error("底盘在启动握手前退出")));
    if (signal.aborted) onAbort();
  });
}

function healthProbe(port, token, signal, requestTimeoutMs, httpGet = http.get) {
  return new Promise((resolve, reject) => {
    let request;
    let response;
    let settled = false;
    const finish = (error, result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      if (error) reject(error);
      else resolve(result);
    };
    const cancel = (error) => {
      finish(error);
      response?.destroy();
      request?.destroy();
    };
    const onAbort = () => cancel(abortError(signal));
    const timer = setTimeout(() => cancel(new Error("底盘健康请求超时")), requestTimeoutMs);
    signal.addEventListener("abort", onAbort, { once: true });
    if (signal.aborted) { onAbort(); return; }
    try {
      request = httpGet({
        host: "127.0.0.1",
        port,
        path: "/health",
        headers: { Authorization: `Bearer ${token}` },
        agent: false,
      }, (res) => {
        response = res;
        if (settled) { res.destroy(); return; }
        let body = "";
        res.setEncoding("utf8");
        res.on("data", (chunk) => {
          body += chunk;
          if (body.length > 65536) cancel(new Error("底盘健康响应过大"));
        });
        res.on("error", (error) => finish(error));
        res.on("aborted", () => finish(new Error("底盘健康响应中断")));
        res.on("end", () => {
          let data;
          try { data = JSON.parse(body); } catch (_) { /* fails identity validation below */ }
          finish(null, { status: res.statusCode, data });
        });
      });
      request.on("error", (error) => finish(error));
    } catch (error) {
      finish(error);
    }
  });
}

function delay(ms, signal) {
  return new Promise((resolve, reject) => {
    const onAbort = () => { clearTimeout(timer); reject(abortError(signal)); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", onAbort); resolve(); }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
    if (signal.aborted) onAbort();
  });
}

async function waitForHealth(port, token, instanceId, signal, options) {
  const deadline = Date.now() + options.healthTimeoutMs;
  while (Date.now() < deadline) {
    if (signal.aborted) throw abortError(signal);
    let reply;
    try {
      reply = await healthProbe(port, token, signal, options.requestTimeoutMs, options.httpGet);
    } catch (error) {
      if (signal.aborted) throw abortError(signal);
      // The socket is reserved before the server starts accepting requests.
    }
    if (reply?.status === 200) {
      if (reply.data?.product !== "moss" || reply.data?.instanceId !== instanceId) {
        throw new Error("底盘健康检查身份不匹配");
      }
      return;
    }
    if (reply?.status === 401 || reply?.status === 403) throw new Error("底盘健康检查认证失败");
    await delay(options.retryMs, signal);
  }
  throw new Error("底盘健康检查超时");
}

class BackendRuntime {
  constructor(options) {
    this.options = {
      readyTimeoutMs: 60000,
      healthTimeoutMs: 30000,
      requestTimeoutMs: 1000,
      retryMs: 250,
      graceMs: 15000,
      forceMs: 3000,
      createInstanceId: () => crypto.randomUUID(),
      log: () => {},
      onState: () => {},
      ...options,
    };
    this.state = { ok: false, phase: "idle", detail: "", python: "", apiBase: "", instanceId: "" };
    this.current = null;
    this.queue = Promise.resolve();
    this.shuttingDown = false;
  }

  _state(patch) {
    this.state = { ...this.state, ...patch };
    this.options.onState({ ...this.state });
  }

  _enqueue(operation) {
    const task = this.queue.then(operation);
    this.queue = task.catch(() => {});
    return task;
  }

  start() {
    return this._enqueue(async () => {
      if (this.shuttingDown) throw new Error("应用正在退出");
      if (this.current && this.state.ok) return this.state;
      await this._stopCurrent();
      return this._launch();
    });
  }

  restart() {
    return this._enqueue(async () => {
      if (this.shuttingDown) throw new Error("应用正在退出");
      await this._stopCurrent();
      return this._launch();
    });
  }

  stop() {
    this.shuttingDown = true;
    this.startController?.abort(new Error("应用正在退出"));
    return this._enqueue(async () => {
      await this._stopCurrent();
      this._state({ ok: false, phase: "stopped", detail: "底盘已停止", apiBase: "", instanceId: "" });
    });
  }

  async _stopCurrent() {
    const record = this.current;
    if (!record) return;
    this._state({ ok: false, phase: "stopping", detail: "正在回收底盘和工具进程…", apiBase: "" });
    await record.owned.stop(this.options.graceMs, this.options.forceMs);
    if (this.current === record) this.current = null;
  }

  async _launch() {
    if (this.shuttingDown) throw new Error("应用正在退出");
    const controller = new AbortController();
    this.startController = controller;
    const signal = controller.signal;
    let record;
    this._state({ ok: false, phase: "starting", detail: "正在启动底盘…", apiBase: "", instanceId: "" });
    try {
      const python = await this.options.preparePython(signal, (patch) => this._state(patch));
      if (signal.aborted) throw abortError(signal);
      const instanceId = this.options.createInstanceId();
      const token = this.options.getToken();
      if (!token || token === "moss-desktop-dev") throw new Error("底盘令牌尚未初始化");
      const env = {
        ...(this.options.env || process.env),
        MOSS_HOME: this.options.home,
        MOSS_PORT: "0",
        MOSS_TOKEN: token,
        MOSS_INSTANCE_ID: instanceId,
        MOSS_ALLOWED_ORIGINS: this.options.allowedOrigins,
        MOSS_SOUL: this.options.soulPath,
        PYTHONUNBUFFERED: "1",
      };
      const path = require("node:path");
      env.PATH = `${path.dirname(python)}${path.delimiter}${env.PATH || ""}`;
      const owned = spawnOwned(python, ["app.py"], {
        cwd: this.options.cwd, env, stdio: ["ignore", "pipe", "pipe"],
      }, this.options);
      record = { owned, instanceId };
      this.current = record;
      this._state({ python, instanceId, phase: "starting", detail: "等待底盘就绪…" });
      this.options.log(`chassis spawned pid=${owned.pid || "pending"} instance=${instanceId}`);
      owned.child.stderr.on("data", (buffer) => this.options.log(`[err] ${buffer.toString().trim()}`));
      owned.completion.then((result) => {
        this.options.log(`chassis exited code=${result.code} signal=${result.signal}`);
        if (this.current !== record) return;
        this.current = null;
        if (!owned.stopping && !this.shuttingDown) {
          controller.abort(new Error("底盘进程退出"));
          this._state({ ok: false, phase: "error", detail: "底盘进程已退出，请查看日志", apiBase: "" });
        }
      });
      const port = await waitForReady(owned, instanceId, {
        signal, timeoutMs: this.options.readyTimeoutMs, log: this.options.log,
      });
      // Continue streaming ordinary backend output after the one-time handshake.
      owned.child.stdout.on("data", (buffer) => this.options.log(`[out] ${buffer.toString().trim()}`));
      await waitForHealth(port, token, instanceId, signal, this.options);
      if (signal.aborted) throw abortError(signal);
      if (owned.exited || this.current !== record) throw new Error("底盘在就绪前退出");
      this._state({ ok: true, phase: "ready", detail: "底盘在线", apiBase: `http://127.0.0.1:${port}`, instanceId });
      this.options.log(`chassis ready instance=${instanceId} port=${port}`);
      return this.state;
    } catch (error) {
      if (record && this.current === record) await this._stopCurrent();
      this._state({
        ok: false,
        phase: this.shuttingDown ? "stopping" : "error",
        detail: String(error.message || error),
        apiBase: "",
      });
      throw error;
    } finally {
      if (this.startController === controller) this.startController = null;
    }
  }
}

module.exports = { BackendRuntime, healthProbe };
