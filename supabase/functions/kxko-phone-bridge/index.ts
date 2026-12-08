const MAX_BYTES = 256_000;
const MESSAGE_TYPES = ["message", "question", "answer", "permission_request", "system"];

let REST = "";
let KEY = "";
let AGENT_SECRET = "";
let OWNER_ID = "";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function safeEqual(a: string, b: string): boolean {
  const x = new TextEncoder().encode(a);
  const y = new TextEncoder().encode(b);
  if (x.length !== y.length) return false;
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

const isUuid = (v: unknown): v is string =>
  typeof v === "string" &&
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(v);

const text = (v: unknown, max: number) => (typeof v === "string" ? v.slice(0, max) : "");

function loadConfig(): string[] {
  const missing: string[] = [];
  const read = (name: string) => {
    const value = Deno.env.get(name) ?? "";
    if (!value) missing.push(name);
    return value;
  };
  AGENT_SECRET = read("KXKO_AGENT_SECRET");
  OWNER_ID = read("KXKO_OWNER_ID");
  const url = read("SUPABASE_URL");
  KEY = read("SUPABASE_SERVICE_ROLE_KEY");
  if (url) REST = url.replace(/\/$/, "") + "/rest/v1";
  return missing;
}

// Direct PostgREST calls: no third-party import, so nothing can fail at load time.
async function rest(method: string, table: string, query: string, body?: unknown, prefer?: string) {
  const headers: Record<string, string> = {
    apikey: KEY,
    Authorization: "Bearer " + KEY,
    "Content-Type": "application/json",
  };
  if (prefer) headers["Prefer"] = prefer;
  const res = await fetch(REST + "/" + table + query, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const txt = await res.text();
  if (!res.ok) throw new Error(method + " " + table + " failed: HTTP " + res.status + " " + txt.slice(0, 200));
  return txt ? JSON.parse(txt) : null;
}

async function pushKxkoNotification(title: string, body: string) {
  // Reuse the project's existing server-only FCM sender. The service-role key
  // never leaves this Edge Function and is not exposed to the Android client.
  const baseUrl = Deno.env.get("SUPABASE_URL") ?? "";
  if (!baseUrl || !KEY) return;
  try {
    const response = await fetch((baseUrl.endsWith("/") ? baseUrl.slice(0, -1) : baseUrl) + "/functions/v1/send-test-notification", {
      method: "POST",
      headers: {
        Authorization: "Bearer " + KEY,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ title, body, type: "kxko" }),
    });
    if (!response.ok) {
      console.error("Kxko push delivery failed: HTTP " + response.status + " " + (await response.text()).slice(0, 200));
    }
  } catch (error) {
    // Persisted chat/notification rows remain available in the V2 panel even
    // if Firebase is temporarily unreachable.
    console.error("Kxko push delivery error", error);
  }
}

async function signChatAttachment(value: any) {
  const attachment = value && typeof value === "object" ? value : {};
  const path = text(attachment.path, 700);
  const mimeType = text(attachment.mime_type, 80);
  const sizeBytes = Number(attachment.size_bytes || 0);
  if (
    !path ||
    !path.startsWith(OWNER_ID + "/") ||
    path.split("/").some((part: string) => !part || part === "." || part === "..") ||
    !["image/jpeg", "image/png", "image/webp"].includes(mimeType) ||
    !Number.isFinite(sizeBytes) || sizeBytes < 1 || sizeBytes > 8_000_000
  ) {
    throw new Error("Invalid Kxko chat attachment metadata");
  }

  const baseUrl = REST.replace(/\/rest\/v1$/, "");
  const encodedPath = path.split("/").map(encodeURIComponent).join("/");
  const response = await fetch(
    baseUrl + "/storage/v1/object/sign/kxko-chat-attachments/" + encodedPath,
    {
      method: "POST",
      headers: {
        apikey: KEY,
        Authorization: "Bearer " + KEY,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ expiresIn: 600 }),
    },
  );
  const raw = await response.text();
  if (!response.ok) {
    throw new Error("Could not sign Kxko chat attachment: HTTP " + response.status);
  }
  const signed = JSON.parse(raw || "{}").signedURL;
  if (typeof signed !== "string" || !signed) {
    throw new Error("Storage did not return a signed chat-image URL");
  }
  const signedUrl = signed.startsWith("https://")
    ? signed
    : baseUrl + (signed.startsWith("/storage/v1/") ? signed : "/storage/v1" + (signed.startsWith("/") ? signed : "/" + signed));

  return {
    path,
    file_name: text(attachment.file_name, 160) || "image",
    mime_type: mimeType,
    size_bytes: sizeBytes,
    signed_url: signedUrl,
  };
}

