import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-kxko-agent-key",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { ...cors, "Content-Type": "application/json", "Cache-Control": "no-store" },
});
const MAX_BODY = 256_000;

function secretMatches(provided: string, expected: string): boolean {
  if (!provided || !expected || provided.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) diff |= provided.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}

function cleanText(value: unknown, limit: number): string {
  if (typeof value !== "string") throw new Error("Text fields must be strings");
  return value.trim().slice(0, limit)
    .replace(/\bBearer\s+[A-Za-z0-9._~+/-]+=*/gi, "[REDACTED]")
    .replace(/\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g, "[REDACTED_EMAIL]")
    .replace(/(?<!\w)\+?\d[\d(). -]{7,}\d(?!\w)/g, "[REDACTED_PHONE]")
    .replace(/([?&](?:password|passwd|secret|token|session[_-]?id|key|api[_-]?key|code|auth)=)[^&#\s]+/gi, "$1[REDACTED]");
}

function base64url(input: string | Uint8Array): string {
  const bytes = typeof input === "string" ? new TextEncoder().encode(input) : input;
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function pemBytes(pem: string): ArrayBuffer {
  const value = pem.replace(/\\n/g, "\n").trim()
    .replace(/-----BEGIN PRIVATE KEY-----|-----END PRIVATE KEY-----|\s/g, "");
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes.buffer;
}

async function firebaseToken(): Promise<string> {
  const email = Deno.env.get("FIREBASE_CLIENT_EMAIL")!;
  const keyPem = Deno.env.get("FIREBASE_PRIVATE_KEY")!;
  const now = Math.floor(Date.now() / 1000);
  const head = base64url(JSON.stringify({ alg: "RS256", typ: "JWT" }));
  const payload = base64url(JSON.stringify({ iss: email, scope: "https://www.googleapis.com/auth/firebase.messaging", aud: "https://oauth2.googleapis.com/token", iat: now, exp: now + 3600 }));
  const unsigned = `${head}.${payload}`;
  const key = await crypto.subtle.importKey("pkcs8", pemBytes(keyPem), { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
  const signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(unsigned));
  const assertion = `${unsigned}.${base64url(new Uint8Array(signature))}`;
  const response = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer", assertion }),
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error("Phone push authorization failed");
  const data = await response.json();
  if (typeof data.access_token !== "string") throw new Error("Phone push authorization returned no token");
  return data.access_token;
}

async function pushToOwner(supabase: ReturnType<typeof createClient>, ownerId: string, notification: { id: string; title: string; body: string }) {
  // Claim before sending. This is at-most-once: ambiguous network failures never cause push spam.
  const { data: claimed, error: claimError } = await supabase.from("kxko_notifications")
    .update({ push_attempted_at: new Date().toISOString(), push_status: "pending" })
    .eq("id", notification.id).eq("owner_id", ownerId).is("push_attempted_at", null)
    .select("id").maybeSingle();
  if (claimError || !claimed) return;

  const { data: devices, error } = await supabase.from("fcm_devices")
    .select("token").eq("owner_id", ownerId).eq("app_id", "kxko-brief");
  if (error) throw error;
  if (!devices?.length) {
    await supabase.from("kxko_notifications").update({ push_status: "skipped" }).eq("id", notification.id);
    return;
  }

  let sent = 0;
  const projectId = Deno.env.get("FIREBASE_PROJECT_ID")!;
  const accessToken = await firebaseToken();
  for (const device of devices) {
    const response = await fetch(`https://fcm.googleapis.com/v1/projects/${encodeURIComponent(projectId)}/messages:send`, {
      method: "POST", headers: { Authorization: `Bearer ${accessToken}`, "Content-Type": "application/json" },
      body: JSON.stringify({ message: { token: device.token, data: { type: "kxko", title: notification.title, body: notification.body, notification_id: notification.id }, android: { priority: "HIGH" } } }),
      signal: AbortSignal.timeout(8000),
    });
    if (response.ok) sent++;
    else console.error("FCM delivery failed", response.status);
  }
  await supabase.from("kxko_notifications").update({ push_status: sent ? "sent" : "failed" }).eq("id", notification.id);
}

async function createNotification(supabase: ReturnType<typeof createClient>, ownerId: string, data: Record<string, unknown>) {
  const kind = data.kind;
  const allowed = ["permission", "question", "thought", "discovery", "activity", "problem"];
  if (typeof kind !== "string" || !allowed.includes(kind)) throw new Error("Unsupported notification kind");
  const row = {
    owner_id: ownerId,
    dedupe_key: cleanText(data.dedupe_key, 200),
    kind,
    title: cleanText(data.title, 120),
    body: cleanText(data.body, 500),
  };
  const { data: inserted, error } = await supabase.from("kxko_notifications").insert(row).select("id,title,body").maybeSingle();
  if (error?.code === "23505") return { duplicate: true };
  if (error || !inserted) throw error ?? new Error("Could not persist notification");
  try { await pushToOwner(supabase, ownerId, inserted); }
  catch (pushError) {
    await supabase.from("kxko_notifications").update({ push_status: "failed", push_attempted_at: new Date().toISOString() }).eq("id", inserted.id);
    console.error("Notification persisted but phone push failed", pushError);
  }
  return { duplicate: false, id: inserted.id };
}

Deno.serve(async (request: Request) => {
  if (request.method === "OPTIONS") return new Response("ok", { headers: cors });
  if (request.method !== "POST") return json({ error: "POST required" }, 405);
  const expected = Deno.env.get("KXKO_AGENT_SECRET") ?? "";
  const provided = request.headers.get("x-kxko-agent-key") ?? "";
  if (!secretMatches(provided, expected)) return json({ error: "Not allowed" }, 401);
  const ownerId = Deno.env.get("KXKO_OWNER_ID") ?? "";
  if (!/^[0-9a-f-]{36}$/i.test(ownerId)) return json({ error: "Kxko phone bridge is not configured" }, 503);
  const contentLength = Number(request.headers.get("content-length") ?? 0);
  if (contentLength > MAX_BODY) return json({ error: "Request too large" }, 413);

  try {
    const raw = await request.text();
    if (raw.length > MAX_BODY) return json({ error: "Request too large" }, 413);
    const body = JSON.parse(raw) as Record<string, unknown>;
    const command = body.command;
    const url = Deno.env.get("SUPABASE_URL");
    const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    if (!url || !serviceKey) return json({ error: "Backend is not configured" }, 503);
    const db = createClient(url, serviceKey, { auth: { persistSession: false, autoRefreshToken: false } });

    if (command === "poll") {
      const { data: messages, error: messageError } = await db.from("kxko_messages")
        .select("id,conversation_id,sender,message_type,body,reply_to,created_at")
        .eq("owner_id", ownerId).eq("sender", "user").is("agent_received_at", null)
        .order("created_at").limit(30);
      if (messageError) throw messageError;
      const { data: permissions, error: permissionError } = await db.from("kxko_permission_requests")
        .select("id,action,action_hash,status,expires_at")
        .eq("owner_id", ownerId).in("status", ["approved", "rejected"]).is("agent_seen_at", null).order("requested_at").limit(10);
      if (permissionError) throw permissionError;
      await db.from("kxko_permission_requests").update({ status: "expired" })
        .eq("owner_id", ownerId).eq("status", "pending").lt("expires_at", new Date().toISOString());
      return json({ messages: messages ?? [], permissions: permissions ?? [] });
    }

    if (command === "ack_messages") {
      const ids = body.ids;
      if (!Array.isArray(ids) || ids.length > 30 || ids.some((id) => typeof id !== "string" || !/^[0-9a-f-]{36}$/i.test(id))) throw new Error("Invalid message acknowledgement");
      if (ids.length) {
        const { error } = await db.from("kxko_messages").update({ agent_received_at: new Date().toISOString() })
          .eq("owner_id", ownerId).eq("sender", "user").is("agent_received_at", null).in("id", ids);
        if (error) throw error;
      }
      return json({ acknowledged: ids.length });
    }

    if (command === "ack_permissions") {
      const ids = body.ids;
      if (!Array.isArray(ids) || ids.length > 30 || ids.some((id) => typeof id !== "string" || !/^[0-9a-f-]{36}$/i.test(id))) throw new Error("Invalid permission acknowledgement");
      if (ids.length) {
        const { error } = await db.from("kxko_permission_requests").update({ agent_seen_at: new Date().toISOString() })
          .eq("owner_id", ownerId).eq("status", "rejected").is("agent_seen_at", null).in("id", ids);
        if (error) throw error;
      }
      return json({ acknowledged: ids.length });
    }

    if (command === "claim_permission") {
      const id = body.id;
      if (typeof id !== "string" || !/^[0-9a-f-]{36}$/i.test(id)) throw new Error("Invalid permission request id");
      const { data, error } = await db.from("kxko_permission_requests")
        .update({ status: "consumed", consumed_at: new Date().toISOString() })
        .eq("id", id).eq("owner_id", ownerId).eq("status", "approved").gt("expires_at", new Date().toISOString())
        .select("action,action_hash").maybeSingle();
      if (error) throw error;
      return data ? json({ claimed: true, ...data }) : json({ claimed: false }, 409);
    }

    if (command === "activity") {
      const source = cleanText(body.source_event_id, 200);
      const kind = cleanText(body.kind, 80);
      const summary = cleanText(body.summary, 2000);
      const outcome = body.outcome;
      if (!["succeeded", "failed", "blocked", "paused"].includes(String(outcome))) throw new Error("Invalid activity outcome");
      const details = body.details && typeof body.details === "object" ? body.details : {};
      const { error } = await db.from("kxko_activities").upsert({ owner_id: ownerId, source_event_id: source, kind, summary, outcome, details }, { onConflict: "owner_id,source_event_id", ignoreDuplicates: true });
      if (error) throw error;
      return json({ stored: true });
    }

    if (command === "thought") {
      const source = cleanText(body.source_event_id, 200);
      const category = body.category;
      if (!["idea", "reflection", "discovery", "investigation", "diary"].includes(String(category))) throw new Error("Invalid thought category");
      if (!["recorded", "generated"].includes(String(body.source_kind))) throw new Error("Invalid thought source kind");
      const { error } = await db.from("kxko_thoughts").upsert({ owner_id: ownerId, source_event_id: source, category, source_kind: body.source_kind, body: cleanText(body.body, 8000) }, { onConflict: "owner_id,source_event_id", ignoreDuplicates: true });
      if (error) throw error;
      return json({ stored: true });
    }

    if (command === "message") {
      const kind = body.message_type;
      if (!["message", "question"].includes(String(kind))) throw new Error("Invalid message type");
      const conversationId = String(body.conversation_id ?? "");
      if (!/^[0-9a-f-]{36}$/i.test(conversationId)) throw new Error("Invalid conversation id");
      const { error: conversationError } = await db.from("kxko_conversations").upsert({ id: conversationId, owner_id: ownerId, updated_at: new Date().toISOString() }, { onConflict: "id", ignoreDuplicates: true });
      if (conversationError) throw conversationError;
      const messageId = String(body.id ?? crypto.randomUUID());
      const { error } = await db.from("kxko_messages").upsert({ id: messageId, client_id: messageId, owner_id: ownerId, conversation_id: conversationId, sender: "kxko", message_type: kind, status: kind === "question" ? "pending" : "posted", body: cleanText(body.body, 4000) }, { onConflict: "id", ignoreDuplicates: true });
      if (error) throw error;
      return json({ id: messageId });
    }

    if (command === "notification") return json(await createNotification(db, ownerId, body));

    if (command === "permission_request") {
      const action = body.action;
      const hash = cleanText(body.action_hash, 128);
      const dedupe = `permission:${hash}`;
      const { data: requestRow, error } = await db.from("kxko_permission_requests").insert({
        owner_id: ownerId, dedupe_key: dedupe, action, action_hash: hash,
        summary: cleanText(body.summary, 200), reason: cleanText(body.reason, 1000),
        expires_at: new Date(Date.now() + 24 * 3600000).toISOString(),
      }).select("id").maybeSingle();
      if (error?.code === "23505") return json({ duplicate: true });
      if (error || !requestRow) throw error ?? new Error("Could not save permission request");
      await createNotification(db, ownerId, {
        dedupe_key: `permission:${requestRow.id}`, kind: "permission", title: "Kxko needs approval",
        body: "Open Kxko-brief to review a one-time permission request.",
      });
      return json({ id: requestRow.id });
    }

    return json({ error: "Unknown command" }, 400);
  } catch (error) {
    console.error("Kxko phone bridge error", error);
    return json({ error: error instanceof Error ? error.message : "Request failed" }, 400);
  }
});
