const { spawn } = require("node:child_process");

function abortError(signal) {
  if (signal?.reason instanceof Error) return signal.reason;
  const error = new Error("操作已取消");
  error.name = "AbortError";
  return error;
}

function waitForExit(owned, timeoutMs) {
  if (owned.exited) return Promise.resolve(true);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), timeoutMs);
    owned.completion.then(() => {
      clearTimeout(timer);
      resolve(true);
    });
  });
}

// Only a handle returned by our own spawn can be stopped. No port/PID discovery.
function spawnOwned(command, args, options = {}, dependencies = {}) {
  const spawnProcess = dependencies.spawn || spawn;
  const killGroup = dependencies.killGroup || process.kill.bind(process);
  const platform = dependencies.platform || process.platform;
  const detached = platform !== "win32";
  const child = spawnProcess(command, args, { ...options, detached });
  const pid = child.pid;
  const owned = { child, pid, exited: false, stopping: false, result: null };
  let complete;
  owned.completion = new Promise((resolve) => { complete = resolve; });
  owned.closed = new Promise((resolve) => child.once("close", resolve));
  const finish = (result) => {
    if (owned.exited) return;
    owned.exited = true;
    owned.result = result;
    complete(result);
  };
  child.once("exit", (code, signal) => finish({ code, signal }));
  child.on("error", (error) => {
    // A failed kill can also emit 'error'; it does not mean a running child exited.
    if (!pid) finish({ code: null, signal: null, error });
  });

  owned.stop = (graceMs = 5000, forceMs = 2000) => {
    if (owned.stopPromise) return owned.stopPromise;
    owned.stopping = true;
    owned.stopPromise = (async () => {
      if (owned.exited) return;
      if (pid) {
        try { child.kill("SIGTERM"); } catch (error) {
          if (error.code !== "ESRCH") throw error;
        }
      }
      if (await waitForExit(owned, graceMs)) return;
      // The group ID is the PID of this detached child, captured at spawn time.
      // Never signal it after exit (the operating system may reuse the PID).
      if (!owned.exited && Number.isInteger(pid) && pid > 1) {
        if (detached) {
          try { killGroup(-pid, "SIGKILL"); } catch (error) {
            if (error.code !== "ESRCH") throw error;
          }
        } else {
          child.kill("SIGKILL");
        }
      }
      if (!(await waitForExit(owned, forceMs))) {
        throw new Error("自有子进程未能退出；已停止后续启动");
      }
    })().catch((error) => {
      // Retain ownership, but permit a later shutdown/restart to retry cleanup.
      owned.stopPromise = null;
      throw error;
    });
    return owned.stopPromise;
  };
  return owned;
}

async function runCommand(command, args, options = {}, dependencies = {}) {
  const { signal, timeoutMs = 10000, onOutput, onSpawn, ...spawnOptions } = options;
  if (signal?.aborted) throw abortError(signal);
  const owned = spawnOwned(command, args, {
    ...spawnOptions,
    stdio: ["ignore", "pipe", "pipe"],
  }, dependencies);
  if (onSpawn) onSpawn(owned);
  let stdout = "";
  let stderr = "";
  const record = (stream, buffer) => {
    const text = buffer.toString();
    if (stream === "stdout") stdout = (stdout + text).slice(-16384);
    else stderr = (stderr + text).slice(-16384);
    if (onOutput) onOutput(text);
  };
  owned.child.stdout.on("data", (buffer) => record("stdout", buffer));
  owned.child.stderr.on("data", (buffer) => record("stderr", buffer));
  let timer;
  let onAbort;
  const interrupted = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`子进程执行超时 (${timeoutMs}ms)`)), timeoutMs);
    onAbort = () => reject(abortError(signal));
    signal?.addEventListener("abort", onAbort, { once: true });
    if (signal?.aborted) onAbort();
  });
  try {
    const result = await Promise.race([owned.completion, interrupted]);
    if (result.error) throw result.error;
    // exit can precede the final stdout chunk; probes need the complete path.
    await Promise.race([owned.closed, interrupted]);
    return { ...result, stdout, stderr };
  } catch (error) {
    try {
      await owned.stop(dependencies.graceMs, dependencies.forceMs);
    } catch (cleanupError) {
      cleanupError.code = "MOSS_CHILD_STILL_RUNNING";
      throw cleanupError;
    }
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  }
}

module.exports = { abortError, spawnOwned, runCommand };
