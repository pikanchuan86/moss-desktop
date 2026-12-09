const { contextBridge, ipcRenderer } = require("electron");

if (process.isMainFrame) {
  contextBridge.exposeInMainWorld("moss", {
    getConfig: () => ipcRenderer.invoke("moss:config"),
    getChassisState: () => ipcRenderer.invoke("moss:chassis-state"),
    restartChassis: () => ipcRenderer.invoke("moss:restart-chassis"),
    pickDirectory: () => ipcRenderer.invoke("moss:pick-directory"),
    notify: (payload) => ipcRenderer.invoke("moss:notify", payload),
    onChassisState: (cb) => {
      const listener = (_event, state) => cb(state);
      ipcRenderer.on("moss:chassis-state", listener);
      return () => ipcRenderer.removeListener("moss:chassis-state", listener);
    },
  });
}
