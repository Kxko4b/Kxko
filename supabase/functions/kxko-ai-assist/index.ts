// Kxko AI gateway: tries configured cloud providers in order, then returns
// a single successful JSON response to the local Kxko agent.
// Secrets stay in Supabase and are never returned or written to logs.

import "jsr:@supabase/functions-js/edge-runtime.d.ts";

const MAX_PROMPT_CHARS = 40000;
const PER_PROVIDER_TIMEOUT_MS = 8000;
const TOTAL_UPSTREAM_BUDGET_MS = 32000;

// Cerebras is disabled by default to prevent unexpected paid usage.
const CEREBRAS_PAID_ENABLED = (Deno.env.get("CEREBRAS_PAID_ENABLED") ?? "false").trim() === "true";

const DEFAULT_ROUTING: Record<string, string> = {
  OPENROUTER_API_KEY: "openrouter",
  "Kxko_Api#1": "groq",
  "Kxko_Api#3": "gemini",
  "Kxko_Api#5": "cloudflare",
  "Kxko_Api#6": "cerebras",
  "Kxko_Api#7": "cohere",
};

// Only configured providers with supported request adapters are allowed.
const ALLOWED_PROVIDERS = new Set([
  "openrouter", "groq", "gemini", "cloudflare", "cohere",
  ...(CEREBRAS_PAID_ENABLED ? ["cerebras"] : []),
]);

const MODEL_SETTINGS: Record<string, { env: string; fallback: string; fallbackEnv?: string }> = {
  // OpenRouter is pinned to its free-model router below; environment variables
  // cannot switch it to a paid model.
  openrouter: { env: "", fallback: "openrouter/free" },
  groq: { env: "AI_GROQ_MODEL", fallback: "openai/gpt-oss-120b", fallbackEnv: "AI_GROQ_FALLBACK_MODEL" },
  gemini: { env: "AI_GEMINI_MODEL", fallback: "gemini-3.8-flash", fallbackEnv: "AI_GEMINI_FALLBACK_MODEL" },
  cloudflare: { env: "AI_CLOUDFLARE_MODEL", fallback: "@cf/meta/llama-3.3-70b-instruct-fp8-fast", fallbackEnv: "AI_CLOUDFLARE_FALLBACK_MODEL" },
  cohere: { env: "AI_COHERE_MODEL", fallback: "command-r-08-2024" },
  cerebras: { env: "AI_CEREBRAS_MODEL", fallback: "llama3.1-8b" },
};

const setting = (name: string, fallback = "") =>
  (Deno.env.get(name) ?? fallback).trim();

// Per-model quota classification can be overridden in Supabase with
// AI_MODEL_QUOTA_POLICIES={"cohere/command-a-03-2025":"rpd"}.
// RPD-only models receive no artificial completion-token ceiling. Providers
// with token-throughput limits retain conservative output ceilings.
function quotaPolicy(provider: string, model: string): "rpd" | "token" | "mixed" {
  try {
    const raw = setting("AI_MODEL_QUOTA_POLICIES");
    if (raw) {
      const configured = JSON.parse(raw);
      const override = configured[provider + "/" + model] ?? configured[provider];
      if (override === "rpd" || override === "token" || override === "mixed") return override;
    }
  } catch {
    console.log("[KXKO_AI] invalid AI_MODEL_QUOTA_POLICIES; using provider defaults");
  }
  if (provider === "cohere") return "rpd";
  if (provider === "groq" || provider === "cloudflare" || provider === "cerebras") return "token";
  return "mixed";
}

function routing(): Record<string, string> {
  const raw = setting("AI_CREDENTIAL_PROVIDERS");
  if (!raw) return DEFAULT_ROUTING;
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("Expected a JSON object");
    }
    const result = { ...DEFAULT_ROUTING };
    for (const [name, provider] of Object.entries(parsed)) {
      if (typeof provider !== "string" || !ALLOWED_PROVIDERS.has(provider)) {
        console.log("[KXKO_AI] invalid_provider_mapping", JSON.stringify({ credential: name }));
        continue;
      }
      result[name] = provider;
    }
    // Preserve the explicit default mapping for Cerebras (#6) and Cohere (#7).
    return result;
  } catch {
    console.log("[KXKO_AI] AI_CREDENTIAL_PROVIDERS is invalid; using default routing");
    return DEFAULT_ROUTING;
  }
}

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

