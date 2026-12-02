// Supabase Edge Function: forwards selected complex-work prompts to OpenRouter.
// The OpenRouter API key remains in Supabase Function Secrets and is never sent to Kxko.
// Required secrets: KXKO_AGENT_SECRET and OPENROUTER_API_KEY.
// Optional secrets: AI_ASSIST_MODEL, AI_ASSIST_TASKS.

import "jsr:@supabase/functions-js/edge-runtime.d.ts";

const setting = (name: string, fallback: string) => (Deno.env.get(name) ?? fallback).trim();
const MAX_PROMPT_CHARS = 40000;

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
  const configuredTasks = setting(
    "AI_ASSIST_TASKS",
    "complex_work,blender_planning,research_summary",
  ).split(",").map((item) => item.trim()).filter(Boolean);
  // complex_work is the agent's supported route and cannot be disabled by an
  // older allowlist secret that predates this integration.
  const allowed = new Set(["complex_work", "decision_eval", ...configuredTasks]);

  if (!allowed.has(task)) return json(403, { error: "task not allowed" });
  if (!prompt.trim()) return json(400, { error: "prompt missing" });
  if (prompt.length > MAX_PROMPT_CHARS) {
    return json(413, {
      error: "prompt too long",
      max_chars: MAX_PROMPT_CHARS,
      received_chars: prompt.length,
    });
  }

  // This is the same server-side key name used by the existing quiz integration.
  const apiKey = Deno.env.get("OPENROUTER_API_KEY") ?? "";
  if (!apiKey) return json(503, { error: "OpenRouter key not configured" });

  const primaryModel = task === "decision_eval"
    ? setting("AI_DECISION_MODEL", "openrouter/free")
    : setting("AI_ASSIST_MODEL", "openrouter/free");
  // Match the quiz function's existing free-model fallback when the primary
  // OpenRouter route is rate-limited. Never retry the same model twice.
  const models = [...new Set([
    primaryModel,
    "nvidia/nemotron-3.5-lightning:free",
  ])];
  let upstream: Response | null = null;
  let data: any = {};
  let selectedModel = primaryModel;
  for (const model of models) {
    selectedModel = model;
    try {
      upstream = await fetch("https://openrouter.ai/api/v1/chat/completions", {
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
    } catch {
      return json(502, { error: "OpenRouter connection failed" });
    }
    data = await upstream.json().catch(() => ({}));
    if (upstream.ok || upstream.status !== 429) break;
  }

  if (!upstream || !upstream.ok) {
    return json(upstream?.status === 429 ? 429 : 502, {
      error: "upstream error",
      status: upstream?.status ?? 502,
      detail: data?.error?.message ?? null,
    });
  }

  const raw = data?.choices?.[0]?.message?.content;
  const text = typeof raw === "string"
    ? raw
    : Array.isArray(raw)
    ? raw.filter((part) => typeof part?.text === "string").map((part) => part.text).join("\n")
    : "";
  if (!text.trim()) return json(502, { error: "OpenRouter returned no text" });

  return json(200, { task, model: data?.model ?? selectedModel, text });
});
