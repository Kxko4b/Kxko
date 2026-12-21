const appInfo = document.getElementById("app-version");
const title = document.getElementById("active-title");
const welcome = document.getElementById("welcome");
const messageList = document.getElementById("message-list");
const input = document.getElementById("message-input");
const conversations = document.getElementById("conversation-list");

if (window.kxkoDesktop?.getAppInfo) {
  window.kxkoDesktop.getAppInfo()
    .then(info => { appInfo.textContent = `Version ${info.version} · ${info.platform}`; })
    .catch(() => { appInfo.textContent = "Desktop shell"; });
}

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
    // The chat transport is intentionally not mocked. Once the local agent API
    // is connected, this will seed the real composer with the selected prompt.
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
  // Sending stays disabled until the authenticated local Kxko chat API exists.
});

document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    document.getElementById("new-chat").click();
  }
});