async function modelsFor(
  provider: string,
  task: string,
  credentialKey: string,
): Promise<string[]> {
  const cfg = MODEL_SETTINGS[provider];
  if (!cfg) return [];
  // OpenRouter uses a fixed router ID and has no model env var.
  // Handle it before reading cfg.env (which is intentionally empty).
  if (provider === "openrouter") {
    try {
      const response = await fetch("https://openrouter.ai/api/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const free = (data?.data ?? [])
          .filter((m: any) => typeof m?.id === "string")
          .filter((m: any) => Number(m?.pricing?.prompt ?? 1) === 0 && Number(m?.pricing?.completion ?? 1) === 0)
          .filter((m: any) => !/embedding|whisper|tts|speech|audio|image|video|guard/i.test(m.id))
          .map((m: any) => m.id);
        if (free.length) {
          console.log("[KXKO_AI] openrouter_free_models_discovered", JSON.stringify({ count: free.length }));
          return [...new Set(free)];
        }
      }
    } catch (error) {
      console.log("[KXKO_AI] openrouter_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return ["openrouter/free"];
  }
  let primary = setting(cfg.env, cfg.fallback);

  if (provider === "cerebras") {
    try {
      const response = await fetch("https://api.cerebras.ai/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const live = (data?.data ?? []).map((m: any) => m?.id)
          .filter((id: any) => typeof id === "string" && !/embedding|whisper|audio|image/i.test(id));
        if (live.length) return [...new Set(live)];
      }
    } catch (error) {
      console.log("[KXKO_AI] cerebras_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return primary ? [primary] : [];
  }

  if (provider === "cohere") {
    try {
      const response = await fetch("https://api.cohere.com/v2/models?limit=100", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const live = (data?.models ?? [])
          .filter((m: any) => Array.isArray(m?.endpoints) && m.endpoints.includes("chat"))
          .map((m: any) => m?.name ?? m?.id)
          .filter((id: any) => typeof id === "string" && id.length > 0);
        if (live.length) return [...new Set(live)];
      }
      console.log("[KXKO_AI] cohere_model_discovery_failed", JSON.stringify({ status: response.status }));
    } catch (error) {
      console.log("[KXKO_AI] cohere_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return primary ? [primary] : [];
  }

  if (provider === "groq") {
    try {
      const response = await fetch("https://api.groq.com/openai/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const live = (data?.data ?? [])
          .filter((m: any) => typeof m?.id === "string" && m?.active !== false)
          .map((m: any) => m.id)
          .filter((id: string) => !/whisper|embedding|tts|speech|audio|guard|moderation|safeguard/i.test(id));
        if (live.length) {
          console.log("[KXKO_AI] groq_live_models_discovered", JSON.stringify({ count: live.length, models: live }));
          return [...new Set(live)];
        }
      }
    } catch (error) {
      console.log("[KXKO_AI] groq_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return [...new Set([primary, "llama-3.1-8b-instant", "gemma2-9b-it", "qwen/qwen3-32b", "openai/gpt-oss-20b", "openai/gpt-oss-120b", setting(cfg.fallbackEnv ?? "")].filter(Boolean))];
  }

  if (provider === "sambanova") {
    // Free tier model allowlist; intersect with the account's live catalogue
    // so retired or unavailable model IDs are not sent.
    const freeModels = [
      "DeepSeek-V3.1",
      "DeepSeek-V3.2",
      "Meta-Llama-3.3-70B-Instruct",
      "gpt-oss-120b",
      "gemma-4-31B-it",
    ];
    try {
      const response = await fetch("https://api.sambanova.ai/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const available = new Set((data?.data ?? []).map((m: any) => m?.id).filter((id: any) => typeof id === "string"));
        const liveFree = freeModels.filter((id) => available.has(id));
        if (liveFree.length) return [...new Set([...liveFree.slice(0, 2), setting(cfg.fallbackEnv ?? "")].filter(Boolean))];
      }
    } catch (error) {
      console.log("[KXKO_AI] sambanova_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return [...new Set([...freeModels, setting(cfg.fallbackEnv ?? "")].filter(Boolean))];
  }

  if (provider === "cloudflare") {
    const accountId = setting("CLOUDFLARE_ACCOUNT_ID");
    if (!accountId) {
      console.log("[KXKO_AI] cloudflare_skipped_missing_account_id");
      return [];
    }
    try {
      const url = `https://api.cloudflare.com/client/v4/accounts/${encodeURIComponent(accountId)}/ai/models/search?task=Text%20Generation&per_page=100`;
      const response = await fetch(url, {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const catalog = Array.isArray(data?.result) ? data.result : [];
        const freeModels = catalog
          .filter((m: any) => (m?.properties?.task ?? m?.task) === "Text Generation")
          .filter((m: any) => m?.properties?.premium === false || m?.premium === false)
          .map((m: any) => m?.name ?? m?.id)
          .filter((id: any) => typeof id === "string" && id.startsWith("@cf/"));
        if (freeModels.length) {
          console.log("[KXKO_AI] cloudflare_free_models_discovered", JSON.stringify({ count: freeModels.length }));
          return [...new Set([...freeModels, setting(cfg.fallbackEnv ?? "")].filter(Boolean))];
        }
      } else {
        console.log("[KXKO_AI] cloudflare_model_discovery_failed", JSON.stringify({ status: response.status }));
      }
    } catch (error) {
      console.log("[KXKO_AI] cloudflare_model_discovery_failed", safeDetail(error, credentialKey));
    }
    // Safe free-tier fallback models; the dynamic catalogue is preferred.
    return [...new Set([
      "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
      "@cf/meta/llama-3.1-8b-instruct-fp8-fast",
      setting(cfg.fallbackEnv ?? ""),
    ].filter(Boolean))];
  }

  if (provider === "gemini") {
    try {
      const response = await fetch("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000", {
        headers: { "x-goog-api-key": credentialKey },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const live = (data?.models ?? [])
          .filter((m: any) => Array.isArray(m?.supportedGenerationMethods) && m.supportedGenerationMethods.includes("generateContent"))
          .map((m: any) => String(m.name ?? "").replace(/^models\//, ""))
          .filter((id: string) => id && !/embedding|aqa|veo|imagen|tts|audio|robotics/i.test(id));
        if (live.length) {
          console.log("[KXKO_AI] gemini_text_models_discovered", JSON.stringify({ count: live.length }));
          return [...new Set(live)];
        }
      }
    } catch (error) {
      console.log("[KXKO_AI] gemini_model_discovery_failed", safeDetail(error, credentialKey));
    }
  }
  const models = [primary];
  if (cfg.fallbackEnv) {
    const builtInFallback = provider === "gemini" ? "gemini-3.6-flash" : "";
    models.push(setting(cfg.fallbackEnv, builtInFallback));
  }
  return [...new Set(models.filter(Boolean))];
}

async function openRouterDailyQuotaCooldownUntil(): Promise<string | null> {
  // OpenRouter's free-models-per-day rejection is account-wide for this
  // credential. Read the last recorded daily-quota failure so later gateway
  // invocations do not keep sending requests that cannot succeed.
  const base = setting("SUPABASE_URL");
  const serviceKey = setting("SUPABASE_SERVICE_ROLE_KEY");
  if (!base || !serviceKey) return null;

  const since = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString();
  const params = new URLSearchParams({
    select: "created_at",
    provider: "eq.openrouter",
    credential: "eq.OPENROUTER_API_KEY",
    created_at: `gte.${since}`,
    error_detail: "ilike.*free-models-per-day*",
    order: "created_at.desc",
    limit: "1",
  });
  try {
    const response = await fetch(
      `${base.replace(/\/$/, "")}/rest/v1/kxko_provider_attempts?${params.toString()}`,
      {
        headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` },
        signal: AbortSignal.timeout(2000),
      },
    );
    if (!response.ok) {
      console.log("[KXKO_AI] openrouter_cooldown_lookup_failed", JSON.stringify({ status: response.status }));
      return null;
    }
    const rows = await response.json();
    if (!Array.isArray(rows) || !rows[0]?.created_at) return null;
    const until = new Date(new Date(rows[0].created_at).getTime() + 24 * 60 * 60 * 1000);
    return until.getTime() > Date.now() ? until.toISOString() : null;
  } catch (error) {
    console.log("[KXKO_AI] openrouter_cooldown_lookup_failed", safeDetail(error, serviceKey));
    return null;
  }
}

function quotaKind(detail: string): "rpd" | "token" | "rpm" | "unknown" {
  const normalized = detail.toLowerCase();
  if (/\brpd\b|requests per day|daily.{0,30}requests?|requests?.{0,30}daily|per-day request/.test(normalized)) return "rpd";
  if (/\btpm\b|\btpd\b|tokens per (minute|day)|token.{0,30}(quota|limit)|(?:quota|limit).{0,30}token/.test(normalized)) return "token";
  if (/\brpm\b|requests per minute|rate.?limit|too many requests/.test(normalized)) return "rpm";
  return "unknown";
}

function isDailyQuotaError(detail: string): boolean {
  return quotaKind(detail) === "rpd" ||
    /daily.{0,30}(token|quota|limit)|(?:token|quota|limit).{0,30}daily|tokens per day|tpd|daily allowance|per-day quota/i.test(detail);
}

function safeDetail(value: unknown, key: string): string {
  let detail = typeof value === "string" ? value : String(value ?? "Unknown provider error");
  if (key) detail = detail.split(key).join("[REDACTED]");
  return detail.replace(/\s+/g, " ").slice(0, 240);
}

async function persistProviderAttempts(attempts: any[], cycleId: string): Promise<void> {
  const base = setting("SUPABASE_URL");
  const key = setting("SUPABASE_SERVICE_ROLE_KEY");
  if (!base || !key || attempts.length === 0) {
    console.log("[KXKO_AI] provider_telemetry_not_persisted", JSON.stringify({ reason: "Supabase service credentials unavailable or no attempts" }));
    return;
  }
  const rows = attempts.map((a) => ({
    cycle_id: cycleId, credential: a.credential, provider: a.provider,
    model: a.model ?? "", status: a.status,
    outcome: a.status >= 200 && a.status < 300 ? "success" : a.status === 0 && String(a.detail ?? "").startsWith("Skipped:") ? "skipped" : "failure",
    error_category: a.status === 429 ? "quota_or_rate_limit"
      : a.status === 401 || a.status === 403 ? "authentication_or_permission"
      : a.status === 0 ? "transport_or_skipped"
      : a.status >= 500 ? "provider_or_gateway" : a.status >= 400 ? "request_or_model" : null,
    error_detail: a.detail ? String(a.detail).slice(0, 500) : null,
    elapsed_ms: Math.max(0, Math.min(600000, a.elapsed_ms || 0)),
  }));
  try {
    const response = await fetch(`${base.replace(/\/$/, "")}/rest/v1/kxko_provider_attempts`, {
      method: "POST",
      headers: { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json", Prefer: "return=minimal" },
      body: JSON.stringify(rows), signal: AbortSignal.timeout(2500),
    });
    if (!response.ok) console.log("[KXKO_AI] provider_telemetry_write_failed", JSON.stringify({ status: response.status }));
    else console.log("[KXKO_AI] provider_telemetry_saved", JSON.stringify({ cycle_id: cycleId, rows: rows.length }));
  } catch (error) {
    console.log("[KXKO_AI] provider_telemetry_write_failed", safeDetail(error, key));
  }
}

function retryDelayMs(response: Response, data: any): number {
  const rawDetail = typeof data?.error?.message === "string"
    ? data.error.message
    : typeof data?.error === "string" ? data.error : "";
  const parseDuration = (value: string | null): number => {
    if (!value) return 0;
    const trimmed = value.trim();
    const numeric = Number(trimmed);
    if (Number.isFinite(numeric) && numeric > 0) return numeric * 1000;
    const match = trimmed.match(/^(\d+(?:\.\d+)?)\s*(ms|s|m)$/i);
    if (!match) return 0;
    const amount = Number(match[1]);
    const unit = match[2].toLowerCase();
    return amount * (unit === "ms" ? 1 : unit === "m" ? 60000 : 1000);
  };

  const retryAfter = response.headers.get("retry-after");
  const headerDelay = parseDuration(retryAfter);
  if (headerDelay > 0) return Math.ceil(headerDelay);
  if (retryAfter) {
    const dateDelay = Date.parse(retryAfter) - Date.now();
    if (Number.isFinite(dateDelay) && dateDelay > 0) return Math.ceil(dateDelay);
  }

  const messageMatch = rawDetail.match(/try again in\s+(\d+(?:\.\d+)?)\s*(ms|s|m)/i);
  if (messageMatch) {
    return Math.ceil(Number(messageMatch[1]) *
      (messageMatch[2].toLowerCase() === "ms" ? 1 :
        messageMatch[2].toLowerCase() === "m" ? 60000 : 1000));
  }

  // Groq also exposes reset windows for token/request limits in response headers.
  return Math.max(
    parseDuration(response.headers.get("x-ratelimit-reset-tokens")),
    parseDuration(response.headers.get("x-ratelimit-reset-requests")),
  );
}

function extractText(provider: string, data: any): string {
  if (provider === "openrouter" || provider === "groq" || provider === "cloudflare" || provider === "cerebras") {
    const raw = data?.choices?.[0]?.message?.content;
    if (typeof raw === "string") return raw;
    if (Array.isArray(raw)) {
      return raw
        .filter((part: any) => typeof part?.text === "string")
        .map((part: any) => part.text)
        .join("\n");
    }
    return "";
  }

  if (provider === "gemini") {
    const parts = data?.candidates?.[0]?.content?.parts;
    return Array.isArray(parts)
      ? parts.filter((part: any) => typeof part?.text === "string").map((part: any) => part.text).join("\n")
      : "";
  }

  if (provider === "cohere") {
    const parts = data?.message?.content;
    return Array.isArray(parts)
      ? parts.filter((part: any) => typeof part?.text === "string").map((part: any) => part.text).join("\n")
      : "";
  }

  return Array.isArray(data?.content)
    ? data.content.filter((part: any) => typeof part?.text === "string").map((part: any) => part.text).join("\n")
    : "";
}

function requestFor(provider: string, key: string, model: string, prompt: string) {
  const rpdOnly = quotaPolicy(provider, model) === "rpd";
  const bearer = {
    Authorization: `Bearer ${key}`,
    "Content-Type": "application/json",
  };
  const chatBody = JSON.stringify({
    model,
    messages: [{ role: "user", content: prompt }],
    ...(provider === "groq" ? {
      ...(rpdOnly ? {} : { max_completion_tokens: prompt.length <= 14000 ? 2048 : 1024 }),
      response_format: { type: "json_object" },
      // These reasoning controls are GPT-OSS-specific; don't send them to Qwen.
      ...(model.startsWith("openai/gpt-oss") ? {
        reasoning_effort: "low",
        reasoning_format: "hidden",
      } : {}),
    } : {}),
  });

  switch (provider) {
    case "openrouter":
      return {
        url: "https://openrouter.ai/api/v1/chat/completions",
        headers: bearer,
        body: JSON.stringify({ model, messages: [{ role: "user", content: prompt }] }),
      };
    case "groq":
      return {
        url: "https://api.groq.com/openai/v1/chat/completions",
        headers: bearer,
        body: chatBody,
      };
    case "cerebras":
      return {
        url: "https://api.cerebras.ai/v1/chat/completions",
        headers: bearer,
        body: JSON.stringify({ model, messages: [{ role: "user", content: prompt }], ...(rpdOnly ? {} : { max_tokens: 4096 }) }),
      };
    case "cohere":
      return {
        url: "https://api.cohere.com/v2/chat",
        headers: bearer,
        body: JSON.stringify({
          model, messages: [{ role: "user", content: prompt }],
          ...(rpdOnly ? {} : { max_tokens: 4096 }),
          response_format: { type: "json_object" },
        }),
      };
    case "cloudflare": {
      const accountId = setting("CLOUDFLARE_ACCOUNT_ID");
      return {
        url: `https://api.cloudflare.com/client/v4/accounts/${encodeURIComponent(accountId)}/ai/v1/chat/completions`,
        headers: bearer,
        body: JSON.stringify({
          model,
          messages: [{ role: "user", content: prompt }],
          ...(rpdOnly ? {} : { max_tokens: 4096 }),
          response_format: { type: "json_object" },
        }),
      };
    }
    case "gemini":
      return {
        url: `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent`,
        headers: {
          "x-goog-api-key": key,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          contents: [{ role: "user", parts: [{ text: prompt }] }],
          generationConfig: {
            temperature: 0.2,
            ...(rpdOnly ? {} : { maxOutputTokens: 4096 }),
            responseMimeType: "application/json",
          },
        }),
      };
    default:
      throw new Error("Unsupported provider");
  }
}


type GroqModelAttempt = {
  ok: boolean;
  cancelled?: boolean;
  model: string;
  status: number;
  elapsed_ms: number;
  text?: string;
  detail: string | null;
};

function waitForGroqRetry(delayMs: number, signal: AbortSignal): Promise<boolean> {
  if (signal.aborted) return Promise.resolve(false);
  return new Promise((resolve) => {
    const finish = (completed: boolean) => {
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      resolve(completed);
    };
    const onAbort = () => finish(false);
    const timer = setTimeout(() => finish(true), delayMs);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

async function requestGroqModel(
  credential: { name: string; provider: string; key: string },
  model: string,
  prompt: string,
  deadline: number,
  cancelSignal: AbortSignal,
): Promise<GroqModelAttempt> {
  const started = Date.now();
  let retries = 0;
  const request = requestFor("groq", credential.key, model, prompt);

  while (true) {
    const remaining = deadline - Date.now();
    if (remaining <= 1000) {
      return {
        ok: false, model, status: 0, elapsed_ms: Date.now() - started,
        detail: "The shared upstream time budget expired",
      };
    }

    const controller = new AbortController();
    const cancelRequest = () => controller.abort();
    cancelSignal.addEventListener("abort", cancelRequest, { once: true });
    const timeout = setTimeout(
      () => controller.abort(),
      Math.min(PER_PROVIDER_TIMEOUT_MS, remaining),
    );

    let response: Response;
    let data: any = {};
    try {
      response = await fetch(request.url, {
        method: "POST",
        headers: request.headers,
        body: request.body,
        signal: controller.signal,
      });
      data = await response.json().catch(() => ({}));
    } catch (error) {
      if (cancelSignal.aborted) {
        return {
          ok: false, cancelled: true, model, status: 0,
          elapsed_ms: Date.now() - started, detail: null,
        };
      }
      return {
        ok: false, model, status: 0, elapsed_ms: Date.now() - started,
        detail: safeDetail(error, credential.key),
      };
    } finally {
      clearTimeout(timeout);
      cancelSignal.removeEventListener("abort", cancelRequest);
    }

    if (!response.ok) {
      const rawDetail = typeof data?.error?.message === "string"
        ? data.error.message
        : typeof data?.error === "string"
        ? data.error
        : "Provider returned HTTP error";

      // Daily token exhaustion is model-specific: record it and let the
      // parallel race finish with the other models. Only short-lived 429s
      // are eligible for a delayed retry.
      if (
        response.status === 429 &&
        !isDailyQuotaError(rawDetail) &&
        retries < 1
      ) {
        const delay = retryDelayMs(response, data);
        if (
          delay > 0 &&
          delay <= 1500 &&
          Date.now() + delay + PER_PROVIDER_TIMEOUT_MS + 1000 < deadline
        ) {
          retries++;
          console.log("[KXKO_AI] groq_parallel_rate_limit_wait", JSON.stringify({
            credential: credential.name, model, retry: retries,
            max_retries: 1, delay_ms: delay,
          }));
          const waited = await waitForGroqRetry(delay + 250, cancelSignal);
          if (!waited) {
            return {
              ok: false, cancelled: true, model, status: 0,
              elapsed_ms: Date.now() - started, detail: null,
            };
          }
          continue;
        }
      }

      return {
        ok: false, model, status: response.status,
        elapsed_ms: Date.now() - started,
        detail: safeDetail(rawDetail, credential.key),
      };
    }

    const output = extractText("groq", data).trim();
    if (!output) {
      return {
        ok: false, model, status: 502, elapsed_ms: Date.now() - started,
        detail: "Provider returned no text",
      };
    }
    return {
      ok: true, model, status: response.status,
      elapsed_ms: Date.now() - started, text: output, detail: null,
    };
  }
}

async function attemptGroqModelsInParallel(
  credential: { name: string; provider: string; key: string },
  models: string[],
  prompt: string,
  deadline: number,
  attempts: Array<{
    credential: string; provider: string; model: string; status: number;
    elapsed_ms: number; detail: string | null;
  }>,
): Promise<{ model: string; text: string; elapsed_ms: number } | null> {
  const candidates = [...new Set(models)].slice(0, 4);
  const estimatedPromptTokens = Math.ceil(prompt.length / 4);
  if (estimatedPromptTokens > 5000) {
    attempts.push({
      credential: credential.name, provider: "groq", model: "",
      status: 413, elapsed_ms: 0,
      detail: "Prompt too large for Groq free-tier token-per-minute budget",
    });
    return null;
  }

  // Sequential requests protect the shared free quota. A 401/403/429 applies
  // to the credential, so do not burn further requests on the same key.
  for (const model of candidates) {
    if (Date.now() + 1000 >= deadline) break;
    const result = await requestGroqModel(
      credential, model, prompt, deadline, new AbortController().signal,
    );
    const entry = {
      credential: credential.name, provider: "groq", model: result.model,
      status: result.status, elapsed_ms: result.elapsed_ms, detail: result.detail,
    };
    attempts.push(entry);
    if (result.ok && result.text) {
      console.log("[KXKO_AI] groq_model_succeeded", JSON.stringify({
        credential: credential.name, model, elapsed_ms: result.elapsed_ms,
      }));
      return { model, text: result.text, elapsed_ms: result.elapsed_ms };
    }
    console.log("[KXKO_AI] groq_model_failed", JSON.stringify(entry));
    if ([401, 403, 429].includes(result.status)) break;
  }
  return null;
}
async function attemptProviderModelsInParallel(
  credential: { name: string; provider: string; key: string },
  models: string[], prompt: string, deadline: number,
  attempts: Array<{ credential: string; provider: string; model: string; status: number; elapsed_ms: number; detail: string | null }>,
): Promise<{ model: string; text: string; elapsed_ms: number } | null> {
  // Probe up to four models sequentially so model-specific failures can fall
  // through to alternatives without flooding providers with parallel requests.
  // A 401/403/429 is credential-level: stop rather than waste calls on the same key.
  const candidates = [...new Set(models)].slice(0, 4);
  for (const model of candidates) {
    const started = Date.now();
    const remaining = deadline - started;
    if (remaining <= 1000) break;

    try {
      const request = requestFor(credential.provider, credential.key, model, prompt);
      const response = await fetch(request.url, {
        method: "POST",
        headers: request.headers,
        body: request.body,
        signal: AbortSignal.timeout(Math.min(PER_PROVIDER_TIMEOUT_MS, remaining)),
      });
      const data = await response.json().catch(() => ({}));
      const elapsed_ms = Date.now() - started;

      if (!response.ok) {
        const raw = typeof data?.error?.message === "string" ? data.error.message :
          typeof data?.error === "string" ? data.error :
          typeof data?.message === "string" ? data.message : "Provider returned HTTP error";
        const detail = safeDetail(raw, credential.key);
        attempts.push({
          credential: credential.name, provider: credential.provider, model,
          status: response.status, elapsed_ms, detail,
        });
        console.log("[KXKO_AI] model_failed", JSON.stringify({
          credential: credential.name, provider: credential.provider,
          model, status: response.status, elapsed_ms, detail,
        }));

        if ([401, 403, 429].includes(response.status)) {
          console.log("[KXKO_AI] provider_skipped_after_quota_or_auth_failure", JSON.stringify({
            credential: credential.name, provider: credential.provider,
            model, status: response.status, daily_quota: isDailyQuotaError(raw), quota_kind: quotaKind(raw),
            remaining_models_skipped: Math.max(0, candidates.length - candidates.indexOf(model) - 1),
            reason: response.status === 429 ? "Credential rate limit or quota exhausted" : "Credential authentication or permission failure",
          }));
          break;
        }
        // Model-specific failures (e.g. retired model IDs) may use the one
        // remaining candidate. Never fan out across the full catalogue.
        continue;
      }

      const text = extractText(credential.provider, data).trim();
      if (!text) {
        const detail = "Provider returned no text";
        attempts.push({
          credential: credential.name, provider: credential.provider, model,
          status: 502, elapsed_ms, detail,
        });
        console.log("[KXKO_AI] model_failed", JSON.stringify({
          credential: credential.name, provider: credential.provider,
          model, status: 502, elapsed_ms, detail,
        }));
        continue;
      }

      attempts.push({
        credential: credential.name, provider: credential.provider, model,
        status: response.status, elapsed_ms, detail: null,
      });
      console.log("[KXKO_AI] model_succeeded", JSON.stringify({
        credential: credential.name, provider: credential.provider,
        model, status: response.status, elapsed_ms,
      }));
      return { model, text, elapsed_ms };
    } catch (error) {
      const elapsed_ms = Date.now() - started;
      const detail = safeDetail(error, credential.key);
      attempts.push({
        credential: credential.name, provider: credential.provider, model,
        status: 0, elapsed_ms, detail,
      });
      console.log("[KXKO_AI] model_transport_failed", JSON.stringify({
        credential: credential.name, provider: credential.provider,
        model, elapsed_ms, detail,
      }));
    }
  }
  return null;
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
  const allowedTasks = new Set([
    "complex_work", "decision_eval", ...configuredTasks,
  ]);

  if (!allowedTasks.has(task)) return json(403, { error: "task not allowed" });
  if (!prompt.trim()) return json(400, { error: "prompt missing" });
  if (prompt.length > MAX_PROMPT_CHARS) {
    return json(413, {
      error: "prompt too long",
      max_chars: MAX_PROMPT_CHARS,
      received_chars: prompt.length,
    });
  }

  const routeMap = routing();
  const credentials = Object.entries(routeMap).map(([name, provider]) => ({
    name, provider, key: setting(name),
  }));
  const configuredCredentials = credentials.filter((item) => item.key);
  const supported = configuredCredentials.filter((item) =>
    ALLOWED_PROVIDERS.has(item.provider) &&
    (item.provider !== "cerebras" || CEREBRAS_PAID_ENABLED)
  );
  const disabledPaid = configuredCredentials.filter((item) =>
    item.provider === "cerebras" && !CEREBRAS_PAID_ENABLED
  );
  const unsupported = configuredCredentials.filter((item) => !ALLOWED_PROVIDERS.has(item.provider));
  const expectedNames = Object.keys(routeMap);

  console.log("[KXKO_AI] credential_inventory", JSON.stringify(expectedNames.map((name) => {
    const item = credentials.find((entry) => entry.name === name);
    return {
      credential: name,
      configured: Boolean(item?.key),
      provider: item?.provider ?? null,
    };
  })));

  if (!supported.length) {
    return json(503, {
      error: "No supported AI API credentials configured",
      expected_credentials: expectedNames,
      missing_credentials: credentials.filter((item) => !item.key).map((item) => item.name),
      unsupported_credentials: unsupported.map((item) => item.name),
    });
  }

  const attempts: Array<{
    credential: string;
    provider: string;
    model: string;
    status: number;
    elapsed_ms: number;
    detail: string | null;
  }> = [];

  const deadline = Date.now() + TOTAL_UPSTREAM_BUDGET_MS;
  const cycleId = crypto.randomUUID();
  for (const item of disabledPaid) attempts.push({
    credential: item.name, provider: item.provider, model: "", status: 0,
    elapsed_ms: 0, detail: "Skipped: paid provider disabled to prevent unexpected charges",
  });
  let firstWinner: { task: string; provider: string; credential: string; model: string; text: string } | null = null;
  for (const credential of supported) {
    if (credential.provider === "openrouter") {
      const cooldownUntil = await openRouterDailyQuotaCooldownUntil();
      if (cooldownUntil) {
        const detail = `Skipped: OpenRouter free daily quota was already exhausted; cooling down until ${cooldownUntil}`;
        attempts.push({
          credential: credential.name, provider: credential.provider, model: "",
          status: 0, elapsed_ms: 0, detail,
        });
        console.log("[KXKO_AI] provider_skipped_daily_quota_cooldown", JSON.stringify({
          credential: credential.name, provider: credential.provider,
          retry_after: cooldownUntil,
        }));
        continue;
      }
    }
    const models = await modelsFor(credential.provider, task, credential.key);
    if (!models.length) {
      attempts.push({
        credential: credential.name,
        provider: credential.provider,
        model: "",
        status: 0,
        elapsed_ms: 0,
        detail: "No model configured for this provider",
      });
      console.log("[KXKO_AI] provider_skipped", JSON.stringify({
        credential: credential.name,
        provider: credential.provider,
        reason: "no_model",
      }));
      continue;
    }

    if (credential.provider === "groq" || credential.provider === "openrouter" ||
        credential.provider === "gemini" || credential.provider === "cloudflare" ||
        credential.provider === "cohere" || credential.provider === "cerebras") {
      const winner = credential.provider === "groq"
        ? await attemptGroqModelsInParallel(credential, models, prompt, deadline, attempts)
        : await attemptProviderModelsInParallel(credential, models, prompt, deadline, attempts);
      if (winner) {
        if (!firstWinner) firstWinner = {
          task, provider: credential.provider, credential: credential.name,
          model: winner.model, text: winner.text,
        };
        // Stop at the first successful provider; probing more burns quota.
        break;
      }
      if (Date.now() >= deadline) {
        console.log("[KXKO_AI] total_upstream_budget_exhausted");
        break;
      }
      // The bounded candidate set was exhausted or the credential was
      // skipped after a credential-level quota/authentication failure.
      continue;
    }

    let providerSucceeded = false;
    for (const model of models) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) break;

      const started = Date.now();
      const request = requestFor(credential.provider, credential.key, model, prompt);
      let response: Response | undefined;
      let data: any = {};
      let transportFailed = false;
      let groqRetries = 0;
      let geminiRetried = false;

      // Rate limits are temporary refusals, not permanent provider failures.
      // Wait for the provider's reset hint and ask again, but stay inside the
      // overall Edge Function budget and never retry billing/auth/daily quota errors.
      while (true) {
        const remaining = deadline - Date.now();
        if (remaining <= 1000) break;
        try {
          response = await fetch(request.url, {
            method: "POST",
            headers: request.headers,
            body: request.body,
            signal: AbortSignal.timeout(Math.min(PER_PROVIDER_TIMEOUT_MS, remaining)),
          });
          data = await response.json().catch(() => ({}));
        } catch (error) {
          transportFailed = true;
          const failure = {
            credential: credential.name,
            provider: credential.provider,
            model,
            status: 0,
            elapsed_ms: Date.now() - started,
            detail: safeDetail(error, credential.key),
          };
          attempts.push(failure);
          console.log("[KXKO_AI] credential_transport_failed", JSON.stringify(failure));
          break;
        }

        if (credential.provider === "groq" && response.status === 429 && groqRetries < 2) {
          const delay = retryDelayMs(response, data);
          // Keep enough time for another full provider request before retrying.
          if (delay > 0 && delay <= 1500 && Date.now() + delay + PER_PROVIDER_TIMEOUT_MS + 1000 < deadline) {
            groqRetries++;
            console.log("[KXKO_AI] groq_rate_limit_wait", JSON.stringify({
              credential: credential.name, model, retry: groqRetries,
              max_retries: 2, delay_ms: delay, status: response.status,
            }));
            await new Promise((resolve) => setTimeout(resolve, delay + 250));
            continue;
          }
        }

        if (credential.provider === "gemini" && response.status === 503 && !geminiRetried) {
          const delay = 1200;
          if (Date.now() + delay + PER_PROVIDER_TIMEOUT_MS + 1000 < deadline) {
            geminiRetried = true;
            console.log("[KXKO_AI] gemini_transient_wait", JSON.stringify({
              credential: credential.name, model, delay_ms: delay, status: response.status,
            }));
            await new Promise((resolve) => setTimeout(resolve, delay));
            continue;
          }
        }
        break;
      }

      if (transportFailed) break;
      if (!response) break;
      if (!response.ok) {
        const rawDetail = typeof data?.error?.message === "string"
          ? data.error.message
          : typeof data?.message === "string"
          ? data.message
          : typeof data?.detail === "string"
          ? data.detail
          : typeof data?.error === "string" ? data.error : "Provider returned HTTP error";
        const failure = {
          credential: credential.name,
          provider: credential.provider,
          model,
          status: response.status,
          elapsed_ms: Date.now() - started,
          detail: safeDetail(rawDetail, credential.key),
        };
        attempts.push(failure);
        console.log("[KXKO_AI] credential_failed", JSON.stringify(failure));

        // Quota/rate-limit and authentication failures apply to the provider
        // credential, not to an individual model. Do not waste time probing
        // every model with the same exhausted or invalid key.
        if (response.status === 429 || response.status === 401 || response.status === 403) {
          console.log("[KXKO_AI] provider_skipped_after_quota_or_auth_failure", JSON.stringify({
            credential: credential.name, provider: credential.provider,
            model, status: response.status,
            daily_quota: isDailyQuotaError(rawDetail), quota_kind: quotaKind(rawDetail),
          }));
          break;
        }
        const retryableModelFailure =
          response.status === 400 || response.status === 404 ||
          response.status === 408 || response.status === 413 ||
          response.status === 429 || response.status === 500 ||
          response.status === 502 || response.status === 503 ||
          response.status === 504;
        if (
          models.indexOf(model) < models.length - 1 &&
          retryableModelFailure &&
          response.status !== 401 && response.status !== 403
        ) {
          console.log("[KXKO_AI] trying_model_fallback", JSON.stringify({
            credential: credential.name, provider: credential.provider,
            failed_model: model, next_model: models[models.indexOf(model) + 1],
            status: response.status,
          }));
          continue;
        }
        break;
      }

      const output = extractText(credential.provider, data).trim();
      if (output) {
        const elapsed = Date.now() - started;
        console.log("[KXKO_AI] credential_succeeded", JSON.stringify({
          credential: credential.name,
          provider: credential.provider,
          model,
          elapsed_ms: elapsed,
        }));
        attempts.push({
          credential: credential.name, provider: credential.provider, model,
          status: response.status, elapsed_ms: elapsed, detail: null,
        });
        if (!firstWinner) firstWinner = {
          task, provider: credential.provider, credential: credential.name,
          model, text: output,
        };
        providerSucceeded = true;
        break;
      }

      const failure = {
        credential: credential.name,
        provider: credential.provider,
        model,
        status: 502,
        elapsed_ms: Date.now() - started,
        detail: "Provider returned no text",
      };
      attempts.push(failure);
      console.log("[KXKO_AI] credential_failed", JSON.stringify(failure));
      if (models.indexOf(model) < models.length - 1) continue;
      break;
    }

    if (providerSucceeded) continue;
    if (Date.now() >= deadline) {
      console.log("[KXKO_AI] total_upstream_budget_exhausted");
      break;
    }
  }

  await persistProviderAttempts(attempts, cycleId);
  if (firstWinner) {
    return json(200, {
      ...firstWinner, cycle_id: cycleId, attempts,
      disabled_paid_credentials: disabledPaid.map((item) => item.name),
    });
  }
  return json(502, {
    error: "All configured AI credentials failed or the total provider budget expired",
    cycle_id: cycleId, attempts,
    missing_credentials: credentials.filter((item) => !item.key).map((item) => item.name),
    supported_credentials: supported.map((item) => ({ name: item.name, provider: item.provider })),
    disabled_paid_credentials: disabledPaid.map((item) => item.name),
    unsupported_credentials: unsupported.map((item) => item.name),
    total_budget_ms: TOTAL_UPSTREAM_BUDGET_MS,
  });
});