async function poll() {
  const audits = await rest("GET", "kxko_permission_audit",
    "?select=request_id,to_status,created_at&owner_id=eq." + OWNER_ID + "&actor=eq.kxko");

  const messages = await rest("GET", "kxko_messages",
    "?select=id,conversation_id,message_type,body,attachments&owner_id=eq." + OWNER_ID +
    "&sender=eq.user&status=eq.sent&order=created_at.asc&limit=30");

  const now = Date.now();
  const nowFilter = encodeURIComponent(new Date(now).toISOString());
  const permissions = await rest("GET", "kxko_permission_requests",
    "?select=id,action,decided_at,status&owner_id=eq." + OWNER_ID +
    "&status=eq.approved&expires_at=gt." + nowFilter +
    // New approvals must not be starved behind old, still-unexpired rows.
    "&order=decided_at.desc&limit=100");

  const auditRows = audits ?? [];
  const stillAuthorised = new Set<string>();
  for (const permission of permissions ?? []) {
    if (await automaticAuthorizationStillActive(permission.action)) {
      stillAuthorised.add(permission.id);
    }
  }
  const visiblePermissions = (permissions ?? []).filter((p: any) => {
    if (!stillAuthorised.has(p.id)) return false;
    const history = auditRows.filter((a: any) => a.request_id === p.id);
    if (!history.length) return true;
    if (history.some((a: any) => a.to_status === "completed")) return false;

    const actionType = p.action?.action?.type;
    const retrySafe = ["read_file", "list_files", "list_external_files"].includes(actionType);
    // Never re-offer a claimed write, shell command, or external interaction.
    // The host's permission_status check will resolve an abandoned claim as
    // consumed after the grace period, without replaying the protected action.
    if (!retrySafe) return false;

    // Legacy claims used to be permanent. Only retry a read-only operation
    // after its claim has gone stale; never replay a write or interaction.
    const latest = history.reduce((a: any, b: any) =>
      Date.parse(a.created_at || "") > Date.parse(b.created_at || "") ? a : b);
    return now - Date.parse(latest.created_at || "") >= 120_000;
  });

  return {
    messages: await Promise.all((messages ?? []).map(async (m: any) => ({
      message_id: m.id,
      conversation_id: m.conversation_id,
      type: m.message_type,
      text: m.body,
      attachments: await Promise.all(
        (Array.isArray(m.attachments) ? m.attachments : []).slice(0, 4).map(signChatAttachment)
      ),
    }))),
    permissions: visiblePermissions,
  };
}

async function ackMessages(ids: unknown[]) {
  const valid = ids.filter(isUuid);
  if (!valid.length) return {};
  await rest("PATCH", "kxko_messages",
    "?owner_id=eq." + OWNER_ID + "&id=in.(" + valid.join(",") + ")",
    { status: "read" }, "return=minimal");
  return {};
}

async function auditPermission(requestId: string, actor: string) {
  const rows = await rest("GET", "kxko_permission_requests",
    "?select=id,status&owner_id=eq." + OWNER_ID + "&id=eq." + requestId + "&limit=1");
  const row = rows?.[0];
  if (!row) return { error: "permission request not found" };
  await rest("POST", "kxko_permission_audit", "", {
    owner_id: OWNER_ID, request_id: requestId,
    from_status: row.status, to_status: actor === "kxko" ? "completed" : row.status, actor,
  }, "return=minimal");
  return { status: row.status };
}

