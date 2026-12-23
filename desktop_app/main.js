const { app, BrowserWindow, ipcMain, shell, dialog, WebContentsView, session, screen } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const { randomUUID } = require("node:crypto");

let mainWindow;
let pointerOverlay;
let pointerPollTimer;
let browserCommandPollTimer;
let browserCommandPollBusy = false;
let lastBrowserCommandId = "";
const desktopAppStartedAt = Date.now();
let pointerFileOffset = 0;
const browserTabs = new Map();
let activeBrowserTabId = null;
let nextBrowserTabId = 1;
let browserVisible = false;
let browserDownloadsWired = false;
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


function normaliseBrowserUrl(value) {
  const raw = String(value || "").trim();
  if (!raw) throw new Error("Enter a web address or search query.");
  const lowered = raw.toLowerCase();
  const hasProtocol = lowered.startsWith("https://") || lowered.startsWith("http://");
  const isAddress = !raw.includes(" ") &&
    (raw.includes(".") || lowered.startsWith("localhost") || lowered.startsWith("127.") || lowered.startsWith("192.168."));
  const candidate = hasProtocol ? raw :
    (isAddress ? "https://" + raw : "https://www.google.com/search?q=" + encodeURIComponent(raw));
  const parsed = new URL(candidate);
  if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password) {
    throw new Error("Only ordinary HTTP and HTTPS web addresses are supported.");
  }
  return parsed.toString();
}
function browserTabState(tab) {
  const contents = tab.view.webContents;
  return {
    id: tab.id, title: tab.title || contents.getTitle() || "New tab",
    url: tab.url || contents.getURL() || "", loading: Boolean(tab.loading),
    canGoBack: contents.canGoBack(), canGoForward: contents.canGoForward(),
    active: tab.id === activeBrowserTabId,
  };
}
function sendBrowserState() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  mainWindow.webContents.send("kxko:browser-state", {
    activeId: activeBrowserTabId,
    visible: browserVisible,
    tabs: [...browserTabs.values()].map(browserTabState),
  });
}
function setBrowserViewBounds(rect) {
  if (!browserVisible || !mainWindow || !rect || !Number.isFinite(rect.x)) {
    for (const tab of browserTabs.values()) tab.view.setBounds({x:0,y:0,width:0,height:0});
    return;
  }
  const bounds = {
    x: Math.max(0, Math.round(rect.x)), y: Math.max(0, Math.round(rect.y)),
    width: Math.max(0, Math.round(rect.width)), height: Math.max(0, Math.round(rect.height)),
  };
  for (const tab of browserTabs.values()) {
    tab.view.setBounds(tab.id === activeBrowserTabId ? bounds : {x:0,y:0,width:0,height:0});
  }
}
function wireBrowserDownloads(browserSession) {
  if (browserDownloadsWired) return;
  browserDownloadsWired = true;
  browserSession.on("will-download", (_event, item) => {
    const id = randomUUID();
    const filename = String(item.getFilename() || "download").slice(0,240);
    const record = () => ({
      id,
      filename,
      state: item.getState(),
      receivedBytes: item.getReceivedBytes(),
      totalBytes: item.getTotalBytes(),
      savePath: item.getSavePath() || "",
    });
    try {
      item.setSaveDialogOptions({
        title: "Save browser download",
        buttonLabel: "Save",
        defaultPath: path.join(app.getPath("downloads"), filename),
      });
    } catch {}
    const publish = () => {
      const current = record();
      if (current.totalBytes > 100 * 1024 * 1024) {
        try { item.cancel(); } catch {}
        current.state = "cancelled";
        current.error = "Downloads are limited to 100 MB in this browser session.";
      }
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send("kxko:browser-download", current);
      }
    };
    publish();
    item.on("updated", publish);
    item.once("done", publish);
  });
}

