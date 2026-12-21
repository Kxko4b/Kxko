const { app, BrowserWindow, ipcMain, shell, dialog } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

let mainWindow;
const CONTROL_BASE = "http://127.0.0.1:8765";

function readPairingToken() {
  const localAppData = process.env.LOCALAPPDATA;
  if (!localAppData) return null;
  try {
    const configPath = path.join(localAppData, "KxkoControlDeck", "config.json");
    const config = JSON.parse(fs.readFileSync(configPath, "utf8"));
    return typeof config.pairing_token === "string" && config.pairing_token.length >= 32
      ? config.pairing_token
      : null;
  } catch {
    return null;
  }
}

async function controlRequest(endpoint, method = "GET", body = undefined) {
  const token = readPairingToken();
  if (!token) {
    return { ok: false, connected: false, error: "Kxko pairing configuration was not found." };
  }
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), method === "POST" ? 30000 : 5000);
  try {
    const response = await fetch(CONTROL_BASE + endpoint, {
      method,
      headers: {
        Authorization: "Bearer " + token,
        Accept: "application/json",
        ...(body === undefined ? {} : { "Content-Type": "application/json" })
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      signal: controller.signal
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      return {
        ok: false,
        connected: false,
        error: data.error || (response.status === 401
          ? "The local pairing token was rejected."
          : "Kxko local API returned HTTP " + response.status + ".")
      };
    }
    return { ok: true, connected: true, data };
  } catch (error) {
    return {
      ok: false,
      connected: false,
      error: error.name === "AbortError"
        ? "Kxko local API timed out."
        : "Kxko local API is unavailable. Is the phone control server running?"
    };
  } finally {
    clearTimeout(timeout);
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 980,
    minHeight: 680,
    backgroundColor: "#101010",
    title: "Kxko",
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true
    }
  });

  mainWindow.loadFile(path.join(__dirname, "index.html"));
  mainWindow.on("closed", () => { mainWindow = null; });
}

ipcMain.handle("kxko:app-info", () => ({
  name: app.getName(),
  version: app.getVersion(),
  platform: process.platform
}));

ipcMain.handle("kxko:agent-status", async () => {
  const result = await controlRequest("/api/status");
  if (!result.ok) return result;
  return { ok: true, connected: true, status: result.data.status || {} };
});

ipcMain.handle("kxko:agent-activity", async () => {
  const result = await controlRequest("/api/activity");
  if (!result.ok) return result;
  return { ok: true, connected: true, items: Array.isArray(result.data.items) ? result.data.items : [] };
});

ipcMain.handle("kxko:runtime", async () => {
  const result = await controlRequest("/api/chat/runtime");
  return result.ok ? { ok: true, ...result.data } : result;
});

ipcMain.handle("kxko:projects", async () => {
  const result = await controlRequest("/api/chat/projects");
  return result.ok ? { ok: true, projects: result.data.projects || [] } : result;
});

ipcMain.handle("kxko:pick-images", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    title: "Attach images to Kxko",
    properties: ["openFile", "multiSelections"],
    filters: [{ name: "Images", extensions: ["png", "jpg", "jpeg", "webp", "gif"] }]
  });
  if (result.canceled) return { ok: true, attachments: [] };
  const mimeByExtension = { ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif" };
  const attachments = [];
  for (const filePath of result.filePaths.slice(0, 4)) {
    const stat = fs.statSync(filePath);
    if (!stat.isFile() || stat.size > 5 * 1024 * 1024) {
      return { ok: false, error: "Each image must be 5 MB or smaller." };
    }
    const extension = path.extname(filePath).toLowerCase();
    const mime = mimeByExtension[extension];
    if (!mime) return { ok: false, error: "Only PNG, JPEG, WEBP and GIF images are supported." };
    attachments.push({
      name: path.basename(filePath),
      mime,
      data: fs.readFileSync(filePath).toString("base64"),
      size: stat.size
    });
  }
  return { ok: true, attachments };
});

ipcMain.handle("kxko:conversations", async () => {
  const result = await controlRequest("/api/chat/conversations");
  return result.ok ? { ok: true, conversations: result.data.conversations || [] } : result;
});

ipcMain.handle("kxko:create-conversation", async (_event, title) => {
  const result = await controlRequest("/api/chat/conversations", "POST", { title });
  return result.ok ? { ok: true, conversation: result.data.conversation } : result;
});

ipcMain.handle("kxko:get-messages", async (_event, conversationId) => {
  const result = await controlRequest("/api/chat/conversations/" + encodeURIComponent(conversationId) + "/messages");
  return result.ok ? { ok: true, messages: result.data.messages || [] } : result;
});

ipcMain.handle("kxko:send-message", async (_event, conversationId, body, options = {}) => {
  return controlRequest("/api/chat/conversations/" + encodeURIComponent(conversationId) + "/messages", "POST", {
    body,
    mode: options.mode || "agent",
    effort: options.effort || "medium",
    answerStyle: options.answerStyle || "balanced",
    contextDepth: options.contextDepth || "normal",
    examples: options.examples !== false,
    accuracy: options.accuracy !== false,
    attachments: Array.isArray(options.attachments) ? options.attachments : []
  });
});

ipcMain.handle("kxko:open-external", async (_event, target) => {
  let parsed;
  try { parsed = new URL(String(target)); } catch { return false; }
  if (parsed.protocol !== "https:") return false;
  await shell.openExternal(parsed.toString());
  return true;
});

app.whenReady().then(() => {
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