async function activity(b: any) {
  const sourceId = text(b.source_event_id, 200);
  const kind = text(b.kind, 60) || "unknown";
  if (!sourceId) return { error: "source_event_id is required" };
  console.log("[KXKO_BRIDGE] activity_received", JSON.stringify({ kind, source_event_id: sourceId }));

  const filter = encodeURIComponent(JSON.stringify({ source_event_id: sourceId }));
  const existing = await rest("GET", "kxko_activities",
    "?select=id,details&owner_id=eq." + OWNER_ID + "&details=cs." + filter + "&limit=1");

  const incoming = typeof b.details === "object" && b.details && !Array.isArray(b.details)
    ? b.details : {};
  const details = {
    ...(existing?.[0]?.details && typeof existing[0].details === "object" ? existing[0].details : {}),
    ...incoming,
    source_event_id: sourceId,
  };
  const row = {
    kind,
    summary: text(b.summary, 500),
    outcome: text(b.outcome, 40) || "completed",
    details,
    occurred_at: new Date().toISOString(),
  };

  if (existing?.length) {
    await rest("PATCH", "kxko_activities",
      "?owner_id=eq." + OWNER_ID + "&id=eq." + existing[0].id,
      row, "return=minimal");
  } else {
    await rest("POST", "kxko_activities", "",
      { owner_id: OWNER_ID, ...row }, "return=minimal");
  }
  console.log("[KXKO_BRIDGE] activity_saved", JSON.stringify({ kind, updated: Boolean(existing?.length), source_event_id: sourceId }));
  return { updated: Boolean(existing?.length), source_event_id: sourceId };
}

async function thought(b: any) {
  await rest("POST", "kxko_thoughts", "", {
    owner_id: OWNER_ID, category: text(b.category, 60) || "reflection",
    body: text(b.body, 4000),
    source_kind: b.source_kind === "generated" ? "generated_summary" : "recorded",
  }, "return=minimal");
  return {};
}

async function message(b: any) {
  if (!isUuid(b.conversation_id)) return { error: "invalid conversation_id" };
  const type = MESSAGE_TYPES.includes(b.message_type) ? b.message_type : "message";
  const replyBody = text(b.body, 4000);
  await rest("POST", "kxko_conversations?on_conflict=id", "",
    { id: b.conversation_id, owner_id: OWNER_ID },
    "resolution=ignore-duplicates,return=minimal");
  const row: Record<string, unknown> = {
    owner_id: OWNER_ID, conversation_id: b.conversation_id, sender: "kxko",
    message_type: type, body: replyBody, status: "sent",
  };
  if (isUuid(b.id)) { row.id = b.id; row.client_id = b.id; }
  await rest("POST", "kxko_messages?on_conflict=id", "", row,
    "resolution=ignore-duplicates,return=minimal");
  if (replyBody.trim()) {
    await pushKxkoNotification(type === "question" ? "Kxko has a question" : "Kxko replied", replyBody.slice(0, 500));
  }
  return {};
}

async function notification(b: any) {
  const title = text(b.title, 200) || "Kxko alert";
  const body = text(b.body, 1000);
  await rest("POST", "kxko_notifications", "", {
    owner_id: OWNER_ID, kind: text(b.kind, 60) || "info",
    title, body,
  }, "return=minimal");
  await pushKxkoNotification(title, body);
  return {};
}

async function automaticPermissionReason(
  action: any, actionHash: string
): Promise<{ mode: string; expiresAt?: string } | null> {
  // External interactions always require a separate, exact, one-time decision.
  // Temporary mode and saved rules never authorize account creation or messages
  // to real people.
  if (action?.type === "external_interaction") return null;

  const rules = await rest("GET", "kxko_permission_rules",
    "?select=id&owner_id=eq." + OWNER_ID +
    "&action_hash=eq." + encodeURIComponent(actionHash) + "&limit=1");
  if ((rules ?? []).length) return { mode: "always_allowed" };

  const now = Date.now();
  const nowFilter = encodeURIComponent(new Date(now).toISOString());
  const modes = await rest("GET", "kxko_permission_mode",
    "?select=allow_until&owner_id=eq." + OWNER_ID +
    "&allow_until=gt." + nowFilter + "&limit=1");
  const expiresAt = modes?.[0]?.allow_until;
  const allowUntil = Date.parse(expiresAt || "");
  const remaining = allowUntil - now;
  // Treat unexpectedly long/future-dated values as invalid rather than
  // accidentally turning a temporary window into a permanent permission.
  if (remaining > 0 && remaining <= 10 * 60 * 60 * 1000 + 60_000) {
    return { mode: "temporary_10h", expiresAt: String(expiresAt) };
  }
  return null;
}

