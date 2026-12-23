const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kxkoDesktop", Object.freeze({
  getAppInfo: () => ipcRenderer.invoke("kxko:app-info"),
  getAgentStatus: () => ipcRenderer.invoke("kxko:agent-status"),
  getAgentActivity: () => ipcRenderer.invoke("kxko:agent-activity"),
  readConfiguration: () => ipcRenderer.invoke("kxko:configuration-read"),
  saveConfiguration: (config) => ipcRenderer.invoke("kxko:configuration-save", config),
  getRuntime: () => ipcRenderer.invoke("kxko:runtime"),
  getIntegrations: () => ipcRenderer.invoke("kxko:integrations"),
  connectIntegration: (provider, token) => ipcRenderer.invoke("kxko:integration-connect", provider, token),
  disconnectIntegration: (provider) => ipcRenderer.invoke("kxko:integration-disconnect", provider),
  connectGoogle: (clientId, clientSecret) => ipcRenderer.invoke("kxko:google-connect", clientId, clientSecret),
  setLaunchAtLogin: (enabled) => ipcRenderer.invoke("kxko:set-launch-at-login", enabled),
  mediaAction: (action) => ipcRenderer.invoke("kxko:media-action", action),
  amazonMusicAction: (action) => ipcRenderer.invoke("kxko:amazon-music-action", action),
  browserLayout: (payload) => ipcRenderer.invoke("kxko:browser-layout", payload),
  browserNavigate: (url) => ipcRenderer.invoke("kxko:browser-navigate", url),
  browserNewTab: (url) => ipcRenderer.invoke("kxko:browser-new-tab", url),
  browserSelectTab: (id) => ipcRenderer.invoke("kxko:browser-select-tab", id),
  browserCloseTab: (id) => ipcRenderer.invoke("kxko:browser-close-tab", id),
  browserBack: () => ipcRenderer.invoke("kxko:browser-back"),
  browserForward: () => ipcRenderer.invoke("kxko:browser-forward"),
  browserReload: () => ipcRenderer.invoke("kxko:browser-reload"),
  onBrowserOpenRequest: (callback) => {
    const listener = (_event, data) => callback(data);
    ipcRenderer.on("kxko:browser-open-request", listener);
    return () => ipcRenderer.removeListener("kxko:browser-open-request", listener);
  },
  onBrowserDownload: (callback) => {
    const listener = (_event, data) => callback(data);
    ipcRenderer.on("kxko:browser-download", listener);
    return () => ipcRenderer.removeListener("kxko:browser-download", listener);
  },
  onBrowserState: (callback) => {
    const listener = (_event, data) => callback(data);
    ipcRenderer.on("kxko:browser-state", listener);
    return () => ipcRenderer.removeListener("kxko:browser-state", listener);
  },
  onPointerEvent: (callback) => {
    const listener = (_event, data) => callback(data);
    ipcRenderer.on("kxko:pointer-event", listener);
    return () => ipcRenderer.removeListener("kxko:pointer-event", listener);
  },
  getProjects: () => ipcRenderer.invoke("kxko:projects"),
  pickImages: () => ipcRenderer.invoke("kxko:pick-images"),
  getConversations: () => ipcRenderer.invoke("kxko:conversations"),
  createConversation: (title) => ipcRenderer.invoke("kxko:create-conversation", title),
  getMessages: (id) => ipcRenderer.invoke("kxko:get-messages", id),
  sendMessage: (id, body, options) => ipcRenderer.invoke("kxko:send-message", id, body, options),
  openExternal: (url) => ipcRenderer.invoke("kxko:open-external", url)
}));