function createBrowserTab(initialUrl = "https://www.google.com") {
  if (!mainWindow) throw new Error("The Kxko window is not ready.");
  const id = "browser-" + nextBrowserTabId++;
  const view = new WebContentsView({
    webPreferences: {
      partition: "persist:kxko-browser",
      contextIsolation: true, nodeIntegration: false, sandbox: true,
      javascript: true, webSecurity: true,
    },
  });
  const tab = {id, view, title: "New tab", url: "", loading: true};
  browserTabs.set(id, tab);
  mainWindow.contentView.addChildView(view);
  view.setBounds({x:0,y:0,width:0,height:0});
  const contents = view.webContents;
  contents.setWindowOpenHandler(({url}) => {
    try { createBrowserTab(normaliseBrowserUrl(url)); } catch {}
    return {action:"deny"};
  });
  contents.on("will-navigate", (event, url) => {
    try { normaliseBrowserUrl(url); } catch { event.preventDefault(); }
  });
  contents.on("did-start-loading", () => { tab.loading = true; sendBrowserState(); });
  contents.on("did-stop-loading", () => { tab.loading = false; tab.url = contents.getURL(); tab.title = contents.getTitle() || tab.title; sendBrowserState(); });
  contents.on("did-navigate", (_event, url) => { tab.url = url; sendBrowserState(); });
  contents.on("did-navigate-in-page", (_event, url) => { tab.url = url; sendBrowserState(); });
  contents.on("page-title-updated", (_event, pageTitle) => { tab.title = String(pageTitle || "Web page").slice(0,180); sendBrowserState(); });
  contents.on("did-fail-load", (_event, code, description, validatedURL, isMainFrame) => {
    if (isMainFrame && code !== -3) { tab.loading = false; tab.title = "Page unavailable"; tab.url = validatedURL || tab.url; sendBrowserState(); }
  });
  const browserSession = session.fromPartition("persist:kxko-browser");
  wireBrowserDownloads(browserSession);
  browserSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  browserSession.setPermissionCheckHandler(() => false);
  activeBrowserTabId = id;
  setBrowserViewBounds(browserVisible ? lastBrowserBounds : null);
  const url = normaliseBrowserUrl(initialUrl);
  tab.url = url;
  contents.loadURL(url).catch(() => { tab.loading = false; tab.title = "Page unavailable"; sendBrowserState(); });
  sendBrowserState();
  return tab;
}
function activeBrowserTab() {
  return browserTabs.get(activeBrowserTabId) || null;
}
function closeBrowserTab(id) {
  const tab = browserTabs.get(String(id));
  if (!tab) return;
  browserTabs.delete(String(id));
  try { mainWindow?.contentView.removeChildView(tab.view); } catch {}
  try { tab.view.webContents.close(); } catch {}
  if (activeBrowserTabId === id) activeBrowserTabId = browserTabs.keys().next().value || null;
  if (!browserTabs.size) createBrowserTab();
  setBrowserViewBounds(browserVisible ? lastBrowserBounds : null);
  sendBrowserState();
}
function createPointerOverlay() {
  if (pointerOverlay || !mainWindow) return;
  const display = screen.getPrimaryDisplay();
  pointerOverlay = new BrowserWindow({
    x: display.bounds.x, y: display.bounds.y,
    width: display.bounds.width, height: display.bounds.height,
    frame: false, transparent: true, backgroundColor: "#00000000",
    resizable: false, movable: false, minimizable: false, maximizable: false,
    focusable: false, skipTaskbar: true, hasShadow: false,
    alwaysOnTop: true, show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true, nodeIntegration: false, sandbox: true,
    },
  });
  pointerOverlay.setIgnoreMouseEvents(true, {forward:true});
  pointerOverlay.setAlwaysOnTop(true, "floating");
  pointerOverlay.setVisibleOnAllWorkspaces(true, {visibleOnFullScreen:true});
  pointerOverlay.loadFile(path.join(__dirname, "cursor.html")).then(() => pointerOverlay?.showInactive()).catch(() => {});
  pointerFileOffset = 0;
  try { pointerFileOffset = fs.statSync(path.join(process.env.LOCALAPPDATA || app.getPath("userData"), "KxkoControlDeck", "agent_runtime.jsonl")).size; } catch {}
  pointerPollTimer = setInterval(readPointerEvents, 90);
  pointerOverlay.on("closed", () => { pointerOverlay = null; });
}
function readPointerEvents() {
  if (!pointerOverlay || pointerOverlay.isDestroyed()) return;
  const file = path.join(process.env.LOCALAPPDATA || app.getPath("userData"), "KxkoControlDeck", "agent_runtime.jsonl");
  let fd;
  try {
    const stat = fs.statSync(file);
    if (stat.size < pointerFileOffset) pointerFileOffset = 0;
    const length = Math.min(256 * 1024, Math.max(0, stat.size - pointerFileOffset));
    if (!length) return;
    fd = fs.openSync(file, "r");
    const buffer = Buffer.alloc(length);
    const count = fs.readSync(fd, buffer, 0, length, pointerFileOffset);
    pointerFileOffset += count;
    const display = screen.getPrimaryDisplay();
    const scale = display.scaleFactor || 1;
    for (const line of buffer.subarray(0,count).toString("utf8").split("\n")) {
      if (!line) continue;
      try {
        const event = JSON.parse(line);
        if (event.kind !== "pointer") continue;
        pointerOverlay.webContents.send("kxko:pointer-event", {
          x: Number(event.x) / scale - display.bounds.x,
          y: Number(event.y) / scale - display.bounds.y,
          action: event.action, button: event.button, summary: event.summary,
        });
      } catch {}
    }
  } catch {} finally { if (fd !== undefined) try { fs.closeSync(fd); } catch {} }
}

