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

let activeConversationId = null;
let pollTimer = null;
let busy = false;
let lastMessageSignature = "";

function setConnection(label, state) {
  connectionLabel.textContent = label;
  connectionDot.dataset.state = state;
  connectionDot.title = label;
}

function addMessage(message) {
  const node = document.createElement("article");
  node.className = "chat-message " + (message.role === "user" ? "from-user" : "from-assistant");
  const label = document.createElement("div");
  label.className = "message-role";
  label.textContent = message.role === "user" ? "You" : "Kxko";
  const body = document.createElement("div");
  body.className = "message-body";
  body.textContent = message.body;
  node.append(label, body);
  messageList.append(node);
}

function renderMessages(items) {
  const signature = items.map(item => item.id).join("|");
  if (signature === lastMessageSignature) return;
  lastMessageSignature = signature;
  messageList.replaceChildren();
  for (const item of items) addMessage(item);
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
  renderMessages(result.messages);
  if (result.messages.some(item => item.role === "assistant")) {
    setConnection("Kxko online", "online");
  }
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
  setConnection(running ? "Kxko online" : "Kxko connected · agent stopped", running ? "online" : "idle");
  input.disabled = false;
  sendButton.disabled = false;
}

async function loadConversations() {
  const result = await window.kxkoDesktop.getConversations();
  if (!result.ok) return;
  conversations.replaceChildren();
  if (!result.conversations.length) {
    const empty = document.createElement("div");
    empty.className = "empty-history";
    empty.textContent = "Your conversations will appear here.";
    conversations.append(empty);
    return;
  }
  for (const item of result.conversations) {
    const button = document.createElement("button");
    button.className = "conversation-item" + (item.id === activeConversationId ? " selected" : "");
    button.textContent = item.title || "New chat";
    button.addEventListener("click", () => openConversation(item.id, item.title));
    conversations.append(button);
  }
}

async function openConversation(id, name) {
  activeConversationId = id;
  title.textContent = name || "Chat";
  await loadConversations();
  lastMessageSignature = "";
  await refreshMessages();
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(refreshMessages, 1500);
}

async function createConversation() {
  const result = await window.kxkoDesktop.createConversation("New chat");
  if (!result.ok) {
    setConnection(result.error || "Could not create conversation", "offline");
    return;
  }
  await openConversation(result.conversation.id, result.conversation.title);
  input.focus();
}

async function sendCurrentMessage() {
  const body = input.value.trim();
  if (!body || busy) return;
  if (!activeConversationId) {
    const result = await window.kxkoDesktop.createConversation(body.slice(0, 72));
    if (!result.ok) {
      setConnection(result.error || "Could not create conversation", "offline");
      return;
    }
    await openConversation(result.conversation.id, result.conversation.title);
  }
  busy = true;
  input.value = "";
  input.style.height = "auto";
  sendButton.disabled = true;
  try {
    const result = await window.kxkoDesktop.sendMessage(activeConversationId, body);
    if (!result.ok) {
      input.value = body;
      setConnection(result.error || "Message could not be sent", "offline");
      return;
    }
    title.textContent = body.slice(0, 72);
    welcome.hidden = true;
    messageList.hidden = false;
    lastMessageSignature = "";
    await loadConversations();
    await refreshMessages();
    setConnection("Message delivered to Kxko", "online");
  } finally {
    busy = false;
    sendButton.disabled = false;
    input.focus();
  }
}

if (window.kxkoDesktop?.getAppInfo) {
  window.kxkoDesktop.getAppInfo()
    .then(info => { appInfo.textContent = `Version ${info.version} · ${info.platform}`; })
    .catch(() => { appInfo.textContent = "Desktop shell"; });
}

document.getElementById("new-chat").addEventListener("click", createConversation);
document.getElementById("clear-history").addEventListener("click", async () => {
  activeConversationId = null;
  title.textContent = "New chat";
  lastMessageSignature = "";
  messageList.replaceChildren();
  messageList.hidden = true;
  welcome.hidden = false;
  if (pollTimer) clearInterval(pollTimer);
  await loadConversations();
});
document.querySelectorAll("[data-prompt]").forEach(button => {
  button.addEventListener("click", () => {
    input.value = button.dataset.prompt || "";
    input.focus();
  });
});
document.getElementById("chat-search").addEventListener("input", event => {
  const query = event.target.value.trim().toLowerCase();
  document.querySelectorAll(".conversation-item").forEach(item => {
    item.hidden = !item.textContent.toLowerCase().includes(query);
  });
});
composer.addEventListener("submit", event => {
  event.preventDefault();
  sendCurrentMessage();
});
input.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendCurrentMessage();
  }
});
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 180) + "px";
});
document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    createConversation();
  }
});

setConnection("Connecting to Kxko…", "connecting");
refreshAgentStatus();
loadConversations();
setInterval(refreshAgentStatus, 5000);