async function automaticAuthorizationStillActive(envelope: any): Promise<boolean> {
  const mode = envelope?.authorization_mode;
  if (!mode) return true; // A normal one-time owner approval is independent of these settings.

  if (mode === "always_allowed") {
    const hash = text(envelope.hash, 200);
    if (!hash) return false;
    const rules = await rest("GET", "kxko_permission_rules",
      "?select=id&owner_id=eq." + OWNER_ID +
      "&action_hash=eq." + encodeURIComponent(hash) + "&limit=1");
    return (rules ?? []).length > 0;
  }

  if (mode === "temporary_10h") {
    const authorisedUntil = Date.parse(envelope.authorization_expires_at || "");
    if (!Number.isFinite(authorisedUntil) || authorisedUntil <= Date.now()) return false;
    const nowFilter = encodeURIComponent(new Date().toISOString());
    const modes = await rest("GET", "kxko_permission_mode",
      "?select=allow_until&owner_id=eq." + OWNER_ID +
      "&allow_until=gt." + nowFilter + "&limit=1");
    return Boolean(modes?.[0]?.allow_until) &&
      Date.parse(modes[0].allow_until) === authorisedUntil;
  }

  // Unknown automatic modes fail closed.
  return false;
}

async function permissionRequest(b: any) {
  const hash = text(b.action_hash, 200);
  const action = b.action;
  if (!hash || !action || typeof action !== "object" || Array.isArray(action)) {
    return { error: "action object and action_hash are required" };
  }

  const summary = text(b.summary, 500) || "Kxko requests one-time permission";
  const reason = text(b.reason, 1000);
  const automaticReason = await automaticPermissionReason(action, hash);
  const filter = encodeURIComponent(JSON.stringify({ hash }));
  const now = new Date();
  const nowFilter = encodeURIComponent(now.toISOString());

  // A one-time approval remains authoritative for this exact action until it
  // expires. Do not create a fresh prompt each time the agent re-plans the same
  // operation after consuming the approved request.
  const existing = await rest("GET", "kxko_permission_requests",
    "?select=id,status,action&owner_id=eq." + OWNER_ID +
    "&status=in.(pending,approved)&expires_at=gt." + nowFilter +
    "&action=cs." + filter + "&order=requested_at.desc&limit=20");

  const pending = (existing ?? []).find((row: any) => row.status === "pending");
  if (pending) {
    if (automaticReason) {
      await rest("PATCH", "kxko_permission_requests",
        "?owner_id=eq." + OWNER_ID + "&id=eq." + pending.id +
        "&status=eq.pending&expires_at=gt." + nowFilter,
        {
          status: "approved",
          decided_at: now.toISOString(),
          action: {
            action, hash,
            authorization_mode: automaticReason.mode,
            ...(automaticReason.expiresAt ? { authorization_expires_at: automaticReason.expiresAt } : {}),
          },
        }, "return=minimal");
      console.log("[KXKO_BRIDGE] permission_auto_approved", JSON.stringify({
        action_hash: hash, mode: automaticReason.mode, request_id: pending.id,
      }));
      return { created: false, auto_approved: true, authorization_mode: automaticReason.mode, request_id: pending.id };
    }
    console.log("[KXKO_BRIDGE] permission_deduplicated", JSON.stringify({
      action_hash: hash, status: "pending", request_id: pending.id,
    }));
    return { created: false, already_pending: true, request_id: pending.id };
  }

  const approved = [];
  for (const row of existing ?? []) {
    if (row.status === "approved" && await automaticAuthorizationStillActive(row.action)) {
      approved.push(row);
    }
  }
  if (approved.length) {
    const ids = approved.map((row: any) => row.id).filter(isUuid);
    const audits = ids.length
      ? await rest("GET", "kxko_permission_audit",
          "?select=request_id,to_status,created_at&owner_id=eq." + OWNER_ID +
          "&actor=eq.kxko&request_id=in.(" + ids.join(",") + ")")
      : [];
    const historyByRequest = new Map<string, any>();
    for (const audit of audits ?? []) {
      const previous = historyByRequest.get(audit.request_id);
      if (!previous || Date.parse(audit.created_at || "") > Date.parse(previous.created_at || "")) {
        historyByRequest.set(audit.request_id, audit);
      }
    }
    const unclaimed = approved.find((row: any) => !historyByRequest.has(row.id));
    if (unclaimed) {
      console.log("[KXKO_BRIDGE] permission_deduplicated", JSON.stringify({
        action_hash: hash, status: "already_approved", request_id: unclaimed.id,
      }));
      return { created: false, already_approved: true, request_id: unclaimed.id };
    }
    const unfinishedClaim = approved.find((row: any) =>
      historyByRequest.has(row.id) && historyByRequest.get(row.id).to_status !== "completed");
    if (unfinishedClaim || !automaticReason) {
      const existingRequest = unfinishedClaim ?? approved[0];
      console.log("[KXKO_BRIDGE] permission_deduplicated", JSON.stringify({
        action_hash: hash, status: "already_consumed", request_id: existingRequest.id,
      }));
      return { created: false, already_consumed: true, request_id: existingRequest.id };
    }
    // A previous identical action completed. An active allow rule/window may
    // authorize a new occurrence, but never replay a request still in flight.
  }

  const approvedNow = Boolean(automaticReason);
  await rest("POST", "kxko_permission_requests", "", {
    owner_id: OWNER_ID,
    summary,
    reason,
    action: automaticReason ? {
      action, hash,
      authorization_mode: automaticReason.mode,
      ...(automaticReason.expiresAt ? { authorization_expires_at: automaticReason.expiresAt } : {}),
    } : { action, hash },
    status: approvedNow ? "approved" : "pending",
    ...(approvedNow ? { decided_at: now.toISOString() } : {}),
  }, "return=minimal");

  if (automaticReason) {
    console.log("[KXKO_BRIDGE] permission_auto_approved", JSON.stringify({
      action_hash: hash, mode: automaticReason.mode,
    }));
    return { created: true, auto_approved: true, authorization_mode: automaticReason.mode };
  }

  await pushKxkoNotification(
    "Kxko needs your permission",
    (summary + (reason ? "\\n" + reason : "")).slice(0, 500)
  );
  return { created: true };
}

