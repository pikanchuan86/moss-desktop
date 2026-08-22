const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("moss", {
  getConfig: () => ipcRenderer.invoke("moss:config"),
  getChassisState: () => ipcRenderer.invoke("moss:chassis-state"),
  restartChassis: () => ipcRenderer.invoke("moss:restart-chassis"),
  onChassisState: (handler) => {
    const listener = (_event, state) => handler(state);
    ipcRenderer.on("moss:chassis-state", listener);
    return () => ipcRenderer.removeListener("moss:chassis-state", listener);
  },
});
