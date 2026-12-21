const { app, BrowserWindow, ipcMain, shell } = require("electron");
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
  const timeout = setTimeout(() => controller.abort(), 2500);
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

ipcMain.handle("kxko:send-message", async (_event, conversationId, body) => {
  return controlRequest("/api/chat/conversations/" + encodeURIComponent(conversationId) + "/messages", "POST", { body });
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
