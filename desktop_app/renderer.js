const appInfo = document.getElementById("app-version");
const title = document.getElementById("active-title");
const welcome = document.getElementById("welcome");
const chatView = document.getElementById("chat-view");
const chatScroll = document.getElementById("chat-scroll");
const browserView = document.getElementById("browser-view");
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
let requestStartedAt = 0;
let autoFollowChat = true;
const CHAT_SETTINGS_KEY = "kxko-desktop-settings-v3";
const DEFAULT_CHAT_SETTINGS = {
  answerStyle:"balanced", contextDepth:"normal", examples:true, accuracy:true,
  personality:"balanced", tone:"adaptive", initiative:"normal", clarify:true,
  formatting:true, modelPreference:"automatic", defaultEffort:"medium", defaultMode:"chat",
  theme:"dark", accent:"lime", animations:true, verifyActions:true, showProgress:true,
  confirmations:"configured", responseLanguage:"match", startView:"chats",
  launchAtLogin:false, sendOnEnter:true,
  browserSearch:"google", browserHome:"https://www.google.com", saveBrowserHistory:true,
};
function getChatSettings(){
  try{return {...DEFAULT_CHAT_SETTINGS,...JSON.parse(localStorage.getItem(CHAT_SETTINGS_KEY)||"{}")}}
  catch{return {...DEFAULT_CHAT_SETTINGS}}
}
function valueOf(id){return document.getElementById(id)?.value}
function checkedOf(id){return Boolean(document.getElementById(id)?.checked)}
function setValue(id,value){const el=document.getElementById(id);if(el)el.value=value}
function setChecked(id,value){const el=document.getElementById(id);if(el)el.checked=Boolean(value)}
function applyAppearance(settings=getChatSettings()){
  const theme=settings.theme||"dark";
  const resolved=theme==="system"
    ? (window.matchMedia?.("(prefers-color-scheme: dark)").matches?"dark":"light")
    : theme;
  document.documentElement.dataset.theme=resolved;
  document.documentElement.dataset.accent=settings.accent||"lime";
  document.documentElement.classList.toggle("reduced-motion",settings.animations===false);
}
function loadChatSettings(){
  const s=getChatSettings();
  for(const [id,key] of Object.entries({
    "setting-answer-style":"answerStyle","setting-context-depth":"contextDepth",
    "setting-personality":"personality","setting-tone":"tone","setting-initiative":"initiative",
    "setting-model-preference":"modelPreference","setting-default-effort":"defaultEffort",
    "setting-default-mode":"defaultMode","setting-confirmations":"confirmations",
    "setting-response-language":"responseLanguage","setting-start-view":"startView",
    "setting-theme":"theme","setting-accent":"accent",
    "setting-browser-search":"browserSearch","setting-browser-home":"browserHome"
  }))setValue(id,s[key]);
  for(const [id,key] of Object.entries({
    "setting-examples":"examples","setting-accuracy":"accuracy","setting-clarify":"clarify",
    "setting-formatting":"formatting","setting-verify-actions":"verifyActions",
    "setting-progress":"showProgress","setting-animations":"animations",
    "setting-launch-at-login":"launchAtLogin","setting-send-on-enter":"sendOnEnter",
    "setting-browser-history":"saveBrowserHistory"
  }))setChecked(id,s[key]);
  setValue("mode-select",s.defaultMode);
  setValue("effort-select",s.defaultEffort);
  applyAppearance(s);
  window.kxkoDesktop.setLaunchAtLogin?.(s.launchAtLogin).then?.(result=>{
    if(!result?.ok&&s.launchAtLogin)setConnection(result.error||"Could not enable Windows startup","idle");
  });
}
function saveChatSettings(){
  const s={
    answerStyle:valueOf("setting-answer-style"),contextDepth:valueOf("setting-context-depth"),
    examples:checkedOf("setting-examples"),accuracy:checkedOf("setting-accuracy"),
    personality:valueOf("setting-personality"),tone:valueOf("setting-tone"),
    initiative:valueOf("setting-initiative"),clarify:checkedOf("setting-clarify"),
    formatting:checkedOf("setting-formatting"),modelPreference:valueOf("setting-model-preference"),
    defaultEffort:valueOf("setting-default-effort"),defaultMode:valueOf("setting-default-mode"),
    confirmations:valueOf("setting-confirmations"),responseLanguage:valueOf("setting-response-language"),
    startView:valueOf("setting-start-view"),browserSearch:valueOf("setting-browser-search"),
    browserHome:valueOf("setting-browser-home"),saveBrowserHistory:checkedOf("setting-browser-history"),
    theme:valueOf("setting-theme"),
    accent:valueOf("setting-accent"),animations:checkedOf("setting-animations"),
    verifyActions:checkedOf("setting-verify-actions"),showProgress:checkedOf("setting-progress"),
    launchAtLogin:checkedOf("setting-launch-at-login"),sendOnEnter:checkedOf("setting-send-on-enter")
  };
  try {
    const homepage = new URL(s.browserHome);
    if (!["http:","https:"].includes(homepage.protocol) || homepage.username || homepage.password) {
      throw new Error("Use an HTTP or HTTPS homepage without embedded credentials.");
    }
    s.browserHome = homepage.toString();
  } catch (error) {
    setConnection(error.message || "Enter a valid browser homepage URL","idle");
    return;
  }
  localStorage.setItem(CHAT_SETTINGS_KEY,JSON.stringify(s));
  setValue("mode-select",s.defaultMode);setValue("effort-select",s.defaultEffort);applyAppearance(s);
  window.kxkoDesktop.setLaunchAtLogin?.(s.launchAtLogin).then?.(result=>{
    if(!result?.ok&&s.launchAtLogin)setConnection(result.error||"Could not enable Windows startup","idle");
  });
}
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
function renderInlineMarkdown(parent, source) {
  const pattern = /(\[([^\]]+)\]\((https?:\/\/[^\s)]+)\))|(!\[([^\]]*)\]\((https?:\/\/[^\s)]+)\))|(\*\*(.+?)\*\*)|(\*([^*]+)\*)|(~~(.+?)~~)|(\x60([^\x60]+)\x60)|(https?:\/\/[^\s<>]+)/g;
  let cursor = 0, match;
  while ((match = pattern.exec(source)) !== null) {
    if (match.index > cursor) parent.append(document.createTextNode(source.slice(cursor, match.index)));
    const linkUrl = match[3], imageUrl = match[6], bareUrl = match[15];
    if (linkUrl || bareUrl) {
      const href = linkUrl || bareUrl;
      try {
        const parsed = new URL(href);
        if (!["https:", "http:"].includes(parsed.protocol) || parsed.username || parsed.password) throw new Error("unsafe URL");
        const link = document.createElement("a");
        link.href = parsed.href;
        link.textContent = match[2] || bareUrl;
        link.rel = "noopener noreferrer";
        link.addEventListener("click", event => {
          event.preventDefault();
          openBrowserDock();
          setValue("browser-address", parsed.href);
          window.kxkoDesktop.browserNavigate(parsed.href);
        });
        parent.append(link);
      } catch { parent.append(document.createTextNode(match[0])); }
    } else if (imageUrl) {
      try {
        const parsed = new URL(imageUrl);
        if (parsed.protocol !== "https:" || parsed.username || parsed.password) throw new Error("unsafe image");
        const img = document.createElement("img");
        img.src = parsed.href;
        img.alt = match[5] || "Attached image";
        img.loading = "lazy";
        img.referrerPolicy = "no-referrer";
        img.className = "markdown-image";
        parent.append(img);
      } catch { parent.append(document.createTextNode(match[0])); }
    } else if (match[8]) {
      const strong = document.createElement("strong");
      strong.textContent = match[8];
      parent.append(strong);
    } else if (match[10]) {
      const em = document.createElement("em");
      em.textContent = match[10];
      parent.append(em);
    } else if (match[11]) {
      const del = document.createElement("del");
      del.textContent = match[12];
      parent.append(del);
    } else if (match[13]) {
      const code = document.createElement("code");
      code.className = "inline-code";
      code.textContent = match[14];
      parent.append(code);
    }
    cursor = pattern.lastIndex;
  }
  if (cursor < source.length) parent.append(document.createTextNode(source.slice(cursor)));
}
function markdownTableCells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(cell => cell.trim());
}
function isMarkdownTableSeparator(line) {
  const cells = markdownTableCells(line);
  return cells.length > 0 && cells.every(cell => /^:?-{3,}:?$/.test(cell));
}
function renderMarkdown(container, source) {
  const lines = String(source || "").replace(/\r\n/g, "\n").split("\n");
  const fence = String.fromCharCode(96).repeat(3);
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index++; continue; }
    if (line.trimStart().startsWith(fence)) {
      const language = line.trim().slice(fence.length).trim().slice(0, 40);
      index++;
      const codeLines = [];
      while (index < lines.length && !lines[index].trimStart().startsWith(fence)) codeLines.push(lines[index++]);
      if (index < lines.length) index++;
      const block = make("section", "markdown-code-block");
      const header = make("div", "markdown-code-header");
      header.append(make("span", "", language || "Code"));
      const copy = make("button", "", "Copy");
      copy.type = "button";
      const codeText = codeLines.join("\n");
      copy.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(codeText);
          copy.textContent = "Copied";
          setTimeout(() => { copy.textContent = "Copy"; }, 1200);
        } catch { copy.textContent = "Unavailable"; }
      });
      header.append(copy);
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = codeText;
      if (language) code.dataset.language = language;
      pre.append(code);
      block.append(header, pre);
      container.append(block);
      continue;
    }
    const heading = line.match(/^ {0,3}(#{1,4})\s+(.+)$/);
    if (heading) {
      const el = document.createElement("h" + heading[1].length);
      renderInlineMarkdown(el, heading[2].replace(/\s+#+\s*$/, ""));
      container.append(el);
      index++;
      continue;
    }
    if (/^ {0,3}(---+|___+|\*\*\*+)\s*$/.test(line)) {
      container.append(document.createElement("hr"));
      index++;
      continue;
    }
    if (/^ {0,3}>\s?/.test(line)) {
      const quote = document.createElement("blockquote");
      while (index < lines.length && /^ {0,3}>\s?/.test(lines[index])) {
        const paragraph = document.createElement("p");
        renderInlineMarkdown(paragraph, lines[index].replace(/^ {0,3}>\s?/, ""));
        quote.append(paragraph);
        index++;
      }
      container.append(quote);
      continue;
    }
    if (index + 1 < lines.length && line.includes("|") && isMarkdownTableSeparator(lines[index + 1])) {
      const headers = markdownTableCells(line);
      const wrapper = make("div", "markdown-table-wrap");
      const table = document.createElement("table");
      const thead = document.createElement("thead");
      const headerRow = document.createElement("tr");
      headers.forEach(value => {
        const th = document.createElement("th");
        renderInlineMarkdown(th, value);
        headerRow.append(th);
      });
      thead.append(headerRow);
      table.append(thead);
      index += 2;
      const tbody = document.createElement("tbody");
      while (index < lines.length && lines[index].includes("|") && lines[index].trim()) {
        const cells = markdownTableCells(lines[index]);
        const row = document.createElement("tr");
        headers.forEach((_header, column) => {
          const td = document.createElement("td");
          renderInlineMarkdown(td, cells[column] || "");
          row.append(td);
        });
        tbody.append(row);
        index++;
      }
      table.append(tbody);
      wrapper.append(table);
      container.append(wrapper);
      continue;
    }
    const listMatch = line.match(/^ {0,3}([-*+]|\d+\.)\s+(.+)$/);
    if (listMatch) {
      const ordered = /^\d/.test(listMatch[1]);
      const list = document.createElement(ordered ? "ol" : "ul");
      const itemPattern = ordered ? /^ {0,3}\d+\.\s+(.+)$/ : /^ {0,3}[-*+]\s+(.+)$/;
      while (index < lines.length) {
        const item = lines[index].match(itemPattern);
        if (!item) break;
        const li = document.createElement("li");
        renderInlineMarkdown(li, item[1]);
        list.append(li);
        index++;
      }
      container.append(list);
      continue;
    }
    const paragraphLines = [line];
    index++;
    while (index < lines.length && lines[index].trim() &&
      !/^ {0,3}(#{1,4}\s|[-*+]\s|\d+\.\s|>|---+$)/.test(lines[index]) &&
      !lines[index].trimStart().startsWith(fence)) {
      paragraphLines.push(lines[index++]);
    }
    const paragraph = document.createElement("p");
    paragraphLines.forEach((value, lineIndex) => {
      if (lineIndex) paragraph.append(document.createElement("br"));
      renderInlineMarkdown(paragraph, value);
    });
    container.append(paragraph);
  }
}

function chatIsNearBottom(threshold = 150) {
  if (!chatScroll) return true;
  return chatScroll.scrollHeight - chatScroll.scrollTop - chatScroll.clientHeight <= threshold;
}
function scrollChatToBottom(force = false) {
  if (!chatScroll || (!force && !autoFollowChat)) return;
  requestAnimationFrame(() => {
    if (!chatScroll || (!force && !autoFollowChat)) return;
    chatScroll.scrollTo({top: chatScroll.scrollHeight, behavior: "auto"});
  });
}
if (chatScroll) chatScroll.addEventListener("scroll", () => {
  autoFollowChat = chatIsNearBottom();
}, {passive: true});
if (typeof ResizeObserver !== "undefined" && messageList) {
  const chatResizeObserver = new ResizeObserver(() => { if (!requestPending) scrollChatToBottom(); });
  chatResizeObserver.observe(messageList);
}
function addMessage(message) {
  const node = make("article", "chat-message " + (message.role === "user" ? "from-user" : "from-assistant"));
  node.append(make("div", "message-role", message.role === "user" ? "You" : "Kxko"));
  const body = make("div", "message-body");
  if (message.role === "assistant") {
    body.classList.add("markdown-body");
    renderMarkdown(body, message.body || "");
  } else {
    body.textContent = message.body || "";
  }
  node.append(body);
  for (const image of body.querySelectorAll("img")) image.addEventListener("load", () => scrollChatToBottom(), {once:true});
  messageList.append(node);
}
function renderMessages(items) {
  const signature = items.map(item => item.id).join("|");
  if (signature === lastMessageSignature) return;
  lastMessageSignature = signature;
  messageList.replaceChildren();
  for (const item of items) addMessage(item);
  const last = items[items.length - 1];
  // A prior assistant reply is not the completion of the newly queued task.
  // Keep the transcript in the chat while the latest user request is running.
  if (requestStartedAt && (requestPending || liveProgressEvents.length)) renderInlineProgress();
  if (last?.role === 'assistant' && requestPending) {
    const lastUser = [...items].reverse().find(item => item.role === "user");
    if (lastUser && items.indexOf(lastUser) < items.length - 1 &&
        new Date(last.created_at || last.time || 0).getTime() >= requestStartedAt - 3000) {
      requestPending = false;
    }
  }
  welcome.hidden = items.length > 0;
  messageList.hidden = items.length === 0;
  scrollChatToBottom();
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
  autoFollowChat = true;
  activeConversationId = id;
  activeConversationTitle = name || "Chat";
  title.textContent = activeConversationTitle;
  await loadConversations();
  lastMessageSignature = "";
  await refreshMessages();
  scrollChatToBottom(true);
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
function renderInlineProgress(){
  const old=messageList.querySelector(".inline-progress");
  if(!getChatSettings().showProgress){if(old)old.remove();return;}
  const signature=JSON.stringify(liveProgressEvents.map(e=>[e.id,e.summary,e.outcome]));
  if(old && old.dataset.signature===signature) return;
  const wasOpen=old?.querySelector("details")?.open ?? true;
  const previousTop=chatScroll?.scrollTop;
  if(old) old.remove();

  const events=liveProgressEvents.filter(event=>["plan","step"].includes(event.kind));
  const visibleEvents=events.filter(event=>{
    const action=String(event.action||"");
    return event.kind==="plan" || !["agent_task","agent_turn"].includes(action);
  });
  const planEvents=visibleEvents.filter(event=>event.kind==="plan");
  const toolEvents=visibleEvents.filter(event=>event.kind==="step" && event.action==="tool");
  const stepsById=new Map();
  for(const event of toolEvents) stepsById.set(event.call_id || event.id,event);
  const toolSteps=[...stepsById.values()];
  const completed=toolSteps.filter(e=>["completed","success"].includes(e.outcome)).length;
  const failed=toolSteps.filter(e=>["failed","error"].includes(e.outcome)).length;
  const activeCount=toolSteps.filter(e=>e.outcome==="started").length;
  const summaryParts=[];
  if(completed)summaryParts.push(completed+" step"+(completed===1?"":"s")+" completed");
  if(activeCount)summaryParts.push(activeCount+" in progress");
  if(failed)summaryParts.push(failed+" failed");
  const summaryText=summaryParts.join(", ")||"Kxko is working";

  const block=make("section","inline-progress");
  block.dataset.signature=signature;
  const disclosure=document.createElement("details");
  disclosure.className="inline-progress-disclosure";
  disclosure.open=wasOpen;
  const summary=document.createElement("summary");
  summary.className="inline-progress-summary";
  summary.append(make("span","progress-summary-count",summaryText),make("span","progress-summary-chevron","›"));
  disclosure.append(summary);

  const content=make("div","inline-progress-content");
  const notes=make("div","inline-progress-notes");
  const steps=make("div","inline-progress-items");
  const renderedCalls=new Set();
  for(const event of visibleEvents){
    if(event.action==="tool" && event.call_id){
      if(renderedCalls.has(event.call_id))continue;
      renderedCalls.add(event.call_id);
    }
    const current=event.action==="tool" && event.call_id ? stepsById.get(event.call_id) : event;
    const label=String(current.summary||current.action||current.step||current.plan||current.message||"").trim();
    if(!label)continue;
    if(event.kind==="plan"){
      notes.append(make("p","inline-progress-thought",label.slice(0,700)));
      continue;
    }
    const action=String(event.action||"");
    if(action==="tool_batch")continue; // Individual tool rows below are clearer.
    const row=make("div","inline-progress-item");
    const failed=current.outcome==="failed"||current.outcome==="error";
    const done=current.outcome==="completed"||current.outcome==="success";
    const icon=failed?"⚠️":done?"✓":"◉";
    row.append(make("span","progress-tick",icon),make("span","",label.slice(0,320)));
    steps.append(row);
  }
  if(notes.childElementCount)content.append(notes);
  if(steps.childElementCount)content.append(steps);
  if(!content.childElementCount)content.append(make("p","inline-progress-thought","Kxko is preparing the first action…"));
  disclosure.append(content);
  block.append(disclosure);

  // Keep the work log between the user's prompt and Kxko's final response.
  // Only place the log before an answer when that answer follows the
  // current user's message. Older assistant messages must never capture it.
  // This is a chat message element, not the separate Activity workspace.
  // Insert immediately after the most recent user message, before its reply.
  const userMessages=messageList.querySelectorAll(".chat-message.from-user");
  const currentUser=userMessages[userMessages.length-1];
  if(currentUser) currentUser.insertAdjacentElement("afterend",block);
  else messageList.append(block);
  if(chatScroll && previousTop != null) chatScroll.scrollTop=previousTop;
}
function updateModeEffortHint(){
  const mode=valueOf("mode-select")||"chat";
  const effort=valueOf("effort-select")||"medium";
  const modeText={
    chat:"Chat answers questions and discusses ideas. It does not assume every message is a work assignment.",
    agent:"Agent takes action: inspect, plan, use tools, make changes and verify the result.",
    code:"Code prioritises software engineering: inspect relevant files, make focused changes, run checks and explain the result.",
    research:"Research prioritises evidence gathering, source comparison and a structured answer."
  }[mode];
  const effortText={
    low:"Quick: favour a direct answer or the shortest sensible path.",
    medium:"Balanced: plan and check enough for a reliable result without overworking simple requests.",
    high:"Deep: spend more effort on analysis, alternatives and verification. This does not bypass permissions or guarantee a stronger model."
  }[effort];
  const hint=document.getElementById("mode-effort-hint");
  if(hint) hint.textContent=modeText+" "+effortText+" Provider fallback may change which model runs.";
}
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
  autoFollowChat = true;
  scrollChatToBottom(true);
  requestStartedAt = Date.now();
  liveProgressEvents = [];
  const attachments = pendingAttachments.splice(0, pendingAttachments.length);
  const names = attachments.map(item => item.name);
  const visibleBody = body || (names.length ? "Images attached: " + names.join(", ") : "Image analysis");
  input.value = "";
  input.style.height = "auto";
  renderAttachmentPreview();
  sendButton.disabled = true;

  // Render immediately so a slow local API never makes Send look unresponsive.
  addMessage({id: "pending-" + requestStartedAt, role: "user", body: visibleBody});
  const optimisticMessage = messageList.lastElementChild;
  messageList.hidden = false;
  welcome.hidden = true;
  renderInlineProgress();
  scrollChatToBottom(true);

  let queued = false;
  try {
    let result;
    try {
      result = await window.kxkoDesktop.sendMessage(activeConversationId, body, {
        mode: document.getElementById("mode-select").value,
        effort: document.getElementById("effort-select").value,
        ...getChatSettings(),
        attachments
      });
    } catch (error) {
      result = {ok: false, error: String(error?.message || error || "The send request failed.")};
    }

    if (!result?.ok) {
      // Preserve anything typed while the request was in flight as well as the
      // original draft and attachments. Never silently discard a failed send.
      const typedDuringSend = input.value.trim();
      input.value = [body, typedDuringSend].filter(Boolean).join("\n\n");
      for (const attachment of attachments) {
        if (pendingAttachments.length >= 4) break;
        pendingAttachments.push(attachment);
      }
      renderAttachmentPreview();
      optimisticMessage?.remove();
      messageList.querySelector(".inline-progress")?.remove();
      requestPending = false;
      setConnection(result?.error || "Message could not be sent. Your draft was restored.", "offline");
      if (!messageList.children.length) {
        messageList.hidden = true;
        welcome.hidden = false;
      }
      return;
    }

    queued = true;
    activeConversationTitle = body.slice(0, 72) || "Image analysis";
    title.textContent = activeConversationTitle;
    setConnection("Request queued for Kxko", "online");
  } finally {
    busy = false;
    sendButton.disabled = false;
    input.focus();
  }

  if (queued) {
    await loadConversations();
    // Replace the optimistic bubble with the authoritative database message.
    lastMessageSignature = "";
    await refreshMessages();
    scrollChatToBottom(true);
  }
}
function renderRuntime(result) {
  if (!result.ok) return;
  const runtime = result.runtime || {};
  window.__kxkoLastRuntime = result;
  const events = result.events || [];
  liveProgressEvents = events.filter(item => ["step","plan"].includes(item.kind) &&
    (!requestStartedAt || !item.time || new Date(item.time).getTime() >= requestStartedAt - 3000)).slice(-80);
  if (requestPending && activeConversationId && !busy) renderInlineProgress();
  const model = runtime.model && runtime.provider
    ? runtime.provider + " / " + runtime.model
    : runtime.model || (result.configured_models?.local ? "Live model not reported · local fallback " + result.configured_models.local : "waiting for telemetry");
  const modelState = runtime.outcome === "started" ? "Working" : "Last used";
  modelLabel.textContent = modelState + ": " + model + (runtime.outcome ? " · " + runtime.outcome : "");
  const signature = JSON.stringify([runtime.updated_at, runtime.plan, runtime.current_step, events.length, runtime.model]);
  if (signature === lastRuntimeSignature) return;
  lastRuntimeSignature = signature;

  const configured = result.configured_models || {};
  document.getElementById("settings-runtime").textContent =
    "Last live provider/model: " + (runtime.provider || "not reported") + " / " + (runtime.model || "not reported") +
    "\nConfigured local: " + (configured.local || "unknown") +
    "\nConfigured coding: " + (configured.coding || "unknown") +
    "\nConfigured decision: " + (configured.decision || "unknown") +
    "\nLast model status: " + (runtime.outcome || "not reported") +
    "\nLast update: " + (runtime.updated_at || "not reported");
  const advanced = document.getElementById("settings-advanced-status");
  if (advanced) advanced.textContent =
    "Agent API: " + (result.status?.agent_running ? "running" : "not running") +
    "\nRuntime updated: " + (runtime.updated_at || "not reported") +
    "\nCurrent plan: " + (runtime.plan || "none") +
    "\nLast action: " + (runtime.current_step || "none") +
    "\nConfigured models: " + [configured.local, configured.coding, configured.decision].filter(Boolean).join(" · ");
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
  if (!list) return;
  if (!result.ok) { list.replaceChildren(make("div","empty-card",result.error||"Activity unavailable.")); return; }
  const items=result.items||[];
  const signature=items.map(item=>item.id||item.time).join("|");
  if(list.dataset.signature===signature) return;
  list.dataset.signature=signature;
  list.replaceChildren();
  if(!items.length){list.append(make("div","empty-card","No tool activity has been recorded yet. Start a task and its real tool calls will appear here."));return;}
  for(const item of items){
    const card=make("article","activity-card");
    const header=make("div","activity-card-head");
    header.append(make("div","activity-title",item.summary||item.tool_name||"Tool action"));
    header.append(make("span","activity-outcome "+(item.outcome==="failed"?"failed":"completed"),item.outcome==="failed"?"Failed":"Completed"));
    card.append(header);
    card.append(make("small","activity-meta",[item.tool_name,item.time?new Date(item.time).toLocaleString():null].filter(Boolean).join(" · ")));
    const details=item.details&&typeof item.details==="object"?item.details:null;
    if(details){
      const disclosure=document.createElement("details");
      disclosure.className="activity-details";
      const summary=document.createElement("summary");
      summary.textContent="Show exact arguments and result";
      disclosure.append(summary);
      for(const [label,value] of [["Arguments",details.arguments],["Result",details.result]]){
        if(value===undefined)continue;
        const section=make("section","activity-detail-section");
        section.append(make("strong","",label));
        const pre=document.createElement("pre");
        let rendered="";
        try{rendered=JSON.stringify(value,null,2)}catch{rendered=String(value)}
        pre.textContent=rendered.slice(0,12000)+(rendered.length>12000?"\n… truncated":"");
        section.append(pre);
        disclosure.append(section);
      }
      card.append(disclosure);
    }else if(item.detail||item.output)card.append(make("p","",item.detail||item.output));
    list.append(card);
  }
}
function updateBrowserLayout(){
  const view=document.getElementById("browser-view"),host=document.getElementById("browser-host");
  if(!view||view.hidden||!host){window.kxkoDesktop.browserLayout({visible:false});return;}
  requestAnimationFrame(()=>{const r=host.getBoundingClientRect();window.kxkoDesktop.browserLayout({visible:true,bounds:{x:r.x,y:r.y,width:r.width,height:r.height}});});
}

let currentBrowserState={tabs:[],activeId:null};
let browserLastHistoryUrl="";
let browserDownloads=[];
const BROWSER_BOOKMARK_KEY="kxko-browser-bookmarks-v1";
const BROWSER_HISTORY_KEY="kxko-browser-history-v1";
function readBrowserItems(key){try{const value=JSON.parse(localStorage.getItem(key)||"[]");return Array.isArray(value)?value:[]}catch{return []}}
function safeHistoryUrl(value){
  try{
    const url=new URL(value);
    for(const key of [...url.searchParams.keys()]){
      if(/token|secret|password|authorization|access[_-]?key|client[_-]?secret|code/i.test(key))url.searchParams.set(key,"[redacted]");
    }
    return url.toString();
  }catch{return ""}
}
function recordBrowserHistory(tab){
  if(!getChatSettings().saveBrowserHistory||!tab?.url||tab.url===browserLastHistoryUrl)return;
  browserLastHistoryUrl=tab.url;
  const url=safeHistoryUrl(tab.url);if(!url)return;
  const history=readBrowserItems(BROWSER_HISTORY_KEY).filter(item=>item.url!==url);
  history.unshift({url,title:String(tab.title||tab.url).slice(0,180),time:Date.now()});
  localStorage.setItem(BROWSER_HISTORY_KEY,JSON.stringify(history.slice(0,150)));
}
function renderBrowserBookmarks(){
  const bar=document.getElementById("browser-bookmarks");if(!bar)return;
  bar.replaceChildren();
  const items=readBrowserItems(BROWSER_BOOKMARK_KEY);
  if(!items.length){bar.append(make("span","browser-bookmarks-empty","Bookmarks you add will appear here."));return;}
  for(const item of items){
    const chip=make("div","browser-bookmark");
    const open=make("button","browser-bookmark-open",item.title||item.url);
    open.title=item.url;open.addEventListener("click",()=>window.kxkoDesktop.browserNavigate(item.url));
    const remove=make("button","browser-bookmark-remove","×");remove.title="Remove bookmark";
    remove.addEventListener("click",()=>{localStorage.setItem(BROWSER_BOOKMARK_KEY,JSON.stringify(readBrowserItems(BROWSER_BOOKMARK_KEY).filter(entry=>entry.url!==item.url)));renderBrowserBookmarks();});
    chip.append(open,remove);bar.append(chip);
  }
}
function toggleBrowserBookmark(){
  const active=(currentBrowserState.tabs||[]).find(tab=>tab.id===currentBrowserState.activeId);
  if(!active?.url)return;
  const items=readBrowserItems(BROWSER_BOOKMARK_KEY);
  const existing=items.findIndex(item=>item.url===active.url);
  if(existing>=0)items.splice(existing,1);
  else items.unshift({url:safeHistoryUrl(active.url)||active.url,title:String(active.title||active.url).slice(0,180)});
  localStorage.setItem(BROWSER_BOOKMARK_KEY,JSON.stringify(items.slice(0,100)));
  renderBrowserBookmarks();
  setConnection(existing>=0?"Bookmark removed":"Bookmark saved","online");
}
function renderBrowserPanel(kind){
  const panel=document.getElementById("browser-panel");if(!panel)return;
  panel.replaceChildren();
  if(panel.dataset.kind===kind&&!panel.hidden){panel.hidden=true;panel.dataset.kind="";requestAnimationFrame(updateBrowserLayout);return;}
  panel.dataset.kind=kind;panel.hidden=false;
  const header=make("div","browser-panel-heading");
  header.append(make("strong","",kind==="history"?"History":"Downloads"));
  const close=make("button","browser-panel-close","×");close.addEventListener("click",()=>{panel.hidden=true;panel.dataset.kind="";requestAnimationFrame(updateBrowserLayout);});
  header.append(close);panel.append(header);
  if(kind==="history"){
    const items=readBrowserItems(BROWSER_HISTORY_KEY);
    if(!items.length)panel.append(make("p","browser-panel-empty","No browsing history yet."));
    for(const item of items.slice(0,60)){
      const row=make("button","browser-panel-row");
      row.append(make("strong","",item.title||item.url),make("small","",new Date(item.time).toLocaleString()));
      row.addEventListener("click",()=>{window.kxkoDesktop.browserNavigate(item.url);panel.hidden=true;panel.dataset.kind="";requestAnimationFrame(updateBrowserLayout);});
      panel.append(row);
    }
    if(items.length){
      const clear=make("button","browser-panel-clear","Clear browsing history");
      clear.addEventListener("click",()=>{
        localStorage.removeItem(BROWSER_HISTORY_KEY);
        panel.dataset.kind="";
        renderBrowserPanel("history");
      });
      panel.append(clear);
    }
  }else{
    if(!browserDownloads.length)panel.append(make("p","browser-panel-empty","Downloads will appear here."));
    for(const item of browserDownloads.slice(0,40)){
      const row=make("div","browser-panel-row download-row");
      const received=Number(item.receivedBytes||0),total=Number(item.totalBytes||0);
      const detail=total>0?Math.round(received/total*100)+"% · "+Math.ceil(total/1024)+" KB":item.state||"Preparing";
      row.append(make("strong","",item.filename||"Download"),make("small","",item.error||item.state+" · "+detail));
      panel.append(row);
    }
  }
  requestAnimationFrame(updateBrowserLayout);
}
function receiveBrowserDownload(item){
  if(!item?.id)return;
  const index=browserDownloads.findIndex(existing=>existing.id===item.id);
  if(index>=0)browserDownloads[index]={...browserDownloads[index],...item};
  else browserDownloads.unshift(item);
  browserDownloads=browserDownloads.slice(0,60);
  const panel=document.getElementById("browser-panel");
  if(panel?.dataset.kind==="downloads"&&!panel.hidden)renderBrowserPanel("downloads");
}

function renderBrowserState(state){
  if(!state)return;currentBrowserState=state;
  const tabs=document.getElementById("browser-tabs");if(!tabs)return;
  tabs.replaceChildren();
  for(const tab of state.tabs||[]){
    const item=make("div","browser-tab"+(tab.active?" active":""));
    const select=make("button","browser-tab-select",(tab.title||tab.url||"New tab").slice(0,32));
    select.addEventListener("click",()=>window.kxkoDesktop.browserSelectTab(tab.id));
    const close=make("button","browser-tab-close","×");close.title="Close tab";
    close.addEventListener("click",()=>window.kxkoDesktop.browserCloseTab(tab.id));
    item.append(select,close);tabs.append(item);
  }
  const active=(state.tabs||[]).find(tab=>tab.id===state.activeId);
  if(active)recordBrowserHistory(active);
  renderBrowserBookmarks();
  const address=document.getElementById("browser-address");
  if(active&&document.activeElement!==address)address.value=active.url||"";
  document.getElementById("browser-back").disabled=!active?.canGoBack;
  document.getElementById("browser-forward").disabled=!active?.canGoForward;
  document.getElementById("browser-reload").textContent=active?.loading?"…":"↻";
}
function browserInputToUrl(value){
  const raw=String(value||"").trim();
  if(!raw)return "";
  try{
    const parsed=new URL(raw);
    if(["http:","https:"].includes(parsed.protocol)&&!parsed.username&&!parsed.password)return parsed.toString();
  }catch{}
  if(!raw.includes(" ")&&(/^[a-z0-9.-]+(?::\d+)?(?:\/.*)?$/i.test(raw))){
    try{return new URL("https://"+raw).toString();}catch{}
  }
  const engine=getChatSettings().browserSearch||"google";
  const base={
    google:"https://www.google.com/search?q=",
    bing:"https://www.bing.com/search?q=",
    duckduckgo:"https://duckduckgo.com/?q="
  }[engine]||"https://www.google.com/search?q=";
  return base+encodeURIComponent(raw);
}
async function navigateBrowser(){
  const address=document.getElementById("browser-address");
  const url=browserInputToUrl(address.value);
  if(!url)return;
  address.value=url;
  const result=await window.kxkoDesktop.browserNavigate(url);
  if(!result.ok)setConnection(result.error||"Browser navigation failed","offline");
}
async function openBrowserTab(){
  const result=await window.kxkoDesktop.browserNewTab(getChatSettings().browserHome||"https://www.google.com");
  if(!result.ok)setConnection(result.error||"Could not open browser tab","offline");
}
function setIntegrationStatus(id,label,connected){
  const node=document.getElementById(id);if(!node)return;
  node.textContent=label;node.dataset.state=connected?"connected":"disconnected";
}
function renderSupabaseProjects(projects){
  const node=document.getElementById("supabase-projects");if(!node)return;
  node.replaceChildren();
  if(!projects?.length){node.textContent="No project metadata returned. Check that the token has Projects — Read only access.";return;}
  node.append(make("strong","","Accessible projects"));
  for(const project of projects){
    const row=make("div","integration-project");
    row.append(make("span","",project.name||project.ref),make("small","",[project.region,project.status,project.ref].filter(Boolean).join(" · ")));
    node.append(row);
  }
}
async function refreshIntegrations(){
  const response=await window.kxkoDesktop.getIntegrations();
  if(!response.ok){setConnection(response.error||"Integrations unavailable","offline");return;}
  const items=response.integrations||{};
  setIntegrationStatus("github-status",items.github?.connected?"Connected · "+(items.github.account||"GitHub"):"Not connected",Boolean(items.github?.connected));
  setIntegrationStatus("supabase-status",items.supabase?.connected?"Connected · Supabase":"Not connected",Boolean(items.supabase?.connected));
  setIntegrationStatus("google-status",items.google?.connected?"Connected · "+(items.google.account||"Google account"):"OAuth setup required",Boolean(items.google?.connected));
  const googleResult=document.getElementById("google-setup-result");
  if(items.google?.connected)googleResult.textContent="Connected as "+(items.google.account||"Google account")+". Kxko can list recent Gmail messages, recent Drive file metadata and upcoming Calendar events. All enabled Google actions are read-only.";
  else googleResult.textContent="Create a Google OAuth client with application type Desktop app. Enable Gmail API, Google Drive API and Google Calendar API. For testing, add your account as a test user. Kxko requests read-only access.";

  setIntegrationStatus("amazon-status",items.amazon_music?.connected?"Available":"Not detected",Boolean(items.amazon_music?.connected));
  const media=items.amazon_music?.now_playing;
  const track=document.getElementById("amazon-now-playing");track.replaceChildren();
  if(media?.title){
    track.append(make("strong","",media.title),make("small","",[media.artist,media.album].filter(Boolean).join(" · ")));
    track.append(make("small","muted-meta",media.is_playing?"Playing":"Paused"));
  }else track.append(make("strong","","Amazon Music"),make("small","",items.amazon_music?.message||"Open the Amazon Music Windows app."));
}
async function connectIntegration(provider){
  const input=document.getElementById(provider+"-token"),token=input.value.trim();
  if(!token){setIntegrationStatus(provider+"-status","Enter a token",false);input.focus();return;}
  setIntegrationStatus(provider+"-status","Testing connection…",false);
  const response=await window.kxkoDesktop.connectIntegration(provider,token);
  input.value="";
  if(!response.ok){setIntegrationStatus(provider+"-status",response.error||"Connection failed",false);return;}
  const result=response.data?.result||{};
  setIntegrationStatus(provider+"-status","Connected · "+(result.account||provider),true);
  if(provider==="supabase")renderSupabaseProjects(result.projects||[]);
  await refreshIntegrations();
}
let googleOAuthPollTimer=null;
async function connectGoogleWorkspace(){
  const clientId=document.getElementById("google-client-id").value.trim();
  const clientSecret=document.getElementById("google-client-secret").value.trim();
  if(!clientId){setIntegrationStatus("google-status","Client ID required",false);document.getElementById("google-client-id").focus();return;}
  setIntegrationStatus("google-status","Starting sign-in…",false);
  const response=await window.kxkoDesktop.connectGoogle(clientId,clientSecret);
  document.getElementById("google-client-secret").value="";
  if(!response.ok){setIntegrationStatus("google-status",response.error||"Could not start Google sign-in",false);return;}
  setIntegrationStatus("google-status","Waiting for consent…",false);
  document.getElementById("google-setup-result").textContent="Complete Google consent in the browser window. Return here after the callback page confirms the connection.";
  if(googleOAuthPollTimer)clearInterval(googleOAuthPollTimer);
  let attempts=0;
  googleOAuthPollTimer=setInterval(async()=>{
    attempts++;
    await refreshIntegrations();
    const status=document.getElementById("google-status");
    if(status?.dataset.state==="connected"||attempts>=80){
      clearInterval(googleOAuthPollTimer);googleOAuthPollTimer=null;
    }
  },2500);
}
async function disconnectIntegration(provider){
  const response=await window.kxkoDesktop.disconnectIntegration(provider);
  if(!response.ok){setIntegrationStatus(provider+"-status",response.error||"Disconnect failed",false);return;}
  setIntegrationStatus(provider+"-status","Not connected",false);
  if(provider==="supabase")renderSupabaseProjects([]);
  await refreshIntegrations();
}
async function amazonAction(action){
  const response=await window.kxkoDesktop.amazonMusicAction(action);
  const result=response.data || {};
  if(!response.ok || result.ok===false)setIntegrationStatus("amazon-status",result.message||response.error||"Action failed",false);
  await refreshIntegrations();
}

function openBrowserDock() {
  for (const section of document.querySelectorAll(".view")) section.hidden = section.id !== "chat-view";
  activeWorkspaceView = "chats";
  setBrowserDockVisible(true);
}
function setBrowserDockVisible(visible) {
  if (!browserView) return;
  browserView.hidden = !visible;
  chatView?.classList.toggle("browser-open", visible);
  if (!chatView?.hidden) {
    title.textContent = visible
      ? ((activeConversationTitle && activeConversationTitle !== "New chat" ? activeConversationTitle : "New chat") + " · Browser")
      : activeConversationTitle;
  }
  document.querySelectorAll(".nav-item").forEach(button => {
    button.classList.toggle("active", button.dataset.view === (visible ? "browser" : activeWorkspaceView));
  });
  if (visible) requestAnimationFrame(updateBrowserLayout);
  else window.kxkoDesktop.browserLayout({visible:false});
}
function switchView(view) {
  if (view === "browser") {
    const shouldOpen = browserView?.hidden ?? true;
    for (const section of document.querySelectorAll(".view")) section.hidden = section.id !== "chat-view";
    activeWorkspaceView = "chats";
    setBrowserDockVisible(shouldOpen);
    return;
  }
  activeWorkspaceView = view;
  for (const section of document.querySelectorAll(".view")) {
    section.hidden = section.id !== (view === "chats" ? "chat-view" : view + "-view");
  }
  if (view === "chats") {
    setBrowserDockVisible(false);
    title.textContent = activeConversationTitle;
  } else {
    setBrowserDockVisible(false);
    title.textContent = view[0].toUpperCase() + view.slice(1);
  }
  document.querySelectorAll(".nav-item").forEach(button => {
    button.classList.toggle("active", button.dataset.view === view);
  });
  if (view === "projects") loadProjects();
  if (view === "activity") loadActivity();
  if (view === "integrations") refreshIntegrations();
  if (view === "settings") refreshRuntime();
}

if (window.kxkoDesktop?.getAppInfo) {
  window.kxkoDesktop.getAppInfo().then(info => { appInfo.textContent = "Version " + info.version + " · " + info.platform; }).catch(() => { appInfo.textContent = "Desktop workspace"; });
}

window.kxkoDesktop.onBrowserState(renderBrowserState);
window.kxkoDesktop.onBrowserDownload(receiveBrowserDownload);
window.kxkoDesktop.onBrowserOpenRequest(command=>{
  if(!command)return;
  openBrowserDock();
  if (typeof command.url === "string" && command.url) {
    setValue("browser-address",command.url);
    window.kxkoDesktop.browserNavigate(command.url);
    setConnection("Kxko opened a page in the built-in browser","online");
  } else if (command.kind === "browser_action") {
    setConnection("Kxko is inspecting the visible website","online");
  }
});
document.getElementById("browser-close").addEventListener("click",()=>setBrowserDockVisible(false));
document.getElementById("browser-address-form").addEventListener("submit",event=>{event.preventDefault();navigateBrowser()});
document.getElementById("browser-back").addEventListener("click",()=>window.kxkoDesktop.browserBack());
document.getElementById("browser-forward").addEventListener("click",()=>window.kxkoDesktop.browserForward());
document.getElementById("browser-reload").addEventListener("click",()=>window.kxkoDesktop.browserReload());
document.getElementById("browser-new-tab").addEventListener("click",openBrowserTab);
document.getElementById("browser-bookmark").addEventListener("click",toggleBrowserBookmark);
document.getElementById("browser-history").addEventListener("click",()=>renderBrowserPanel("history"));
document.getElementById("browser-downloads").addEventListener("click",()=>renderBrowserPanel("downloads"));
renderBrowserBookmarks();
window.addEventListener("resize",updateBrowserLayout);
document.getElementById("refresh-integrations").addEventListener("click",refreshIntegrations);
document.getElementById("github-connect").addEventListener("click",()=>connectIntegration("github"));
document.getElementById("supabase-connect").addEventListener("click",()=>connectIntegration("supabase"));
document.getElementById("github-disconnect").addEventListener("click",()=>disconnectIntegration("github"));
document.getElementById("supabase-disconnect").addEventListener("click",()=>disconnectIntegration("supabase"));
document.getElementById("google-connect").addEventListener("click",connectGoogleWorkspace);
document.getElementById("google-disconnect").addEventListener("click",()=>disconnectIntegration("google"));
document.getElementById("amazon-prev").addEventListener("click",()=>amazonAction("previous"));
document.getElementById("amazon-play").addEventListener("click",()=>amazonAction("play_pause"));
document.getElementById("amazon-next").addEventListener("click",()=>amazonAction("next"));
document.getElementById("amazon-repeat").addEventListener("click",()=>amazonAction("media.repeat_five"));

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
document.getElementById("settings-button").addEventListener("click", () => switchView("settings"));
document.getElementById("settings-refresh").addEventListener("click", refreshRuntime);
document.getElementById("settings-save").addEventListener("click",()=>{saveChatSettings();setConnection("Settings saved","online")});
document.getElementById("settings-reset").addEventListener("click",()=>{localStorage.removeItem(CHAT_SETTINGS_KEY);loadChatSettings();setConnection("Preferences reset","online")});
document.getElementById("settings-clear-browser-history").addEventListener("click",()=>{
  localStorage.removeItem(BROWSER_HISTORY_KEY);
  browserLastHistoryUrl="";
  setConnection("Browser history cleared","online");
});
// The editor operates on the agent's real configuration, not desktop preferences.
let configurationDraft = null;
const configFields = document.getElementById("config-fields");
const configStatus = document.getElementById("config-status");
const configSearch = document.getElementById("config-search");
function filterConfiguration(){
  const q = configSearch.value.trim().toLowerCase();
  configFields.querySelectorAll(".config-field").forEach(row => {
    row.hidden = !row.dataset.path.includes(q);
  });
  configFields.querySelectorAll(".config-group").forEach(group => {
    group.hidden = !Array.from(group.querySelectorAll(".config-field")).some(row => !row.hidden);
  });
}
function renderConfiguration(config){
  configFields.replaceChildren();
  function walk(obj, parent, prefix){
    Object.entries(obj).forEach(([key,value]) => {
      const full = [...prefix,key];
      if(value && typeof value === "object" && !Array.isArray(value)){
        const group = document.createElement("details");
        group.className = "config-group"; group.open = true;
        const title = document.createElement("summary");
        title.textContent = key.replaceAll("_"," ");
        group.append(title); parent.append(group); walk(value,group,full); return;
      }
      const row = document.createElement("label");
      row.className = "config-field"; row.dataset.path = full.join(".").toLowerCase();
      const name = document.createElement("span"); name.textContent = full.join(".");
      let input;
      if(typeof value === "boolean"){
        input = document.createElement("input"); input.type = "checkbox"; input.checked = value;
      } else if(Array.isArray(value) || value === null){
        input = document.createElement("textarea"); input.value = JSON.stringify(value);
        input.dataset.json = "true";
      } else {
        input = document.createElement("input");
        input.type = typeof value === "number" ? "number" : "text";
        if(input.type === "number") input.step = "any";
        input.value = String(value);
      }
      input._configPath = full; input._configType = typeof value;
      row.append(name,input); parent.append(row);
    });
  }
  walk(config,configFields,[]); filterConfiguration();
}
async function loadConfiguration(){
  configStatus.textContent = "Loading…";
  try {
    const result = await window.kxkoDesktop.readConfiguration();
    if(!result?.ok) throw Error(result?.error || "Could not load configuration.");
    const config = result.data?.config;
    if(!config || typeof config !== "object" || Array.isArray(config)) {
      throw Error("The control server did not return configuration. Restart the Kxko phone control server from the updated repository.");
    }
    renderConfiguration(config);
    configurationDraft = config;
    configStatus.textContent = "Loaded from config.json. Save, then restart the agent to apply.";
  } catch(error) {
    configurationDraft = null;
    configFields.replaceChildren();
    configStatus.textContent = "Configuration load failed: " + (error.message || String(error));
  }
}
configSearch.addEventListener("input",filterConfiguration);
document.getElementById("config-reload").addEventListener("click",loadConfiguration);
document.getElementById("config-save").addEventListener("click",async()=>{
  if(!configurationDraft) return;
  try {
    const next = JSON.parse(JSON.stringify(configurationDraft));
    for(const input of configFields.querySelectorAll("input,textarea")){
      const path = input._configPath;
      let obj = next;
      for(const key of path.slice(0,-1)) obj = obj[key];
      const key = path[path.length-1];
      if(input.dataset.json){
        const parsed = JSON.parse(input.value);
        if(Array.isArray(obj[key]) && !Array.isArray(parsed)) throw Error(path.join(".") + " must be an array.");
        obj[key] = parsed;
      } else if(input.type === "checkbox") obj[key] = input.checked;
      else if(input.type === "number"){
        if(input.value === "" || !Number.isFinite(Number(input.value))) throw Error("Invalid number: " + path.join("."));
        obj[key] = Number(input.value);
      } else obj[key] = input.value;
    }
    const result = await window.kxkoDesktop.saveConfiguration(next);
    if(!result?.ok){configStatus.textContent = result?.error || "Save failed."; return;}
    const verified = await window.kxkoDesktop.readConfiguration();
    if(!verified?.ok || !verified.data?.config) throw Error("Save could not be verified. Reload from disk.");
    const saved = verified.data.config;
    const differences = [];
    function compare(expected, actual, prefix = []) {
      if(expected && typeof expected === "object" && !Array.isArray(expected)) {
        for(const key of Object.keys(expected)) compare(expected[key], actual?.[key], [...prefix,key]);
      } else if(JSON.stringify(expected) !== JSON.stringify(actual)) differences.push(prefix.join("."));
    }
    compare(next, saved);
    if(differences.length) {
      configStatus.textContent = "Saved but values differ on reload: " + differences.join(", ");
      return;
    }
    configurationDraft = saved;
    configStatus.textContent = "Saved and verified on disk. Restart the Kxko agent to apply changes.";
  } catch(error){configStatus.textContent = "Invalid configuration: " + error.message;}
});
document.querySelectorAll("[data-settings-tab]").forEach(button=>button.addEventListener("click",()=>{
  if(button.dataset.settingsTab === "configuration" && !configurationDraft) loadConfiguration();
  document.querySelectorAll("[data-settings-tab]").forEach(item=>item.classList.toggle("active",item===button));
  document.querySelectorAll("[data-settings-section]").forEach(panel=>panel.hidden=panel.dataset.settingsSection!==button.dataset.settingsTab);
}));
document.querySelectorAll("[data-external]").forEach(link=>link.addEventListener("click",event=>{event.preventDefault();window.kxkoDesktop.openExternal(link.href)}));
document.getElementById("sidebar-toggle").addEventListener("click", () => document.getElementById("sidebar").classList.toggle("collapsed"));
composer.addEventListener("submit", event => { event.preventDefault(); sendCurrentMessage(); });
input.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && getChatSettings().sendOnEnter) { event.preventDefault(); sendCurrentMessage(); }
});
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 180) + "px"; });
document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); createConversation(); }
});
loadChatSettings();
document.getElementById("mode-select")?.addEventListener("change",updateModeEffortHint);
document.getElementById("effort-select")?.addEventListener("change",updateModeEffortHint);
updateModeEffortHint();
window.matchMedia?.("(prefers-color-scheme: dark)").addEventListener?.("change",()=>{
  if(getChatSettings().theme==="system")applyAppearance();
});
switchView(getChatSettings().startView || "chats");
setConnection("Connecting to Kxko…", "connecting");
refreshAgentStatus();
refreshRuntime();
loadConversations();
setInterval(refreshAgentStatus, 5000);
setInterval(refreshRuntime, 1400);
setInterval(() => { if (activeWorkspaceView === "activity") loadActivity(); }, 1800);
