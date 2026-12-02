// Place at: supabase/functions/kxko-ai-assist/index.ts
// Forwards allowed task prompts from Kxko to OpenRouter.
// Settings come from Supabase function secrets, not from this file:
//   KXKO_AGENT_SECRET     shared agent secret (required)
//   AI_ASSIST_KEY_SECRET  name of the secret holding the OpenRouter key (default: openrouter_env)
//   AI_ASSIST_MODEL       model id (default: openrouter/free)
//   AI_ASSIST_TASKS       comma-separated allowed task types (default: blender_planning,research_summary)

import "jsr:@supabase/functions-js/edge-runtime.d.ts";

const setting = (name: string, fallback: string) => (Deno.env.get(name) ?? fallback).trim();

function constantTimeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const x = enc.encode(a);
  const y = enc.encode(b);
  let diff = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return json(405, { error: "POST only" });

  const agentSecret = Deno.env.get("KXKO_AGENT_SECRET") ?? "";
  const supplied = req.headers.get("x-kxko-agent-key") ?? "";
  if (!agentSecret || !constantTimeEqual(supplied, agentSecret)) {
    return json(401, { error: "unauthorized" });
  }

  let body: { task?: unknown; prompt?: unknown };
  try {
    body = await req.json();
  } catch {
    return json(400, { error: "invalid JSON" });
  }

  const task = typeof body.task === "string" ? body.task : "";
  const prompt = typeof body.prompt === "string" ? body.prompt : "";

  const allowed = setting("AI_ASSIST_TASKS", "blender_planning,research_summary")
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean);
  if (!allowed.includes(task)) return json(403, { error: "task not allowed" });
  if (!prompt.trim() || prompt.length > 20000) {
    return json(400, { error: "prompt missing or too long" });
  }

  const keyName = setting("AI_ASSIST_KEY_SECRET", "openrouter_env");
  const apiKey = Deno.env.get(keyName) ?? "";
  if (!apiKey) return json(503, { error: "cloud key not configured" });

  const model = setting("AI_ASSIST_MODEL", "openrouter/free");

  const upstream = await fetch("https://openrouter.ai/api/v1/chat/completions", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      model,
      messages: [{ role: "user", content: prompt }],
    }),
  });

  const data = await upstream.json().catch(() => ({}));
  if (!upstream.ok) {
    return json(upstream.status === 429 ? 429 : 502, {
      error: "upstream error",
      status: upstream.status,
      detail: data?.error?.message ?? null,
    });
  }

  const text = data?.choices?.[0]?.message?.content ?? "";
  return json(200, { task, model: data?.model ?? model, text });
});
