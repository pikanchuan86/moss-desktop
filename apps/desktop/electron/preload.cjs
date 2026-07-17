const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("moss", {
  getConfig: () => ipcRenderer.invoke("moss:config"),
});