function writeDesktopAppMarker() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const stateDir = path.join(process.env.LOCALAPPDATA || app.getPath("userData"), "KxkoControlDeck");
  const pids = [...new Set([process.pid, mainWindow.webContents.getOSProcessId()].filter(Number.isInteger))];
  try {
    fs.mkdirSync(stateDir, {recursive:true});
    fs.writeFileSync(path.join(stateDir, "desktop_app.json"), JSON.stringify({
      pid: process.pid, pids, executable: process.execPath, started_at: Date.now()
    }), "utf8");
  } catch {}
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
  mainWindow.webContents.once("did-finish-load", () => {
    writeDesktopAppMarker();
    startBrowserCommandPolling();
  });
  writeDesktopAppMarker();
  mainWindow.on("closed", () => {
    mainWindow = null;
    if (pointerPollTimer) clearInterval(pointerPollTimer);
    if (browserCommandPollTimer) clearInterval(browserCommandPollTimer);
    pointerPollTimer = null; browserCommandPollTimer = null;
    try {
      const statePath = path.join(process.env.LOCALAPPDATA || app.getPath("userData"), "KxkoControlDeck", "desktop_app.json");
      const state = JSON.parse(fs.readFileSync(statePath, "utf8"));
      if (state.pid === process.pid) fs.unlinkSync(statePath);
    } catch {}
    if (pointerOverlay && !pointerOverlay.isDestroyed()) pointerOverlay.close();
    pointerOverlay = null;
    for (const tab of browserTabs.values()) { try { tab.view.webContents.close(); } catch {} }
    browserTabs.clear();
  });
}



