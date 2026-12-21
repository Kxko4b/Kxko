const appInfo = document.getElementById("app-version");
const title = document.getElementById("active-title");
const welcome = document.getElementById("welcome");
const messageList = document.getElementById("message-list");
const input = document.getElementById("message-input");
const conversations = document.getElementById("conversation-list");
const composer = document.getElementById("composer");
const sendButton = composer.querySelector(".send-btn");
const connectionLabel = document.getElementById("connection-label");
const connectionDot = document.querySelector(".connection-dot");
const modelLabel = document.getElementById("model-label");
const attachmentPreview = document.getElementById("attachment-preview");
const pendingAttachments = [];
let activeConversationId = null;
let activeConversationTitle = "New chat";
let pollTimer = null;
let busy = false;
let requestPending = false;
let liveProgressEvents = [];
const CHAT_SETTINGS_KEY = 'kxko-chat-settings-v2';
const DEFAULT_CHAT_SETTINGS = {answerStyle:'balanced',contextDepth:'normal',examples:true,accuracy:true};
function getChatSettings(){try{return {...DEFAULT_CHAT_SETTINGS,...JSON.parse(localStorage.getItem(CHAT_SETTINGS_KEY)||'{}')}}catch{return {...DEFAULT_CHAT_SETTINGS}}}
function loadChatSettings(){const s=getChatSettings();document.getElementById('setting-answer-style').value=s.answerStyle;document.getElementById('setting-context-depth').value=s.contextDepth;document.getElementById('setting-examples').checked=s.examples;document.getElementById('setting-accuracy').checked=s.accuracy}
function saveChatSettings(){localStorage.setItem(CHAT_SETTINGS_KEY,JSON.stringify({answerStyle:document.getElementById('setting-answer-style').value,contextDepth:document.getElementById('setting-context-depth').value,examples:document.getElementById('setting-examples').checked,accuracy:document.getElementById('setting-accuracy').checked}))}
let lastMessageSignature = "";
let lastRuntimeSignature = "";

