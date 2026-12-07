/* Admin tab for the Kxko Brief web app. Owner only, switched on in Settings, and
   Supabase row-level security enforces access. Uses the signed-in session from app.js. */
(() => {
  'use strict';

  const BUCKET = 'diagram-images';
  const REQUEST_STATUSES = ['Pending', 'Accepted', 'In progress', 'Done', 'Cancelled'];
  const QUESTION_STATUSES = ['Pending', 'Answered'];
  const REQUEST_TYPES = ['Diagram', 'Model', 'Other'];

  const $ = (s) => document.querySelector(s);
  const api = () => window.kbApi;
  const esc = (v) => api().esc(v);
  const val = (v) => esc(v ?? '');
  const isAdmin = () => api().isOwner() && api().moduleOn('admin');
  const fmt = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '');

  function setMsg(el, text, ok) { el.textContent = text; el.className = `admin-msg ${ok ? 'ok' : 'bad'}`; }

  // ---------- sub-tabs ----------
  let active = 'examples';
  document.querySelectorAll('[data-admin-tab]').forEach((btn) => btn.addEventListener('click', () => {
    const name = btn.dataset.adminTab;
    document.querySelectorAll('[data-admin-tab]').forEach((b) => b.classList.toggle('on', b === btn));
    ['examples', 'reviews', 'questions', 'requests', 'server', 'kxko', 'kxko-chat'].forEach((t) => $(`#admin-${t}`)?.classList.toggle('hidden', t !== name));
    load(name);
  }));

  function load(name) {
    active = name;
    if (name === 'examples') loadExamples();
    if (name === 'reviews') loadReviews();
    if (name === 'questions') loadQuestions();
    if (name === 'requests') loadRequests();
    if (name === 'kxko') loadKxko();
    if (name === 'kxko-chat') loadKxkoChat();
  }

  function refresh() { if (isAdmin()) load(active); }

  // Kxko's phone communication uses the existing signed-in owner session and
  // owner-only Supabase policies. No browser/desktop notification channel is used.
  let kxkoPane = 'conversation';
  let conversationId = null;
  let refreshTimer = null;
  document.querySelectorAll('[data-kxko-tab]').forEach((button) => button.addEventListener('click', () => {
    kxkoPane = button.dataset.kxkoTab;
    document.querySelectorAll('[data-kxko-tab]').forEach((item) => item.classList.toggle('on', item === button));
    document.querySelectorAll('.kxko-pane').forEach((pane) => pane.classList.toggle('hidden', pane.id !== `kxko-pane-${kxkoPane}`));
    loadKxko();
  }));

  async function loadKxko() {
    if (!isAdmin() || active !== 'kxko') return;
    const jobs = [loadNotifications()];
    if (kxkoPane === 'conversation') jobs.push(loadConversation());
    if (kxkoPane === 'thoughts') jobs.push(loadThoughts());
    if (kxkoPane === 'diary') jobs.push(loadDiary());
    if (kxkoPane === 'activity') jobs.push(loadActivity());
    if (kxkoPane === 'permissions') jobs.push(loadPermissions());
    await Promise.allSettled(jobs);
  }


  // Dedicated owner chat. Polling updates only the message feed; the textarea,
  // selected files and cursor are never recreated during refreshes.
  const CHAT_BUCKET = 'kxko-chat-attachments';
  const CHAT_MAX_FILES = 4;
  const CHAT_MAX_BYTES = 8 * 1024 * 1024;
  let chatConversationId = null;
  let chatRefreshTimer = null;
  const chatSignedUrls = new Map();
  let chatPreviewUrls = [];

  function chatOwnerId() {
    const session = api().session();
    if (session?.user_id) return session.user_id;
    try {
      const token = session?.access_token || '';
      const payload = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')));
      return payload.sub || '';
    } catch (_) { return ''; }
  }

  async function chatSignedUrl(attachment) {
    const path = String(attachment?.path || '');
    if (!path) return '';
    const cached = chatSignedUrls.get(path);
    if (cached && cached.expiresAt > Date.now()) return cached.url;
    const encoded = path.split('/').map(encodeURIComponent).join('/');
    const result = await api().call('/storage/v1/object/sign/' + CHAT_BUCKET + '/' + encoded, {
      method: 'POST',
      body: { expiresIn: 3600 },
    });
    const signed = String(result?.signedURL || result?.signedUrl || '');
    if (!signed) throw new Error('Storage did not return an image URL.');
    const url = signed.startsWith('https://')
      ? signed
      : api().SB.url + (signed.startsWith('/storage/v1/')
        ? signed
        : '/storage/v1' + (signed.startsWith('/') ? signed : '/' + signed));
    chatSignedUrls.set(path, { url, expiresAt: Date.now() + 55 * 60 * 1000 });
    return url;
  }

  async function loadKxkoChat() {
    if (!isAdmin() || active !== 'kxko-chat') return;
    const box = $('#kxko-chat-messages');
    if (!box) return;
    try {
      const rows = await api().call('/rest/v1/kxko_messages?select=id,conversation_id,sender,message_type,body,attachments,status,created_at&order=created_at.asc&limit=300');
      chatConversationId = rows.length ? rows[rows.length - 1].conversation_id : chatConversationId;
      const wasNearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 100;
      const rendered = await Promise.all(rows.map(async (row) => {
        const attachments = Array.isArray(row.attachments) ? row.attachments.slice(0, CHAT_MAX_FILES) : [];
        const imageHtml = [];
        for (const attachment of attachments) {
          try {
            const url = await chatSignedUrl(attachment);
            imageHtml.push('<a class="kxko-chat-image-link" href="' + esc(url) + '" target="_blank" rel="noopener"><img class="kxko-chat-image" src="' + esc(url) + '" loading="lazy" alt="' + esc(attachment.file_name || 'Attached image') + '"></a>');
          } catch (_) {
            imageHtml.push('<span class="muted small">Image attachment: ' + esc(attachment.file_name || 'unavailable') + '</span>');
          }
        }
        const sender = row.sender === 'user' ? 'You' : 'Kxko';
        return '<article class="kxko-record kxko-message kxko-chat-message ' + (row.sender === 'user' ? 'from-user' : 'from-kxko') + '">' +
          '<strong>' + sender + '</strong><span class="muted small">' + fmt(row.created_at) + '</span>' +
          (row.body ? '<p>' + esc(row.body) + '</p>' : '') +
          (imageHtml.length ? '<div class="kxko-chat-attachments">' + imageHtml.join('') + '</div>' : '') +
          '</article>';
      }));
      box.innerHTML = rendered.length ? rendered.join('') : '<p>No messages yet. Send Kxko a question or attach a worksheet photo to get started.</p>';
      if (wasNearBottom) box.scrollTop = box.scrollHeight;
    } catch (err) {
      if (!box.dataset.loaded) box.textContent = 'Could not load chat: ' + err.message;
    }
    box.dataset.loaded = '1';
  }

  function updateChatFilePreview() {
    const input = $('#kxko-chat-files');
    const box = $('#kxko-chat-attachment-preview');
    if (!input || !box) return;
    chatPreviewUrls.forEach((url) => URL.revokeObjectURL(url));
    chatPreviewUrls = [];
    const files = [...input.files];
    if (!files.length) { box.innerHTML = ''; return; }
    box.innerHTML = files.map((file) => {
      const url = URL.createObjectURL(file);
      chatPreviewUrls.push(url);
      return '<div class="kxko-chat-preview-item"><img src="' + esc(url) + '" alt=""><span>' + esc(file.name) + '</span></div>';
    }).join('');
  }

  async function normaliseChatImage(file) {
    const allowed = ['image/jpeg', 'image/png', 'image/webp'];
    if (allowed.includes(file.type) && file.size > 0 && file.size <= CHAT_MAX_BYTES) return file;
    if (!String(file.type || '').startsWith('image/')) throw new Error('Choose an image file.');
    if (file.size < 1 || file.size > 24 * 1024 * 1024) throw new Error('The selected photo must be 24 MB or smaller.');

    let source;
    let objectUrl = '';
    try {
      if (window.createImageBitmap) {
        source = await createImageBitmap(file);
      } else {
        objectUrl = URL.createObjectURL(file);
        source = await new Promise((resolve, reject) => {
          const image = new Image();
          image.onload = () => resolve(image);
          image.onerror = () => reject(new Error('This photo format could not be decoded by the browser.'));
          image.src = objectUrl;
        });
      }
      const scale = Math.min(1, 2200 / Math.max(source.width || source.naturalWidth, source.height || source.naturalHeight));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round((source.width || source.naturalWidth) * scale));
      canvas.height = Math.max(1, Math.round((source.height || source.naturalHeight) * scale));
      const context = canvas.getContext('2d');
      context.fillStyle = '#fff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(source, 0, 0, canvas.width, canvas.height);
      const toJpeg = (quality) => new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
      let blob = await toJpeg(0.88);
      if (!blob || blob.size < 1) throw new Error('The photo could not be converted to JPEG.');
      if (blob.size > CHAT_MAX_BYTES) blob = await toJpeg(0.72);
      if (!blob || blob.size > CHAT_MAX_BYTES) throw new Error('The converted photo is still larger than 8 MB.');
      const baseName = (file.name || 'image').replace(/\\.[^.]+$/, '').replace(/[^a-zA-Z0-9._-]/g, '_').slice(-90) || 'image';
      return new File([blob], baseName + '.jpg', { type: 'image/jpeg', lastModified: Date.now() });
    } catch (error) {
      if (String(file.type || '').toLowerCase() === 'image/heic' || String(file.type || '').toLowerCase() === 'image/heif') {
        throw new Error('This browser could not convert the HEIC photo. Try sending a screenshot or exporting it as JPEG.');
      }
      throw error;
    } finally {
      if (source && typeof source.close === 'function') source.close();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    }
  }

  async function uploadChatImage(file, ownerId, conversationId, messageId, index) {
    const image = await normaliseChatImage(file);
    const safeName = image.name.replace(/[^a-zA-Z0-9._-]/g, '_').slice(-100) || 'image';
    const path = ownerId + '/' + conversationId + '/' + messageId + '/' + index + '-' + safeName;
    await api().ensureFresh();
    const session = api().session();
    const url = api().SB.url + '/storage/v1/object/' + CHAT_BUCKET + '/' + path.split('/').map(encodeURIComponent).join('/');
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        apikey: api().SB.key,
        Authorization: 'Bearer ' + session.access_token,
        'Content-Type': image.type,
      },
      body: image,
    });
    if (!response.ok) throw new Error('Image upload failed (' + response.status + ').');
    return {
      path,
      file_name: safeName,
      mime_type: image.type,
      size_bytes: image.size,
    };
  }

  async function sendKxkoChatMessage() {
    const input = $('#kxko-chat-input');
    const fileInput = $('#kxko-chat-files');
    const status = $('#kxko-chat-status');
    const button = $('#kxko-chat-send');
    const files = [...(fileInput?.files || [])];
    const typed = String(input?.value || '').trim();
    if (!typed && !files.length) return;
    if (files.length > CHAT_MAX_FILES) return setMsg(status, 'Choose up to 4 images per message.', false);
    const ownerId = chatOwnerId();
    if (!ownerId) throw new Error('Your signed-in account could not be confirmed. Please sign in again.');
    button.disabled = true;
    setMsg(status, 'Sending to Kxko…', true);
    const conversationId = chatConversationId || crypto.randomUUID();
    const messageId = crypto.randomUUID();
    const attachments = [];
    try {
      for (let index = 0; index < files.length; index++) {
        attachments.push(await uploadChatImage(files[index], ownerId, conversationId, messageId, index));
      }
      const body = typed || 'Please inspect the attached image(s), explain what I need to do, and help me work through them.';
      await api().call('/rest/v1/kxko_conversations?on_conflict=id', {
        method: 'POST',
        body: { id: conversationId, owner_id: ownerId, title: 'Kxko Chat' },
        prefer: 'resolution=ignore-duplicates,return=minimal',
      });
      await api().call('/rest/v1/kxko_messages?on_conflict=owner_id,client_id', {
        method: 'POST',
        body: {
          id: messageId,
          client_id: messageId,
          owner_id: ownerId,
          conversation_id: conversationId,
          sender: 'user',
          message_type: 'message',
          body,
          attachments,
          status: 'sent',
        },
        prefer: 'resolution=ignore-duplicates,return=minimal',
      });
      chatConversationId = conversationId;
      input.value = '';
      fileInput.value = '';
      updateChatFilePreview();
      setMsg(status, 'Sent. Kxko will reply here.', true);
      await loadKxkoChat();
    } finally {
      button.disabled = false;
    }
  }

  $('#kxko-chat-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    try { await sendKxkoChatMessage(); }
    catch (err) { setMsg($('#kxko-chat-status'), 'Could not send: ' + err.message, false); }
  });
  $('#kxko-chat-files').addEventListener('change', () => {
    if ($('#kxko-chat-files').files.length > CHAT_MAX_FILES) {
      $('#kxko-chat-files').value = '';
      setMsg($('#kxko-chat-status'), 'Choose up to 4 images per message.', false);
    }
    updateChatFilePreview();
  });
  $('#kxko-chat-refresh').addEventListener('click', loadKxkoChat);
  if (chatRefreshTimer) clearInterval(chatRefreshTimer);
  chatRefreshTimer = setInterval(() => {
    if (isAdmin() && active === 'kxko-chat' && !document.hidden) loadKxkoChat();
  }, 4000);

  async function loadNotifications() {
    const box = $('#kxko-notifications');
    try {
      const rows = await api().call('/rest/v1/kxko_notifications?select=id,kind,title,body,created_at,read_at&order=created_at.desc&limit=30');
      box.innerHTML = rows.length ? rows.map((row) => `<article class="kxko-record ${row.read_at ? '' : 'unread'}"><strong>${esc(row.title)}</strong><span class="muted small">${esc(row.kind)} · ${fmt(row.created_at)}</span><p>${esc(row.body)}</p>${row.read_at ? '' : `<button class="btn small" data-kxko-read="${esc(row.id)}">Mark read</button>`}</article>`).join('') : '<p>No notifications.</p>';
      if (rows.some((row) => !row.read_at)) $('#kxko-notification-count')?.classList.remove('hidden');
    } catch (err) { box.textContent = `Could not load notifications: ${err.message}`; }
  }

  async function loadConversation() {
    const box = $('#kxko-messages');
    try {
      const rows = await api().call('/rest/v1/kxko_messages?select=id,conversation_id,sender,message_type,body,reply_to,status,created_at&order=created_at.asc&limit=300');
      conversationId = rows.length ? rows[rows.length - 1].conversation_id : null;
      box.innerHTML = rows.length ? rows.map((row) => `<article class="kxko-record kxko-message ${row.sender === 'user' ? 'from-user' : 'from-kxko'}"><strong>${row.message_type === 'question' ? 'Kxko asks' : row.sender === 'user' ? 'You' : 'Kxko'}</strong><span class="muted small">${fmt(row.created_at)}${row.message_type === 'question' && row.status === 'dismissed' ? ' · dismissed' : ''}</span><p>${esc(row.body)}</p>${row.message_type === 'question' && row.status === 'pending' ? `<form class="kxko-answer-form" data-kxko-answer="${esc(row.id)}"><textarea maxlength="4000" required aria-label="Answer Kxko"></textarea><button class="btn small primary">Answer</button><button class="btn small" type="button" data-kxko-dismiss="${esc(row.id)}">Dismiss</button></form>` : ''}</article>`).join('') : '<p>No conversation yet. Messages and questions from Kxko will appear here.</p>';
      await flushQueuedMessages();
    } catch (err) { box.textContent = `Could not load conversation: ${err.message}`; }
  }

  async function loadThoughts() {
    const box = $('#kxko-thoughts');
    try {
      const rows = await api().call('/rest/v1/kxko_thoughts?select=id,category,body,source_kind,created_at&category=neq.diary&order=created_at.desc&limit=100');
      box.innerHTML = rows.length ? rows.map((row) => `<article class="kxko-record"><strong>${esc(row.category)}</strong><span class="muted small">${row.source_kind === 'recorded' ? 'Recorded entry' : 'Generated summary'} · ${fmt(row.created_at)}</span><p>${esc(row.body)}</p></article>`).join('') : '<p>No saved thoughts yet.</p>';
    } catch (err) { box.textContent = `Could not load thoughts: ${err.message}`; }
  }

  async function loadDiary() {
    const box = $('#kxko-diary');
    try {
      const rows = await api().call('/rest/v1/kxko_thoughts?select=id,body,created_at&category=eq.diary&order=created_at.desc&limit=100');
      box.innerHTML = rows.length ? rows.map((row) => `<article class="kxko-record"><strong>Diary entry</strong><span class="muted small">${fmt(row.created_at)}</span><p>${esc(row.body)}</p></article>`).join('') : '<p>No diary entries yet. Kxko will add entries after meaningful work and discoveries.</p>';
    } catch (err) { box.textContent = `Could not load diary: ${err.message}`; }
  }

  async function loadActivity() {
    const box = $('#kxko-activity');
    try {
      const hours = Math.max(1, Math.min(168, Number($('#kxko-activity-period').value) || 3));
      const since = new Date(Date.now() - hours * 3600000).toISOString();
      const rows = await api().call(`/rest/v1/kxko_activities?select=id,kind,summary,details,occurred_at,outcome&occurred_at=gte.${encodeURIComponent(since)}&order=occurred_at.desc&limit=300`);
      box.innerHTML = rows.length ? rows.map((row) => `<article class="kxko-record"><strong>${esc(row.kind)} · ${esc(row.outcome)}</strong><span class="muted small">${fmt(row.occurred_at)}</span><p>${esc(row.summary)}</p>${row.details ? `<details><summary>Recorded details</summary><pre>${esc(JSON.stringify(row.details, null, 2))}</pre></details>` : ''}</article>`).join('') : '<p>No recorded activity in this period.</p>';
    } catch (err) { box.textContent = `Could not load activity: ${err.message}`; }
  }

  async function loadPermissions() {
    const box = $('#kxko-permissions');
    try {
      const rows = await api().call('/rest/v1/kxko_permission_requests?select=id,summary,reason,action,status,requested_at,expires_at,decided_at&order=requested_at.desc&limit=100');
      box.innerHTML = rows.length ? rows.map((row) => `<article class="kxko-record"><strong>${esc(row.summary)}</strong><span class="muted small">${esc(row.status)} · requested ${fmt(row.requested_at)} · expires ${fmt(row.expires_at)}</span><p>${esc(row.reason)}</p><details><summary>Requested action</summary><pre>${esc(JSON.stringify(row.action, null, 2))}</pre></details>${row.status === 'pending' ? `<div class="kxko-actions"><button class="btn small primary" data-kxko-permission="${esc(row.id)}" data-decision="approved">Approve once</button><button class="btn small danger" data-kxko-permission="${esc(row.id)}" data-decision="rejected">Reject</button>` : ''}</article>`).join('') : '<p>No permission requests.</p>';
      const audit = await api().call('/rest/v1/kxko_permission_audit?select=id,request_id,from_status,to_status,actor,created_at&order=created_at.desc&limit=100');
      $('#kxko-permission-audit').innerHTML = audit.length ? audit.map((row) => `<article class="kxko-record"><strong>${esc(row.from_status)} → ${esc(row.to_status)}</strong><span class="muted small">${esc(row.actor)} · ${fmt(row.created_at)}</span><p>Request ${esc(row.request_id)}</p></article>`).join('') : '<p>No permission decisions recorded.</p>';
    } catch (err) { box.textContent = `Could not load permission history: ${err.message}`; }
  }

  function messageQueue() { try { return JSON.parse(localStorage.getItem('kxko.phone.queue') || '[]'); } catch (_) { return []; } }
  function saveMessageQueue(queue) { try { localStorage.setItem('kxko.phone.queue', JSON.stringify(queue.slice(-50))); } catch (_) {} }
  async function sendKxkoMessage(body, messageType = 'message', replyTo = null) {
    const value = body.trim();
    if (!value) return;
    const queue = messageQueue();
    let ownerId = api().session()?.user_id;
    if (!ownerId) {
      try { ownerId = JSON.parse(atob(api().session()?.access_token?.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))).sub; } catch (_) {}
    }
    const row = { id: crypto.randomUUID(), client_id: crypto.randomUUID(), owner_id: ownerId || null, sender: 'user', message_type: messageType, body: value, reply_to: replyTo, conversation_id: conversationId || crypto.randomUUID() };
    if (!row.owner_id) throw new Error('Your signed-in account could not be confirmed. Please sign in again.');
    if (!navigator.onLine) { queue.push(row); saveMessageQueue(queue); setMsg($('#kxko-message-status'), 'Saved on this phone; it will send when online.', true); return; }
    await api().call('/rest/v1/kxko_conversations?on_conflict=id', { method: 'POST', body: { id: row.conversation_id, owner_id: row.owner_id }, prefer: 'resolution=ignore-duplicates,return=minimal' });
    await api().call('/rest/v1/kxko_messages?on_conflict=owner_id,client_id', { method: 'POST', body: row, prefer: 'resolution=ignore-duplicates,return=minimal' });
    conversationId = row.conversation_id;
    setMsg($('#kxko-message-status'), 'Sent to Kxko.', true);
    await loadKxko();
  }

  async function flushQueuedMessages() {
    if (!navigator.onLine) return;
    const queue = messageQueue();
    if (!queue.length) return;
    const unsent = [];
    for (const row of queue) {
      try {
        if (!row.id || !row.client_id || !row.owner_id) throw new Error('Offline message needs a fresh sign-in.');
        await api().call('/rest/v1/kxko_conversations?on_conflict=id', { method: 'POST', body: { id: row.conversation_id, owner_id: row.owner_id }, prefer: 'resolution=ignore-duplicates,return=minimal' });
        await api().call('/rest/v1/kxko_messages?on_conflict=owner_id,client_id', { method: 'POST', body: row, prefer: 'resolution=ignore-duplicates,return=minimal' });
      }
      catch (_) { unsent.push(row); }
    }
    saveMessageQueue(unsent);
    if (queue.length !== unsent.length) $('#kxko-message-status').textContent = 'Offline messages sent.';
  }

  $('#kxko-message-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const input = $('#kxko-message');
    try { await sendKxkoMessage(input.value); input.value = ''; }
    catch (err) { setMsg($('#kxko-message-status'), `Could not send: ${err.message}`, false); }
  });
  $('#kxko-activity-period').addEventListener('change', loadActivity);
  $('#kxko-refresh').addEventListener('click', loadKxko);
  window.addEventListener('online', flushQueuedMessages);
  if (refreshTimer) clearInterval(refreshTimer);
  refreshTimer = setInterval(() => { if (isAdmin() && active === 'kxko' && !document.hidden) loadKxko(); }, 30000);

  // Edit blocks: a hidden form under each item, opened by its Edit button.
  const editBlock = (id, body) => `<div class="admin-edit hidden" data-edit-block="${esc(id)}">${body}</div>`;
  const toggleEdit = (id) => document.querySelector(`[data-edit-block="${id}"]`)?.classList.toggle('hidden');

  // ---------- examples ----------
  async function loadExamples() {
    const box = $('#examples-list');
    box.textContent = 'Loading…';
    try {
      const rows = await api().call('/rest/v1/examples?select=id,title,description,image_url,created_at&order=created_at.desc');
      if (!rows.length) { box.textContent = 'No examples yet.'; return; }
      box.innerHTML = rows.map((ex) => `
        <div class="admin-item">
          <div class="admin-row">
            <img class="admin-thumb" src="${esc(ex.image_url)}" alt="">
            <div class="admin-grow">
              <strong>${esc(ex.title)}</strong>
              <div class="muted small">${esc(ex.description || '')}</div>
              <div class="muted small">${fmt(ex.created_at)}</div>
            </div>
            <button class="btn small" data-edit-toggle="${esc(ex.id)}">Edit</button>
            <button class="btn small danger" data-del-example="${esc(ex.id)}">Delete</button>
          </div>
          ${editBlock(ex.id, `
            <label class="admin-label">Title<input id="ex-edit-title-${esc(ex.id)}" value="${val(ex.title)}" maxlength="120"></label>
            <label class="admin-label">Description<textarea id="ex-edit-desc-${esc(ex.id)}" maxlength="1000">${val(ex.description)}</textarea></label>
            <button class="btn small primary" data-save-example="${esc(ex.id)}">Save</button>`)}
        </div>`).join('');
    } catch (err) { box.textContent = `Could not load: ${err.message}`; }
  }

  $('#example-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const msg = $('#ex-msg'), btn = $('#ex-btn');
    const file = $('#ex-file').files[0];
    if (!file) return setMsg(msg, 'Choose an image first.', false);
    btn.disabled = true;
    setMsg(msg, 'Uploading…', true);
    try {
      await api().ensureFresh();
      const safe = file.name.replace(/[^a-zA-Z0-9._-]/g, '_');
      const path = `${Date.now()}-${safe}`;
      const res = await fetch(`${api().SB.url}/storage/v1/object/${BUCKET}/${encodeURIComponent(path)}`, {
        method: 'POST',
        headers: { apikey: api().SB.key, Authorization: `Bearer ${api().session().access_token}`, 'Content-Type': file.type || 'application/octet-stream' },
        body: file,
      });
      if (!res.ok) throw new Error(`upload failed (${res.status})`);
      const url = `${api().SB.url}/storage/v1/object/public/${BUCKET}/${encodeURIComponent(path)}`;
      await api().call('/rest/v1/examples', {
        method: 'POST',
        body: { title: $('#ex-title').value.trim(), description: $('#ex-desc').value.trim(), image_url: url },
        prefer: 'return=minimal',
      });
      $('#example-form').reset();
      setMsg(msg, 'Example added.', true);
      loadExamples();
    } catch (err) {
      setMsg(msg, `Upload failed: ${err.message}`, false);
    } finally { btn.disabled = false; }
  });

  // ---------- reviews ----------
  async function loadReviews() {
    const box = $('#reviews-list');
    box.textContent = 'Loading…';
    try {
      const rows = await api().call('/rest/v1/reviews?select=id,name,rating,message,created_at&order=created_at.desc');
      if (!rows.length) { box.textContent = 'No reviews yet.'; return; }
      box.innerHTML = rows.map((r) => `
        <div class="admin-item">
          <div class="admin-row">
            <div class="admin-grow">
              <strong>${esc(r.name || 'Anonymous')}</strong>
              <span class="muted small"> · ${'★'.repeat(Number(r.rating) || 0)} · ${fmt(r.created_at)}</span>
              <div>${esc(r.message || '')}</div>
            </div>
            <button class="btn small" data-edit-toggle="${esc(r.id)}">Edit</button>
            <button class="btn small danger" data-del-review="${esc(r.id)}">Delete</button>
          </div>
          ${editBlock(r.id, `
            <label class="admin-label">Name<input id="rv-name-${esc(r.id)}" value="${val(r.name)}" maxlength="80"></label>
            <label class="admin-label">Rating
              <select id="rv-rating-${esc(r.id)}">${[1, 2, 3, 4, 5].map((n) => `<option value="${n}" ${Number(r.rating) === n ? 'selected' : ''}>${n}</option>`).join('')}</select>
            </label>
            <label class="admin-label">Message<textarea id="rv-msg-${esc(r.id)}" maxlength="1000">${val(r.message)}</textarea></label>
            <button class="btn small primary" data-save-review="${esc(r.id)}">Save</button>`)}
        </div>`).join('');
    } catch (err) { box.textContent = `Could not load: ${err.message}`; }
  }

  // ---------- questions ----------
  async function loadQuestions() {
    const box = $('#questions-list');
    box.textContent = 'Loading…';
    try {
      const rows = await api().call('/rest/v1/questions?select=id,question,contact,status,answer,created_at&order=created_at.desc');
      if (!rows.length) { box.textContent = 'No questions yet.'; return; }
      box.innerHTML = rows.map((q) => {
        const statuses = [...new Set([q.status || 'Pending', ...QUESTION_STATUSES])];
        return `
        <div class="admin-item">
          <strong>${esc(q.question)}</strong>
          <div class="muted small">${esc(q.contact || 'no contact')} · ${fmt(q.created_at)}</div>
          <label class="admin-label">Answer<textarea data-answer="${esc(q.id)}">${val(q.answer)}</textarea></label>
          <div class="admin-row">
            <select data-q-status="${esc(q.id)}">${statuses.map((s) => `<option ${q.status === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
            <button class="btn small primary" data-save-question="${esc(q.id)}">Save</button>
          </div>
        </div>`;
      }).join('');
    } catch (err) { box.textContent = `Could not load: ${err.message}`; }
  }

  // ---------- requests ----------
  async function loadRequests() {
    const box = $('#requests-list');
    box.textContent = 'Loading…';
    try {
      const rows = await api().call('/rest/v1/requests?select=id,name,email,type,size,description,status,price_offer,request_code,created_at&order=created_at.desc');
      if (!rows.length) { box.textContent = 'No requests yet.'; return; }
      const counts = {};
      rows.forEach((r) => { const k = r.status || 'Pending'; counts[k] = (counts[k] || 0) + 1; });
      const statTiles = [['All', rows.length], ...REQUEST_STATUSES.map((s) => [s, counts[s] || 0])]
        .map(([label, n]) => `<div class="biz-stat"><span>${esc(label)}</span><b>${n}</b></div>`).join('');
      box.innerHTML = `<div class="biz-stats">${statTiles}</div>` + rows.map((r) => {
        const statuses = [...new Set([r.status || 'Pending', ...REQUEST_STATUSES])];
        const types = [...new Set([r.type || 'Diagram', ...REQUEST_TYPES])];
        return `
        <div class="admin-item">
          <strong>${esc(r.name)}</strong>
          <span class="muted small"> · ${esc(r.request_code || '')} · ${fmt(r.created_at)}</span>
          <div class="muted small">${esc(r.email || 'no email')} · ${esc(r.type || '')} ${esc(r.size || '')}${r.price_offer ? ` · offer ${esc(r.price_offer)}` : ''}</div>
          <div>${esc(r.description || '')}</div>
          <div class="admin-row" style="margin-top:8px">
            <select data-req-status="${esc(r.id)}">${statuses.map((s) => `<option ${r.status === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
            <button class="btn small primary" data-save-request-status="${esc(r.id)}">Save status</button>
            <button class="btn small" data-edit-toggle="${esc(r.id)}">Edit details</button>
          </div>
          ${editBlock(r.id, `
            <label class="admin-label">Name<input id="rq-name-${esc(r.id)}" value="${val(r.name)}" maxlength="80"></label>
            <label class="admin-label">Email<input id="rq-email-${esc(r.id)}" value="${val(r.email)}" maxlength="120"></label>
            <label class="admin-label">Type
              <select id="rq-type-${esc(r.id)}">${types.map((t) => `<option ${r.type === t ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select>
            </label>
            <label class="admin-label">Size<input id="rq-size-${esc(r.id)}" value="${val(r.size)}" maxlength="40"></label>
            <label class="admin-label">Price offer<input id="rq-price-${esc(r.id)}" value="${val(r.price_offer)}" maxlength="40"></label>
            <label class="admin-label">Description<textarea id="rq-desc-${esc(r.id)}" maxlength="2000">${val(r.description)}</textarea></label>
            <button class="btn small primary" data-save-request="${esc(r.id)}">Save details</button>`)}
        </div>`;
      }).join('');
    } catch (err) { box.textContent = `Could not load: ${err.message}`; }
  }

  // ---------- one click handler for everything ----------
  document.addEventListener('click', async (e) => {
    const t = e.target;
    const id = (attr) => t.closest(`[${attr}]`)?.getAttribute(attr);
    const q = (sel) => document.querySelector(sel);

    const editId = id('data-edit-toggle');
    if (editId) return toggleEdit(editId);

    const delEx = id('data-del-example');
    if (delEx && confirm('Delete this example?')) {
      try { await api().call(`/rest/v1/examples?id=eq.${encodeURIComponent(delEx)}`, { method: 'DELETE' }); loadExamples(); } catch (err) { alert(err.message); }
      return;
    }
    const saveEx = id('data-save-example');
    if (saveEx) {
      try {
        await api().call(`/rest/v1/examples?id=eq.${encodeURIComponent(saveEx)}`, {
          method: 'PATCH', prefer: 'return=minimal',
          body: { title: q(`#ex-edit-title-${saveEx}`).value.trim(), description: q(`#ex-edit-desc-${saveEx}`).value.trim() },
        });
        loadExamples();
      } catch (err) { alert(err.message); }
      return;
    }

    const delRv = id('data-del-review');
    if (delRv && confirm('Delete this review?')) {
      try { await api().call(`/rest/v1/reviews?id=eq.${encodeURIComponent(delRv)}`, { method: 'DELETE' }); loadReviews(); } catch (err) { alert(err.message); }
      return;
    }
    const saveRv = id('data-save-review');
    if (saveRv) {
      try {
        await api().call(`/rest/v1/reviews?id=eq.${encodeURIComponent(saveRv)}`, {
          method: 'PATCH', prefer: 'return=minimal',
          body: { name: q(`#rv-name-${saveRv}`).value.trim(), rating: Number(q(`#rv-rating-${saveRv}`).value), message: q(`#rv-msg-${saveRv}`).value.trim() },
        });
        loadReviews();
      } catch (err) { alert(err.message); }
      return;
    }

    const saveQ = id('data-save-question');
    if (saveQ) {
      const answer = q(`[data-answer="${saveQ}"]`).value.trim();
      const status = q(`[data-q-status="${saveQ}"]`).value;
      try {
        await api().call(`/rest/v1/questions?id=eq.${encodeURIComponent(saveQ)}`, {
          method: 'PATCH', prefer: 'return=minimal',
          body: { answer, status, answered_at: status === 'Answered' ? new Date().toISOString() : null },
        });
        loadQuestions();
      } catch (err) { alert(err.message); }
      return;
    }

    const saveStatus = id('data-save-request-status');
    if (saveStatus) {
      try {
        await api().call(`/rest/v1/requests?id=eq.${encodeURIComponent(saveStatus)}`, {
          method: 'PATCH', prefer: 'return=minimal', body: { status: q(`[data-req-status="${saveStatus}"]`).value },
        });
        loadRequests();
      } catch (err) { alert(err.message); }
      return;
    }
    const saveReq = id('data-save-request');
    if (saveReq) {
      try {
        await api().call(`/rest/v1/requests?id=eq.${encodeURIComponent(saveReq)}`, {
          method: 'PATCH', prefer: 'return=minimal',
          body: {
            name: q(`#rq-name-${saveReq}`).value.trim(),
            email: q(`#rq-email-${saveReq}`).value.trim() || null,
            type: q(`#rq-type-${saveReq}`).value,
            size: q(`#rq-size-${saveReq}`).value.trim() || null,
            price_offer: q(`#rq-price-${saveReq}`).value.trim() || null,
            description: q(`#rq-desc-${saveReq}`).value.trim(),
          },
        });
        loadRequests();
      } catch (err) { alert(err.message); }
    }
  });

  document.addEventListener('submit', async (event) => {
    const form = event.target.closest('[data-kxko-answer]');
    if (!form) return;
    event.preventDefault();
    const questionId = form.dataset.kxkoAnswer;
    const answer = form.querySelector('textarea').value;
    try {
      await sendKxkoMessage(answer, 'answer', questionId);
      await api().call(`/rest/v1/kxko_messages?id=eq.${encodeURIComponent(questionId)}&status=eq.pending`, {
        method: 'PATCH', body: { status: 'answered' }, prefer: 'return=minimal',
      });
      await loadKxko();
    } catch (err) { alert(`Could not answer the question: ${err.message}`); }
  });

  document.addEventListener('click', async (event) => {
    const target = event.target.closest('[data-kxko-read], [data-kxko-dismiss], [data-kxko-permission]');
    if (!target) return;
    try {
      if (target.dataset.kxkoRead) {
        await api().call(`/rest/v1/kxko_notifications?id=eq.${encodeURIComponent(target.dataset.kxkoRead)}&read_at=is.null`, {
          method: 'PATCH', body: { read_at: new Date().toISOString() }, prefer: 'return=minimal',
        });
      } else if (target.dataset.kxkoDismiss) {
        if (!confirm('Dismiss this question?')) return;
        await api().call(`/rest/v1/kxko_messages?id=eq.${encodeURIComponent(target.dataset.kxkoDismiss)}&status=eq.pending`, {
          method: 'PATCH', body: { status: 'dismissed' }, prefer: 'return=minimal',
        });
      } else if (target.dataset.kxkoPermission) {
        const decision = target.dataset.decision;
        const wording = decision === 'approved' ? 'Approve this exact action once?' : 'Reject this action?';
        if (!confirm(wording)) return;
        await api().call(`/rest/v1/kxko_permission_requests?id=eq.${encodeURIComponent(target.dataset.kxkoPermission)}&status=eq.pending&expires_at=gt.${encodeURIComponent(new Date().toISOString())}`, {
          method: 'PATCH', body: { status: decision, decided_at: new Date().toISOString() }, prefer: 'return=minimal',
        });
      }
      await loadKxko();
    } catch (err) { alert(`Could not save your response: ${err.message}`); }
  });

  window.KB_ADMIN = { refresh, isAdmin };
})();