async function permissionStatus(b: any) {
  const hash = text(b.action_hash, 200);
  if (!hash) return { error: "action_hash is required" };

  const filter = encodeURIComponent(JSON.stringify({ hash }));
  const now = Date.now();
  const nowFilter = encodeURIComponent(new Date(now).toISOString());
  const rows = await rest("GET", "kxko_permission_requests",
    "?select=id,status,action&owner_id=eq." + OWNER_ID +
    "&status=in.(pending,approved,rejected)&expires_at=gt." + nowFilter +
    "&action=cs." + filter + "&order=requested_at.desc&limit=20");
  const eligibleRows = [];
  for (const row of rows ?? []) {
    if (await automaticAuthorizationStillActive(row.action)) eligibleRows.push(row);
  }

  const pending = eligibleRows.find((row: any) => row.status === "pending");
  if (pending) return { status: "pending", request_id: pending.id };

  const rejected = eligibleRows.find((row: any) => row.status === "rejected");
  if (rejected) return { status: "rejected", request_id: rejected.id };

  const approved = eligibleRows.filter((row: any) => row.status === "approved");
  if (approved.length) {
    const ids = approved.map((row: any) => row.id).filter(isUuid);
    const audits = ids.length
      ? await rest("GET", "kxko_permission_audit",
          "?select=request_id,to_status,created_at&owner_id=eq." + OWNER_ID +
          "&actor=eq.kxko&request_id=in.(" + ids.join(",") + ")")
      : [];
    const auditRows = audits ?? [];
    const unclaimed = approved.find((row: any) =>
      !auditRows.some((a: any) => a.request_id === row.id));
    if (unclaimed) return { status: "approved", request_id: unclaimed.id };

    const latestClaim = approved.map((row: any) => {
      const history = auditRows.filter((a: any) => a.request_id === row.id);
      const latest = history.reduce((a: any, b: any) =>
        Date.parse(a.created_at || "") > Date.parse(b.created_at || "") ? a : b, null);
      return { row, latest };
    }).find((item: any) => item.latest && item.latest.to_status !== "completed");

    if (latestClaim) {
      const actionType = latestClaim.row.action?.action?.type;
      const retrySafe = ["read_file", "list_files", "list_external_files"].includes(actionType);
      const age = now - Date.parse(latestClaim.latest.created_at || "");
      if (age < 120_000 || (retrySafe && age >= 120_000)) {
        return { status: "approved", request_id: latestClaim.row.id };
      }
      return { status: "consumed", request_id: latestClaim.row.id };
    }
    return { status: "consumed", request_id: approved[0].id };
  }

  return { status: "missing" };
}

