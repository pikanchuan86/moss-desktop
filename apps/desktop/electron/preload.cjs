const { contextBridge, ipcRenderer } = require("electron");

// Privileged replies are checked against the main frame's exact origin in main.
// Subframes receive no bridge, even when they happen to use the same preload.
if (process.isMainFrame) {
  contextBridge.exposeInMainWorld("moss", Object.freeze({
    getConfig: () => ipcRenderer.invoke("moss:config"),
    getChassisState: () => ipcRenderer.invoke("moss:chassis-state"),
    restartChassis: () => ipcRenderer.invoke("moss:restart-chassis"),
    onChassisState: (handler) => {
      if (typeof handler !== "function") throw new TypeError("handler must be a function");
      const listener = (_event, state) => handler(state);
      ipcRenderer.on("moss:chassis-state", listener);
      return () => ipcRenderer.removeListener("moss:chassis-state", listener);
    },
  }));
}