function sleep(milliseconds) {
  return new Promise(resolve => setTimeout(resolve, milliseconds));
}
async function inspectVisibleBrowserPage(contents) {
  return contents.executeJavaScript(`(() => {
    const visible = element => {
      const rect = element.getBoundingClientRect();
      const style = window.getComputedStyle(element);
      return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
    };
    const label = element => String(
      element.innerText || element.value || element.getAttribute("aria-label") || element.title || ""
    ).replace(/\\s+/g, " ").trim().slice(0, 120);
    const buttons = Array.from(document.querySelectorAll(
      'button:not([disabled]), a[href], [role="button"], input[type="button"]:not([disabled])'
    )).filter(visible).slice(0, 80).map(element => ({
      label: label(element),
      tag: element.tagName.toLowerCase(),
      type: String(element.getAttribute("type") || ""),
      disabled: Boolean(element.disabled),
      href: element.tagName.toLowerCase() === "a" ? String(element.getAttribute("href") || "").slice(0, 500) : ""
    })).filter(item => item.label);
    return {
      success: true,
      title: String(document.title || "").slice(0, 240),
      url: location.href.slice(0, 1500),
      text: String(document.body?.innerText || "").slice(0, 12000),
      buttons,
      source_untrusted: true
    };
  })()`);
}
async function clickVisibleBrowserTarget(contents, target) {
  const targetLiteral = JSON.stringify(String(target || ""));
  const match = await contents.executeJavaScript(`(() => {
    const target = ${targetLiteral}.trim().toLocaleLowerCase();
    const visible = element => {
      const rect = element.getBoundingClientRect();
      const style = window.getComputedStyle(element);
      return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
    };
    const label = element => String(
      element.innerText || element.value || element.getAttribute("aria-label") || element.title || ""
    ).replace(/\\s+/g, " ").trim().slice(0, 160);
    const candidates = Array.from(document.querySelectorAll(
      'button:not([disabled]), a[href], [role="button"], input[type="button"]:not([disabled])'
    )).filter(visible);
    const exact = candidates.filter(element => label(element).toLocaleLowerCase() === target);
    const matches = exact.length ? exact : candidates.filter(element => label(element).toLocaleLowerCase().includes(target));
    if (!matches.length) return {success:false, error:"No visible button or link matches that label."};
    if (matches.length > 1) return {
      success:false, ambiguous:true, error:"More than one visible element matches. Choose a more specific label.",
      candidates:matches.slice(0,12).map(element=>label(element)).filter(Boolean)
    };
    const element = matches[0];
    const text = label(element);
    const tag = element.tagName.toLowerCase();
    const type = String(element.getAttribute("type") || "").toLowerCase();
    const href = tag === "a" ? String(element.getAttribute("href") || "") : "";
    const dangerous = /\\b(pay|payment|purchase|buy|checkout|order|delete|remove|submit|send|confirm|publish|post|transfer|sign\\s?in|log\\s?in|log\\s?out|authorize|subscribe|password|credential|bank)\\b/i;
    if (dangerous.test(text) || dangerous.test(href)) return {
      success:false, blocked:true, error:"This control may submit data or perform a sensitive action, so Kxko will not click it."
    };
    if (type === "submit" || element.hasAttribute("formaction") ||
        (tag === "button" && type !== "button" && element.closest("form"))) {
      return {success:false, blocked:true, error:"Form submission controls are not available through the visible test tool."};
    }
    const rect = element.getBoundingClientRect();
    return {
      success:true, label:text, tag, type,
      x:Math.round(rect.left + rect.width/2),
      y:Math.round(rect.top + rect.height/2),
      href:href.slice(0,500)
    };
  })()`);
  if (!match || !match.success) return match || {success:false,error:"The page did not return a click target."};

  const x = Math.max(0, Math.round(match.x));
  const y = Math.max(0, Math.round(match.y));
  const pointerScript = `(() => {
    const x=${x}, y=${y};
    let pointer=document.getElementById("__kxko_visible_test_pointer");
    if(!pointer){
      pointer=document.createElement("div");
      pointer.id="__kxko_visible_test_pointer";
      pointer.setAttribute("aria-hidden","true");
      pointer.style.cssText="position:fixed;left:0;top:0;width:26px;height:26px;border:2px solid #d8f36a;border-radius:50%;background:radial-gradient(circle,#d8f36a 0 3px,transparent 4px);box-shadow:0 0 10px 3px #d8f36a,0 0 28px 8px #d8f36a66;pointer-events:none!important;z-index:2147483647;transition:transform 420ms cubic-bezier(.18,.75,.22,1),opacity 220ms;opacity:0.98;";
      document.documentElement.appendChild(pointer);
    }
    pointer.style.opacity="1";
    pointer.style.transform="translate("+(x-13)+"px,"+(y-13)+"px)";
    try{pointer.animate([{scale:"0.75"},{scale:"1.18"},{scale:"1"}],{duration:480,easing:"ease-out"});}catch{}
    clearTimeout(window.__kxkoPointerHideTimer);
    window.__kxkoPointerHideTimer=setTimeout(()=>{if(pointer)pointer.style.opacity="0.35";},1800);
    return true;
  })()`;
  await contents.executeJavaScript(pointerScript);
  contents.sendInputEvent({type:"mouseMove",x,y});
  await sleep(320);
  contents.sendInputEvent({type:"mouseDown",x,y,button:"left",clickCount:1});
  contents.sendInputEvent({type:"mouseUp",x,y,button:"left",clickCount:1});
  await sleep(650);
  let after = null;
  let afterNote = "";
  try {
    after = await inspectVisibleBrowserPage(contents);
  } catch (error) {
    // Navigation can destroy the old document execution context after a valid click.
    afterNote = "The page changed while the click was being processed.";
  }
  return {
    success:true,
    clicked:{label:match.label,tag:match.tag,href:match.href||""},
    click_point:{x,y},
    after:after ? {title:after.title,url:after.url,text:String(after.text||"").slice(0,5000)} : null,
    note:afterNote,
    source_untrusted:true
  };
}
async function executeVisibleBrowserAction(command) {
  try {
    if (!activeBrowserTab()) {
      if (!browserVisible) createBrowserTab("https://www.google.com");
      else return {success:false,error:"No browser tab is currently available."};
    }
    const tab = activeBrowserTab();
    if (!browserVisible || !lastBrowserBounds) {
      return {success:false,error:"The browser dock is not visible yet. Open it and retry."};
    }
    const contents = tab.view.webContents;
    const deadline = Date.now() + 12000;
    while (tab.loading && Date.now() < deadline) await sleep(200);
    if (!contents.getURL() || contents.getURL() === "about:blank") {
      return {success:false,error:"No website is open. Ask Kxko to open the website first."};
    }
    if (command.action === "inspect") return await inspectVisibleBrowserPage(contents);
    if (command.action === "click") return await clickVisibleBrowserTarget(contents, command.target);
    return {success:false,error:"Unsupported visible browser action."};
  } catch (error) {
    return {success:false,error:String(error.message || error).slice(0,500)};
  }
}