async function claimPermission(requestId: string) {
  const rows = await rest("GET", "kxko_permission_requests",
    "?select=id,action,status&owner_id=eq." + OWNER_ID + "&id=eq." + requestId +
    "&status=eq.approved&expires_at=gt." + encodeURIComponent(new Date().toISOString()) + "&limit=1");
  const row = rows?.[0];
  if (!row) return { claimed: false };
  const actionData = row.action;
  if (!actionData || typeof actionData !== "object" || Array.isArray(actionData) ||
      !actionData.action || typeof actionData.action !== "object" ||
      typeof actionData.hash !== "string") {
    return { claimed: false, error: "stored permission action has an invalid shape" };
  }
  if (!(await automaticAuthorizationStillActive(actionData))) {
    return { claimed: false, error: "automatic approval has expired or been revoked" };
  }

  // Claim through a database transaction that locks the permission row.
  // Both the inline tool executor and the background poller can observe the
  // same approval; only one is allowed to win the claim.
  const result = await rest("POST", "rpc/kxko_claim_permission", "", {
    p_owner_id: OWNER_ID,
    p_request_id: requestId,
  });
  const claimed = result && typeof result === "object" && !Array.isArray(result)
    ? result
    : {};
  console.log("[KXKO_BRIDGE] permission_claim", JSON.stringify({
    request_id: requestId,
    claimed: claimed.claimed === true,
    reason: text(claimed.reason, 80),
  }));
  if (claimed.claimed !== true) return { claimed: false, reason: claimed.reason };
  if (!claimed.action || typeof claimed.action !== "object" ||
      claimed.action_hash !== actionData.hash) {
    return { claimed: false, error: "atomic claim returned a mismatched action" };
  }
  return {
    claimed: true,
    action: claimed.action,
    action_hash: claimed.action_hash,
  };
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return json({ error: "method not allowed" }, 405);

  const missing = loadConfig();
  if (missing.length) return json({ error: "server not configured", missing }, 500);

  if (!safeEqual(req.headers.get("X-Kxko-Agent-Key") ?? "", AGENT_SECRET)) {
    return json({ error: "unauthorized" }, 401);
  }

  const raw = await req.text();
  if (raw.length > MAX_BYTES) return json({ error: "payload too large" }, 413);

  let b: any;
  try { b = JSON.parse(raw); } catch { return json({ error: "invalid json" }, 400); }

  try {
    switch (b?.command) {
      case "poll": return json(await poll());
      case "ack_messages": return json(await ackMessages(Array.isArray(b.ids) ? b.ids : []));
      case "ack_permissions": {
        const ids = Array.isArray(b.ids) ? b.ids.filter(isUuid) : [];
        for (const id of ids) await auditPermission(id, "kxko");
        return json({});
      }
      case "claim_permission":
        return json(isUuid(b.id) ? await claimPermission(b.id) : { error: "invalid id" });
      case "permission_status":
        return json(await permissionStatus(b));
      case "activity": return json(await activity(b));
      case "thought": return json(await thought(b));
      case "message": return json(await message(b));
      case "notification": return json(await notification(b));
      case "permission_request": return json(await permissionRequest(b));
      default: return json({ error: "unknown command" }, 400);
    }
  } catch (error) {
    console.error(error);
    return json({ error: "database error", detail: String((error as any)?.message ?? error).slice(0, 200) }, 500);
  }
});
