const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kxkoDesktop", Object.freeze({
  getAppInfo: () => ipcRenderer.invoke("kxko:app-info"),
  getAgentStatus: () => ipcRenderer.invoke("kxko:agent-status"),
  getAgentActivity: () => ipcRenderer.invoke("kxko:agent-activity"),
  getRuntime: () => ipcRenderer.invoke("kxko:runtime"),
  getProjects: () => ipcRenderer.invoke("kxko:projects"),
  pickImages: () => ipcRenderer.invoke("kxko:pick-images"),
  getConversations: () => ipcRenderer.invoke("kxko:conversations"),
  createConversation: (title) => ipcRenderer.invoke("kxko:create-conversation", title),
  getMessages: (id) => ipcRenderer.invoke("kxko:get-messages", id),
  sendMessage: (id, body, options) => ipcRenderer.invoke("kxko:send-message", id, body, options),
  openExternal: (url) => ipcRenderer.invoke("kxko:open-external", url)
}));