async function pollDesktopBrowserCommand() {
  if (!mainWindow || mainWindow.isDestroyed() || browserCommandPollBusy) return;
  browserCommandPollBusy = true;
  try {
    const response = await controlRequest("/api/chat/browser/command");
    const command = response.ok ? response.data.command : null;
    if (!command || !command.id || command.id === lastBrowserCommandId) return;
    if (Number(command.created_epoch || 0) * 1000 < desktopAppStartedAt) return;
    lastBrowserCommandId = command.id;
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
    if (command.kind === "action") {
      mainWindow.webContents.send("kxko:browser-open-request", {kind:"browser_action"});
      await sleep(450);
      const result = await executeVisibleBrowserAction(command);
      await controlRequest("/api/chat/browser/result", "POST", {id:command.id, result});
      return;
    }
    mainWindow.webContents.send("kxko:browser-open-request", command);
  } finally {
    browserCommandPollBusy = false;
  }
}
function startBrowserCommandPolling() {
  if (browserCommandPollTimer) clearInterval(browserCommandPollTimer);
  browserCommandPollTimer = setInterval(pollDesktopBrowserCommand, 1200);
  pollDesktopBrowserCommand();
}

ipcMain.handle("kxko:browser-layout", (_event, payload = {}) => {
  browserVisible = payload.visible === true;
  lastBrowserBounds = payload.bounds || null;
  if (browserVisible && !activeBrowserTab()) createBrowserTab();
  if (browserVisible) setBrowserViewBounds(payload.bounds);
  else setBrowserViewBounds(null);
  sendBrowserState();
  return {ok:true};
});
ipcMain.handle("kxko:browser-navigate", async (_event, value) => {
  try {
    const tab = activeBrowserTab() || createBrowserTab();
    const url = normaliseBrowserUrl(value);
    tab.url = url; tab.loading = true; tab.view.webContents.loadURL(url).catch(() => {});
    sendBrowserState();
    return {ok:true,url};
  } catch (error) { return {ok:false,error:String(error.message || error)}; }
});
ipcMain.handle("kxko:browser-new-tab", (_event, value) => {
  try { return {ok:true,tab:browserTabState(createBrowserTab(value || "https://www.google.com"))}; }
  catch (error) { return {ok:false,error:String(error.message || error)}; }
});
ipcMain.handle("kxko:browser-select-tab", (_event, id) => {
  if (!browserTabs.has(String(id))) return {ok:false,error:"Browser tab not found."};
  activeBrowserTabId = String(id);
  const tab = activeBrowserTab();
  setBrowserViewBounds(browserVisible ? lastBrowserBounds : null);
  sendBrowserState();
  return {ok:true};
});
ipcMain.handle("kxko:browser-close-tab", (_event, id) => { closeBrowserTab(String(id)); return {ok:true}; });
ipcMain.handle("kxko:browser-back", () => { const tab=activeBrowserTab(); if(tab?.view.webContents.canGoBack()) tab.view.webContents.goBack(); return {ok:true}; });
ipcMain.handle("kxko:browser-forward", () => { const tab=activeBrowserTab(); if(tab?.view.webContents.canGoForward()) tab.view.webContents.goForward(); return {ok:true}; });
ipcMain.handle("kxko:browser-reload", () => { activeBrowserTab()?.view.webContents.reload(); return {ok:true}; });
let lastBrowserBounds = null;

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

