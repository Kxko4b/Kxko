const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kxkoDesktop", Object.freeze({
  getAppInfo: () => ipcRenderer.invoke("kxko:app-info"),
  getAgentStatus: () => ipcRenderer.invoke("kxko:agent-status"),
  getAgentActivity: () => ipcRenderer.invoke("kxko:agent-activity"),
  openExternal: (url) => ipcRenderer.invoke("kxko:open-external", url)
}));