function setConnection(label, state) {
  connectionLabel.textContent = label;
  connectionDot.dataset.state = state;
  connectionDot.title = label;
}
function make(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}
function addMessage(message) {
  const node = make("article", "chat-message " + (message.role === "user" ? "from-user" : "from-assistant"));
  node.append(make("div", "message-role", message.role === "user" ? "You" : "Kxko"));
  node.append(make("div", "message-body", message.body || ""));
  messageList.append(node);
}
function renderMessages(items) {
  const signature = items.map(item => item.id).join("|");
  if (signature === lastMessageSignature) return;
  lastMessageSignature = signature;
  messageList.replaceChildren();
  for (const item of items) addMessage(item);
  const last = items[items.length - 1];
  if (requestPending && last?.role === 'user') renderInlineProgress();
  if (last?.role === 'assistant') requestPending = false;
  messageList.scrollTop = messageList.scrollHeight;
  welcome.hidden = items.length > 0;
  messageList.hidden = items.length === 0;
}
async function refreshMessages() {
  if (!activeConversationId || busy) return;
  const result = await window.kxkoDesktop.getMessages(activeConversationId);
  if (!result.ok) {
    setConnection(result.error || "Chat connection lost", "offline");
    return;
  }
  renderMessages(result.messages || []);
  if ((result.messages || []).some(item => item.role === "assistant")) setConnection("Kxko online", "online");
  else if (requestPending) renderInlineProgress();
}
async function refreshAgentStatus() {
  const result = await window.kxkoDesktop.getAgentStatus();
  if (!result.ok) {
    setConnection(result.error || "Agent API offline", "offline");
    input.disabled = true;
    sendButton.disabled = true;
    return;
  }
  const status = result.status || {};
  const running = Boolean(status.agent_running);
  setConnection(running ? "Kxko online" : "API connected · agent stopped", running ? "online" : "idle");
  input.disabled = false;
  sendButton.disabled = false;
}
async function loadConversations() {
  const result = await window.kxkoDesktop.getConversations();
  if (!result.ok) return;
  conversations.replaceChildren();
  if (!(result.conversations || []).length) {
    conversations.append(make("div", "empty-history", "Your conversations will appear here."));
    return;
  }
  for (const item of result.conversations) {
    const button = make("button", "conversation-item" + (item.id === activeConversationId ? " selected" : ""), item.title || "New chat");
    button.addEventListener("click", () => { switchView("chats"); openConversation(item.id, item.title); });
    conversations.append(button);
  }
}
async function openConversation(id, name) {
  activeConversationId = id;
  activeConversationTitle = name || "Chat";
  title.textContent = activeConversationTitle;
  await loadConversations();
  lastMessageSignature = "";
  await refreshMessages();
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(refreshMessages, 1500);
}
async function createConversation() {
  switchView("chats");
  const result = await window.kxkoDesktop.createConversation("New chat");
  if (!result.ok) { setConnection(result.error || "Could not create conversation", "offline"); return; }
  await openConversation(result.conversation.id, result.conversation.title);
  input.focus();
}
function renderAttachmentPreview() {
  attachmentPreview.replaceChildren();
  attachmentPreview.hidden = pendingAttachments.length === 0;
  for (let i = 0; i < pendingAttachments.length; i++) {
    const item = pendingAttachments[i];
    const card = make("div", "attachment-chip");
    const img = document.createElement("img");
    img.src = "data:" + item.mime + ";base64," + item.data;
    img.alt = item.name;
    const name = make("span", "", item.name);
    const remove = make("button", "remove-attachment", "×");
    remove.type = "button";
    remove.title = "Remove image";
    remove.addEventListener("click", () => { pendingAttachments.splice(i, 1); renderAttachmentPreview(); });
    card.append(img, name, remove);
    attachmentPreview.append(card);
  }
}
async function attachImages() {
  const result = await window.kxkoDesktop.pickImages();
  if (!result.ok) { setConnection(result.error || "Could not attach images", "offline"); return; }
  for (const item of result.attachments || []) {
    if (pendingAttachments.length >= 4) break;
    if (!pendingAttachments.some(existing => existing.name === item.name && existing.size === item.size)) pendingAttachments.push(item);
  }
  renderAttachmentPreview();
}
function renderInlineProgress(){const old=messageList.querySelector('.inline-progress');if(old)old.remove();const card=make('section','inline-progress');const head=make('div','inline-progress-heading');head.append(make('span','progress-glow','✦'),make('strong','','Kxko is working'));card.append(head,make('p','inline-progress-note','Live progress · the final answer will appear here when ready.'));const list=make('div','inline-progress-items');const events=liveProgressEvents.slice(-5);for(const e of events){const row=make('div','inline-progress-item');row.append(make('span','progress-tick',e.outcome==='failed'?'!':'·'),make('span','',e.summary||e.action||e.model||'Working'));list.append(row)}if(!events.length)list.append(make('div','inline-progress-item','Reading the request and preparing the next step…'));card.append(list);messageList.append(card)}
async function sendCurrentMessage() {
  const body = input.value.trim();
  if ((!body && !pendingAttachments.length) || busy) return;
  if (!activeConversationId) {
    const result = await window.kxkoDesktop.createConversation(body.slice(0, 72) || "Image analysis");
    if (!result.ok) { setConnection(result.error || "Could not create conversation", "offline"); return; }
    await openConversation(result.conversation.id, result.conversation.title);
  }
  busy = true;
  requestPending = true;
  const attachments = pendingAttachments.splice(0, pendingAttachments.length);
  const names = attachments.map(item => item.name);
  input.value = "";
  input.style.height = "auto";
  renderAttachmentPreview();
  sendButton.disabled = true;
  try {
    const result = await window.kxkoDesktop.sendMessage(activeConversationId, body, {
      mode: document.getElementById("mode-select").value,
      effort: document.getElementById("effort-select").value,
      ...getChatSettings(),
      attachments
    });
    if (!result.ok) {
      input.value = body;
      pendingAttachments.push(...attachments);
      renderAttachmentPreview();
      setConnection(result.error || "Message could not be sent", "offline");
      return;
    }
    activeConversationTitle = body.slice(0, 72) || "Image analysis";
    title.textContent = activeConversationTitle;
    await loadConversations();
    lastMessageSignature = "";
    await refreshMessages();
    setConnection("Request queued for Kxko", "online");
    messageList.hidden = false; welcome.hidden = true; renderInlineProgress();
    if (names.length) document.getElementById("steps-details").open = true;
  } finally {
    busy = false;
    sendButton.disabled = false;
    input.focus();
  }
}
function renderRuntime(result) {
  if (!result.ok) return;
  const runtime = result.runtime || {};
  const events = result.events || [];
  liveProgressEvents = events.filter(item => ["step","plan","model"].includes(item.kind)).slice(-8);
  if (requestPending && activeConversationId && !busy) renderInlineProgress();
  const model = runtime.model && runtime.provider
    ? runtime.provider + " / " + runtime.model
    : runtime.model || (result.configured_models?.local ? "Live model not reported · local fallback " + result.configured_models.local : "waiting for telemetry");
  const modelState = runtime.outcome === "started" ? "Working" : "Last used";
  modelLabel.textContent = modelState + ": " + model + (runtime.outcome ? " · " + runtime.outcome : "");
  const signature = JSON.stringify([runtime.updated_at, runtime.plan, runtime.current_step, events.length, runtime.model]);
  if (signature === lastRuntimeSignature) return;
  lastRuntimeSignature = signature;

  const planNode = document.getElementById("thinking-content");
  const planEvent = [...events].reverse().find(item => item.kind === "plan" && item.summary);
  const planText = runtime.plan || (planEvent && planEvent.summary) || "No plan summary has been published yet. When a task begins, concise progress notes appear here.";
  planNode.textContent = planText;

  const steps = events.filter(item => item.kind === "step").slice(-40).reverse();
  const stepList = document.getElementById("step-list");
  stepList.replaceChildren();
  document.getElementById("step-count").textContent = steps.length ? steps.length + " recorded actions" : "No active steps";
  if (!steps.length) stepList.append(make("li", "muted-step", "Tool actions and inspections will appear here."));
  for (const item of steps) {
    const li = document.createElement("li");
    li.className = "step-item " + (item.outcome || "unknown");
    const heading = make("strong", "", item.summary || item.action || "Agent step");
    const meta = make("small", "", [item.action, item.target, item.outcome, item.time].filter(Boolean).join(" · "));
    li.append(heading, meta);
    if (item.detail) li.append(make("p", "", item.detail));
    stepList.append(li);
  }
  const configured = result.configured_models || {};
  document.getElementById("settings-runtime").textContent =
    "Last live provider/model: " + (runtime.provider || "not reported") + " / " + (runtime.model || "not reported") +
    "\nConfigured local: " + (configured.local || "unknown") +
    "\nConfigured coding: " + (configured.coding || "unknown") +
    "\nConfigured decision: " + (configured.decision || "unknown") +
    "\nLast model status: " + (runtime.outcome || "not reported") +
    "\nLast update: " + (runtime.updated_at || "not reported");
}
async function refreshRuntime() {
  const result = await window.kxkoDesktop.getRuntime();
  renderRuntime(result);
}
async function loadProjects() {
  const result = await window.kxkoDesktop.getProjects();
  const list = document.getElementById("project-list");
  list.replaceChildren();
  if (!result.ok) { list.append(make("div", "empty-card", result.error || "Projects unavailable.")); return; }
  if (!(result.projects || []).length) { list.append(make("div", "empty-card", "The workspace is empty. Projects created by Kxko will appear here.")); return; }
  for (const item of result.projects) {
    const card = make("article", "project-card");
    card.append(make("div", "project-icon", item.kind === "folder" ? "▦" : "▤"));
    card.append(make("strong", "", item.name));
    card.append(make("small", "", item.kind + " · " + item.path));
    if (item.updated_at) card.append(make("small", "muted-meta", "Updated " + new Date(item.updated_at).toLocaleString()));
    list.append(card);
  }
}
async function loadActivity() {
  const result = await window.kxkoDesktop.getAgentActivity();
  const list = document.getElementById("activity-list");
  list.replaceChildren();
  if (!result.ok) { list.append(make("div", "empty-card", result.error || "Activity unavailable.")); return; }
  const items = result.items || [];
  if (!items.length) { list.append(make("div", "empty-card", "No tool activity has been recorded yet. Start a task and its tool calls will appear here.")); return; }
  for (const item of items) {
    const card = make("article", "activity-card");
    card.append(make("div", "activity-title", item.summary || item.tool_name || "Tool action"));
    card.append(make("small", "", [item.tool_name, item.time].filter(Boolean).join(" · ")));
    if (item.detail || item.output) card.append(make("p", "", item.detail || item.output));
    list.append(card);
  }
}
function switchView(view) {
  for (const section of document.querySelectorAll(".view")) section.hidden = section.id !== (view === "chats" ? "chat-view" : view + "-view");
  document.querySelectorAll(".nav-item").forEach(button => button.classList.toggle("active", button.dataset.view === view));
  title.textContent = view === "chats" ? activeConversationTitle : view[0].toUpperCase() + view.slice(1);
  if (view === "projects") loadProjects();
  if (view === "activity") loadActivity();
}
if (window.kxkoDesktop?.getAppInfo) {
  window.kxkoDesktop.getAppInfo().then(info => { appInfo.textContent = "Version " + info.version + " · " + info.platform; }).catch(() => { appInfo.textContent = "Desktop workspace"; });
}
document.getElementById("new-chat").addEventListener("click", createConversation);
document.getElementById("clear-history").addEventListener("click", async () => {
  activeConversationId = null;
  requestPending = false;
  activeConversationTitle = "New chat";
  title.textContent = activeConversationTitle;
  lastMessageSignature = "";
  messageList.replaceChildren();
  messageList.hidden = true;
  welcome.hidden = false;
  if (pollTimer) clearInterval(pollTimer);
  await loadConversations();
});
document.querySelectorAll(".nav-item").forEach(button => button.addEventListener("click", () => switchView(button.dataset.view)));
document.querySelectorAll("[data-prompt]").forEach(button => button.addEventListener("click", () => { input.value = button.dataset.prompt || ""; input.focus(); }));
document.getElementById("chat-search").addEventListener("input", event => {
  const query = event.target.value.trim().toLowerCase();
  document.querySelectorAll(".conversation-item").forEach(item => { item.hidden = !item.textContent.toLowerCase().includes(query); });
});
document.getElementById("attach-button").addEventListener("click", attachImages);
document.getElementById("refresh-projects").addEventListener("click", loadProjects);
document.getElementById("refresh-activity").addEventListener("click", loadActivity);
document.getElementById("settings-button").addEventListener("click", () => document.getElementById("settings-dialog").showModal());
document.getElementById("settings-refresh").addEventListener("click", refreshRuntime);
document.getElementById("settings-save").addEventListener("click",()=>{saveChatSettings();document.getElementById("settings-dialog").close();setConnection("Settings saved","online")});
document.getElementById("sidebar-toggle").addEventListener("click", () => document.getElementById("sidebar").classList.toggle("collapsed"));
composer.addEventListener("submit", event => { event.preventDefault(); sendCurrentMessage(); });
input.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); sendCurrentMessage(); }
});
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 180) + "px"; });
document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); createConversation(); }
});
loadChatSettings();
setConnection("Connecting to Kxko…", "connecting");
refreshAgentStatus();
refreshRuntime();
loadConversations();
setInterval(refreshAgentStatus, 5000);
setInterval(refreshRuntime, 2200);
