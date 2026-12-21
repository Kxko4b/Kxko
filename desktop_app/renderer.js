const appInfo = document.getElementById("app-version");
const title = document.getElementById("active-title");
const welcome = document.getElementById("welcome");
const messageList = document.getElementById("message-list");
const input = document.getElementById("message-input");
const conversations = document.getElementById("conversation-list");
const connectionLabel = document.getElementById("connection-label");
const connectionDot = document.querySelector(".connection-dot");

function setConnection(label, state) {
  connectionLabel.textContent = label;
  connectionDot.dataset.state = state;
  connectionDot.title = label;
}

async function refreshAgentStatus() {
  if (!window.kxkoDesktop?.getAgentStatus) return;
  const result = await window.kxkoDesktop.getAgentStatus();
  if (!result.ok) {
    setConnection("Agent API offline", "offline");
    return;
  }
  const status = result.status || {};
  if (status.agent_running) {
    setConnection("Kxko online", "online");
  } else {
    setConnection("Kxko connected · agent stopped", "idle");
  }
}

if (window.kxkoDesktop?.getAppInfo) {
  window.kxkoDesktop.getAppInfo()
    .then(info => { appInfo.textContent = `Version ${info.version} · ${info.platform}`; })
    .catch(() => { appInfo.textContent = "Desktop shell"; });
}

setConnection("Connecting to Kxko…", "connecting");
refreshAgentStatus();
setInterval(refreshAgentStatus, 5000);

document.getElementById("new-chat").addEventListener("click", () => {
  title.textContent = "New chat";
  welcome.hidden = false;
  messageList.hidden = true;
  messageList.replaceChildren();
  document.querySelectorAll(".conversation-item").forEach(item => item.classList.remove("selected"));
});

document.getElementById("clear-history").addEventListener("click", () => {
  conversations.innerHTML = '<div class="empty-history">Your conversations will appear here.</div>';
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

document.getElementById("composer").addEventListener("submit", event => {
  event.preventDefault();
});

document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    document.getElementById("new-chat").click();
  }
});