ipcMain.handle("kxko:integrations", async () => {
  const result = await controlRequest("/api/chat/integrations");
  return result.ok ? {ok:true,integrations:result.data.integrations || {}} : result;
});
ipcMain.handle("kxko:integration-connect", async (_event, provider, token) => {
  return controlRequest("/api/chat/integrations/" + encodeURIComponent(provider) + "/connect", "POST", {token});
});
ipcMain.handle("kxko:integration-disconnect", async (_event, provider) => {
  return controlRequest("/api/chat/integrations/" + encodeURIComponent(provider) + "/disconnect", "POST", {});
});
ipcMain.handle("kxko:set-launch-at-login", (_event, enabled) => {
  if (typeof enabled !== "boolean") return {ok:false,error:"Expected a boolean startup setting."};
  if (process.platform !== "win32") return {ok:false,error:"Automatic startup is currently supported on Windows only."};
  if (!app.isPackaged) {
    return enabled
      ? {ok:false,error:"Install the packaged Kxko app to enable Windows startup."}
      : {ok:true,openAtLogin:false,unsupported:true};
  }
  try {
    app.setLoginItemSettings({openAtLogin:enabled});
    return {ok:true,openAtLogin:app.getLoginItemSettings().openAtLogin};
  } catch (error) {
    return {ok:false,error:"Could not update Windows startup: "+String(error.message||error).slice(0,160)};
  }
});
ipcMain.handle("kxko:google-connect", async (_event, clientId, clientSecret) => {
  const result = await controlRequest("/api/chat/integrations/google/start", "POST", {
    client_id: String(clientId || "").trim(),
    client_secret: String(clientSecret || "").trim()
  });
  if (!result.ok) return result;
  const authorizationUrl = result.data?.result?.authorization_url;
  try {
    const parsed = new URL(authorizationUrl);
    if (parsed.protocol !== "https:" || parsed.hostname !== "accounts.google.com") {
      return {ok:false,error:"Google returned an unexpected authorization URL."};
    }
    await shell.openExternal(parsed.toString());
    return {ok:true,result:result.data.result};
  } catch {
    return {ok:false,error:"Could not start Google sign-in."};
  }
});
ipcMain.handle("kxko:media-action", async (_event, action) => {
  return controlRequest("/api/action", "POST", {action});
});
ipcMain.handle("kxko:amazon-music-action", async (_event, action) => {
  return controlRequest("/api/chat/integrations/amazon_music/action", "POST", {action});
});
ipcMain.handle("kxko:configuration-read", () => controlRequest("/api/chat/configuration"));
ipcMain.handle("kxko:configuration-save", (_event, config) => controlRequest("/api/chat/configuration", "POST", {config}));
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
    personality: options.personality || "balanced",
    tone: options.tone || "adaptive",
    initiative: options.initiative || "normal",
    clarify: options.clarify !== false,
    formatting: options.formatting !== false,
    modelPreference: options.modelPreference || "automatic",
    confirmationPreference: options.confirmationPreference || "configured",
    responseLanguage: options.responseLanguage || "match",
    verifyActions: options.verifyActions !== false,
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
  createPointerOverlay();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (pointerPollTimer) clearInterval(pointerPollTimer);
  if (pointerOverlay && !pointerOverlay.isDestroyed()) pointerOverlay.close();
  pointerOverlay = null;
  for (const tab of browserTabs.values()) { try { tab.view.webContents.close(); } catch {} }
  browserTabs.clear();
  if (process.platform !== "darwin") app.quit();
});
