const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kxkoDesktop", Object.freeze({
  getAppInfo: () => ipcRenderer.invoke("kxko:app-info"),
  openExternal: (url) => ipcRenderer.invoke("kxko:open-external", url)
}));
