// Kxko AI gateway: tries configured cloud providers in order, then returns
// a single successful JSON response to the local Kxko agent.
// Secrets stay in Supabase and are never returned or written to logs.

import "jsr:@supabase/functions-js/edge-runtime.d.ts";

const MAX_PROMPT_CHARS = 40000;
const PER_PROVIDER_TIMEOUT_MS = 8000;
const TOTAL_UPSTREAM_BUDGET_MS = 80000;

// Cerebras is disabled by default to prevent unexpected paid usage.
const CEREBRAS_PAID_ENABLED = (Deno.env.get("CEREBRAS_PAID_ENABLED") ?? "false").trim() === "true";
// Automatic fallback sweeps only call free/free-tier providers and models.
// OpenAI is a paid API and is excluded unless the owner explicitly opts in.
// Other configured free-tier credentials are all included in the sweep.
const PAID_PROVIDERS_ENABLED = (Deno.env.get("KXKO_ALLOW_PAID_PROVIDERS") ?? "false")
  .trim().toLowerCase() === "true";

const DEFAULT_ROUTING: Record<string, string> = {
  // Qwen on Groq is Kxko's preferred hosted decision model. Keep it first;
  // subsequent independent configured free credentials are fallbacks when its
  // quota is exhausted. Add every available free provider credential.
  "Kxko_Api#1": "groq",
  "Kxko_Api#3": "gemini",
  "KXKO_API#7": "cohere",
  "Kxko_Api#5": "cloudflare",
  "KXKO_API#10": "requesty",
  OPENROUTER_API_KEY: "openrouter",
  // Paid providers are opt-in only; do not call them in automatic fallback.
  ...(PAID_PROVIDERS_ENABLED ? { "KXKO_API#11": "openai" } : {}),
  // Kxko_Api#6 is reserved exclusively for explicit NVIDIA problem escalation.
};

// Only configured providers with supported request adapters are allowed.
const ALLOWED_PROVIDERS = new Set([
  "openrouter", "groq", "gemini", "cloudflare", "cohere", "requesty", "nvidia", "novita", "sambanova",
  ...(PAID_PROVIDERS_ENABLED ? ["openai"] : []),
  ...(CEREBRAS_PAID_ENABLED ? ["cerebras"] : []),
]);

const MODEL_SETTINGS: Record<string, { env: string; fallback: string; fallbackEnv?: string }> = {
  // OpenRouter is pinned to its free-model router below; environment variables
  // cannot switch it to a paid model.
  openrouter: { env: "", fallback: "openrouter/free" },
  openai: { env: "AI_OPENAI_MODEL", fallback: "gpt-4.1-mini" },
  groq: { env: "AI_GROQ_MODEL", fallback: "openai/gpt-oss-120b", fallbackEnv: "AI_GROQ_FALLBACK_MODEL" },
  gemini: { env: "AI_GEMINI_MODEL", fallback: "gemini-3.8-flash", fallbackEnv: "AI_GEMINI_FALLBACK_MODEL" },
  cloudflare: { env: "AI_CLOUDFLARE_MODEL", fallback: "@cf/meta/llama-3.3-70b-instruct-fp8-fast", fallbackEnv: "AI_CLOUDFLARE_FALLBACK_MODEL" },
  cohere: { env: "AI_COHERE_MODEL", fallback: "command-a-03-2025" },
  // These defaults are explicitly free-tier models; do not silently route to paid models.
  // Novita's official catalogue currently marks Ling 3.0 Tiny and Macaron V1 Tall
  // at $0/M input and output. Intersect these exact IDs with this key's live catalogue.
  novita: { env: "AI_NOVITA_MODEL", fallback: "inclusionai/ling-3.0-tiny" },
  requesty: { env: "", fallback: "nvidia/nemotron-3-super-120b-a12b" },
  nvidia: { env: "AI_NVIDIA_MODEL", fallback: "" },
  cerebras: { env: "AI_CEREBRAS_MODEL", fallback: "llama3.1-8b" },
  sambanova: { env: "AI_SAMBANOVA_MODEL", fallback: "Meta-Llama-3.3-70B-Instruct" },
};

const setting = (name: string, fallback = "") =>
  name ? (Deno.env.get(name) ?? fallback).trim() : fallback.trim();

// Quota type is model/provider-specific. Override in Supabase with
// AI_MODEL_QUOTA_POLICIES={"requesty":"rpd","cohere":"rpd"}.
// RPD-only models are not artificially truncated by completion-token ceilings.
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
  if (provider === "requesty" || provider === "cohere") return "rpd";
  if (provider === "groq" || provider === "cloudflare" || provider === "cerebras" || provider === "novita") return "token";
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
      // Never allow the NVIDIA credential into ordinary provider sweeps.
      // It is read only by the explicit problem_escalation branch below.
      if (name.trim().toLowerCase() === "kxko_api#6") {
        console.log("[KXKO_AI] reserved_nvidia_credential_excluded", JSON.stringify({ credential: name }));
        continue;
      }
      if (typeof provider !== "string" || !ALLOWED_PROVIDERS.has(provider)) {
        console.log("[KXKO_AI] invalid_provider_mapping", JSON.stringify({ credential: name }));
        continue;
      }
      result[name] = provider;
    }
    // Preserve explicit default mappings for existing supported credentials. Novita is disabled until billing is verified.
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
  if (provider === "openai") {
    try {
      const response = await fetch("https://api.openai.com/v1/models", {
        headers: { Authorization: "Bearer " + credentialKey },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const live = (data?.data ?? []).map((m: any) => m?.id)
          .filter((id: any) => typeof id === "string" && id.length > 0)
          .filter((id: string) => !/embedding|whisper|tts|speech|audio|image|video|moderation|realtime|transcri|search/i.test(id));
        return [...new Set([setting(cfg.env, cfg.fallback), ...live].filter(Boolean))];
      }
      console.log("[KXKO_AI] openai_model_discovery_failed", JSON.stringify({ status: response.status }));
    } catch (error) {
      console.log("[KXKO_AI] openai_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return [setting(cfg.env, cfg.fallback)].filter(Boolean);
  }
  if (provider === "openrouter") {
    try {
      const response = await fetch("https://openrouter.ai/api/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const free: string[] = (data?.data ?? [])
          .filter((m: any) => typeof m?.id === "string")
          .filter((m: any) => Number(m?.pricing?.prompt ?? 1) === 0 && Number(m?.pricing?.completion ?? 1) === 0)
          .filter((m: any) => !/embedding|whisper|tts|speech|audio|image|video|guard|deepseek|anthropic/i.test(m.id))
          .map((m: any) => m.id);
        if (free.length) {
          const nonMeta = free.filter((id) => !/meta[-/]?llama|llama-3/i.test(id));
          const meta = free.filter((id) => /meta[-/]?llama|llama-3/i.test(id));
          const ordered = [...new Set([...nonMeta, ...meta])];
          console.log("[KXKO_AI] openrouter_free_models_discovered", JSON.stringify({
            count: ordered.length, meta_models_demoted: meta.length,
          }));
          return ordered;
        }
      }
    } catch (error) {
      console.log("[KXKO_AI] openrouter_model_discovery_failed", safeDetail(error, credentialKey));
    }
    // Do not fall back to the dynamic openrouter/free router when its
    // catalogue cannot be checked: it could select an owner-disabled family.
    return [];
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
        const live: string[] = (data?.data ?? []).map((m: any) => m?.id)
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
        const live: string[] = (data?.models ?? [])
          .filter((m: any) => Array.isArray(m?.endpoints) && m.endpoints.includes("chat"))
          .map((m: any) => m?.name ?? m?.id)
          .filter((id: any) => typeof id === "string" && id.length > 0);
        // This account's successful structured-output model is command-a-03-2025.
        // Prefer it alone instead of parallel-probing Aya models that reject response_format.
        const structuredOutputModel = live.find((id: string) => id === "command-a-03-2025");
        const compatible = live.filter((id: string) => !/vision|embed|rerank/i.test(id));
        if (structuredOutputModel) return [...new Set([structuredOutputModel, ...compatible])];
        if (compatible.length) return [...new Set(compatible)];
      }
      console.log("[KXKO_AI] cohere_model_discovery_failed", JSON.stringify({ status: response.status }));
    } catch (error) {
      console.log("[KXKO_AI] cohere_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return primary ? [primary] : [];
  }

  if (provider === "novita") {
    // Use only IDs listed as $0 input/$0 output in Novita's official model catalogue.
    // The selected model is still checked against this key's live /v1/models response.
    const officiallyFreeModels = [
      "inclusionai/ling-3.0-tiny",
      "mindai/macaron-v1-tall",
    ];
    const freeCandidates = [
      ...(officiallyFreeModels.includes(primary) ? [primary] : []),
      ...officiallyFreeModels,
    ];
    try {
      const response = await fetch("https://api.novita.ai/openai/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const available = new Set((data?.data ?? [])
          .map((m: any) => m?.id)
          .filter((id: any) => typeof id === "string"));
        const selected = freeCandidates.find((id) => available.has(id));
        if (selected) {
          console.log("[KXKO_AI] novita_free_model_selected", JSON.stringify({ model: selected }));
          return [selected];
        }
        console.log("[KXKO_AI] novita_no_known_free_model_available", JSON.stringify({
          available_count: available.size,
          checked_free_models: freeCandidates.length,
        }));
        return [];
      }
      console.log("[KXKO_AI] novita_model_discovery_failed", JSON.stringify({ status: response.status }));
    } catch (error) {
      console.log("[KXKO_AI] novita_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return [];
  }

  if (provider === "requesty") {
    // Requesty's published Free plan currently exposes these zero-cost chat models.
    // Match the account's live catalogue by exact ID or provider-prefixed suffix.
    // Do not use any paid Requesty model as an automatic fallback.
    const freeCandidates = [
      // NVIDIA/Nemotron is reserved for explicit owner-authorized development
      // and debugging. It must not be used through Requesty as a hidden fallback.
      "gemma-4-31b-it",
    ];
    try {
      const response = await fetch("https://router.requesty.ai/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const available = (data?.data ?? [])
          .map((m: any) => m?.id)
          .filter((id: any) => typeof id === "string");
        const selected = freeCandidates
          .map((candidate) => {
            const base = candidate.split("/").pop()!.toLowerCase();
            return available.find((id: string) => {
              const normalized = id.toLowerCase();
              return normalized === candidate.toLowerCase() ||
                normalized === base ||
                normalized.endsWith("/" + base) ||
                normalized.endsWith("-" + base);
            });
          })
          .find(Boolean);
        if (selected) {
          console.log("[KXKO_AI] requesty_free_model_selected", JSON.stringify({
            model: selected, free_candidates_available: true,
          }));
          return [selected];
        }
        console.log("[KXKO_AI] requesty_no_known_free_model_available", JSON.stringify({
          available_count: available.length,
          checked_free_models: freeCandidates.length,
        }));
        return [];
      }
      console.log("[KXKO_AI] requesty_model_discovery_failed", JSON.stringify({ status: response.status }));
    } catch (error) {
      console.log("[KXKO_AI] requesty_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return [];
  }

  if (provider === "nvidia") {
    // Discover live NVIDIA models, but avoid StarCoder/code-completion-only
    // catalogue entries: escalation requires a general chat/reasoning model.
    try {
      const response = await fetch("https://integrate.api.nvidia.com/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (!response.ok) {
        console.log("[KXKO_AI] nvidia_model_discovery_failed", JSON.stringify({ status: response.status }));
        return [];
      }
      const data = await response.json();
      const available = [...new Set((data?.data ?? [])
        .map((m: any) => m?.id)
        .filter((id: any) => typeof id === "string"))] as string[];
      // Safety classifiers and guard models can return a successful HTTP response
      // without producing the structured diagnosis required by Kxko. Exclude them,
      // including IDs containing "safety-guard", before honoring any pinned model.
      const chatCapable = available.filter((id) =>
        !/starcoder|embed|rerank|whisper|audio|image|guard|safety|moderation|classifier|reward|judge/i.test(id)
      );
      const configured = setting("AI_NVIDIA_MODEL");
      if (configured && chatCapable.includes(configured)) return [configured];
      if (configured) {
        console.log("[KXKO_AI] nvidia_configured_model_not_chat_compatible", JSON.stringify({
          configured_model: configured,
          available_chat_models: chatCapable.length,
        }));
      }
      const preferred = chatCapable.filter((id) => /nemotron|instruct|reasoning|chat/i.test(id));
      if (!preferred.length) {
        console.log("[KXKO_AI] nvidia_no_general_reasoning_model_available", JSON.stringify({
          available_model_count: available.length,
          filtered_chat_model_count: chatCapable.length,
        }));
        return [];
      }
      const selected = preferred.slice(0, 3);
      console.log("[KXKO_AI] nvidia_escalation_model_candidates", JSON.stringify({
        candidates: selected,
      }));
      return selected;
    } catch (error) {
      console.log("[KXKO_AI] nvidia_model_discovery_failed", safeDetail(error, credentialKey));
      return [];
    }
  }

  if (provider === "groq") {
    try {
      const response = await fetch("https://api.groq.com/openai/v1/models", {
        headers: { Authorization: `Bearer ${credentialKey}` },
        signal: AbortSignal.timeout(2500),
      });
      if (response.ok) {
        const data = await response.json();
        const live: string[] = (data?.data ?? [])
          .filter((m: any) => typeof m?.id === "string" && m?.active !== false)
          .map((m: any) => m.id)
          // Avoid audio/TTS models and models that require separate terms acceptance.
          .filter((id: string) =>
            !/whisper|embedding|tts|speech|audio|guard|moderation|safeguard|canopylabs\/orpheus/i.test(id)
          )
          // Prefer models that have already returned valid Kxko JSON. Avoid
          // gpt-oss-120b while its organisation is close to the daily token cap.
          .filter((id: string) => id !== "openai/gpt-oss-120b");
        const proven: string[] = ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
          .filter((id) => live.includes(id));
        const selected: string[] = [...proven, ...live.filter((id: string) => !proven.includes(id))];
        if (selected.length) {
          console.log("[KXKO_AI] groq_safe_models_selected", JSON.stringify({
            available_count: live.length,
            selected,
          }));
          return [...new Set(selected)];
        }
      }
    } catch (error) {
      console.log("[KXKO_AI] groq_model_discovery_failed", safeDetail(error, credentialKey));
    }
    return ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "llama-3.1-8b-instant", "gemma2-9b-it"];
  }

  if (provider === "sambanova") {
    // Free tier model allowlist; intersect with the account's live catalogue
    // so retired or unavailable model IDs are not sent.
    // Keep DeepSeek out of Kxko's automatic routes. Prefer the non-Meta
    // options first; Meta remains a last-resort compatibility fallback.
    const freeModels = [
      "gpt-oss-120b",
      "gemma-4-31B-it",
      "Meta-Llama-3.3-70B-Instruct",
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
        const live: string[] = (data?.models ?? [])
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

function quotaKind(detail: string): "rpd" | "token" | "rpm" | "free_model" | "unknown" {
  const normalized = detail.toLowerCase();
  if (/free models?.{0,40}(rate limit|limit)|rate limit for free models?|free-model rate limit/.test(normalized)) return "free_model";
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

function firstJsonObject(text: string): string | null {
  // Providers occasionally wrap an otherwise valid object in a short sentence
  // or Markdown fence. Extract one complete object without accepting prose-only
  // responses as decisions.
  const start = text.indexOf("{");
  if (start < 0) return null;
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let index = start; index < text.length; index++) {
    const char = text[index];
    if (inString) {
      if (escaped) escaped = false;
      else if (char === "\\") escaped = true;
      else if (char === '"') inString = false;
      continue;
    }
    if (char === '"') inString = true;
    else if (char === "{") depth++;
    else if (char === "}") {
      depth--;
      if (depth === 0) return text.slice(start, index + 1);
    }
  }
  return null;
}

function validateAgentToolDecision(
  text: string,
  prompt: string,
): { ok: true; text: string } | { ok: false; reason: string } {
  const inputMarker = "INPUT JSON:";
  const markerIndex = prompt.lastIndexOf(inputMarker);
  if (markerIndex < 0) {
    return { ok: false, reason: "Decision prompt did not contain its tool catalogue." };
  }

  let input: any;
  try {
    input = JSON.parse(prompt.slice(markerIndex + inputMarker.length).trim());
  } catch {
    return { ok: false, reason: "Decision prompt's tool catalogue was not valid JSON." };
  }
  const availableNames = new Set(
    (Array.isArray(input?.available_tools) ? input.available_tools : [])
      .map((item: any) => item?.function?.name)
      .filter((name: any) => typeof name === "string" && name.length > 0),
  );

  const candidate = firstJsonObject(text.trim());
  if (!candidate) {
    return { ok: false, reason: "Provider returned narration instead of a JSON decision object." };
  }

  let decision: any;
  try {
    decision = JSON.parse(candidate);
  } catch {
    return { ok: false, reason: "Provider returned malformed decision JSON." };
  }
  if (!decision || typeof decision !== "object" || Array.isArray(decision)) {
    return { ok: false, reason: "Decision must be a JSON object." };
  }

  if (decision.kind === "final") {
    if (typeof decision.content !== "string" || !decision.content.trim()) {
      return { ok: false, reason: "Final decision is missing non-empty content." };
    }
    return {
      ok: true,
      text: JSON.stringify({ kind: "final", content: decision.content.trim() }),
    };
  }

  if (decision.kind === "tool_call") {
    if (typeof decision.name !== "string" || !availableNames.has(decision.name)) {
      return { ok: false, reason: "Decision selected a tool outside the registered catalogue." };
    }
    if (!decision.arguments || typeof decision.arguments !== "object" || Array.isArray(decision.arguments)) {
      return { ok: false, reason: "Tool-call arguments must be a JSON object." };
    }
    return {
      ok: true,
      text: JSON.stringify({
        kind: "tool_call",
        name: decision.name,
        arguments: decision.arguments,
      }),
    };
  }

  if (decision.kind === "tool_calls") {
    if (!Array.isArray(decision.calls) || decision.calls.length < 1 || decision.calls.length > 8) {
      return { ok: false, reason: "Tool batch must contain between 1 and 8 calls." };
    }
    const normalized: Array<{ name: string; arguments: Record<string, unknown> }> = [];
    for (const call of decision.calls) {
      if (!call || typeof call !== "object" || Array.isArray(call) ||
          typeof call.name !== "string" || !availableNames.has(call.name)) {
        return { ok: false, reason: "Tool batch contains an unregistered tool." };
      }
      if (!call.arguments || typeof call.arguments !== "object" || Array.isArray(call.arguments)) {
        return { ok: false, reason: "Every batched tool call must have object-valued arguments." };
      }
      normalized.push({ name: call.name, arguments: call.arguments });
    }
    return {
      ok: true,
      text: JSON.stringify({ kind: "tool_calls", calls: normalized }),
    };
  }

  return { ok: false, reason: "Decision kind must be 'tool_call', 'tool_calls' or 'final'." };
}

function extractText(provider: string, data: any): string {
  if (provider === "openrouter" || provider === "groq" || provider === "cloudflare" || provider === "cerebras" || provider === "novita" || provider === "requesty" || provider === "nvidia" || provider === "openai" || provider === "sambanova") {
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

function requestFor(
  provider: string, key: string, model: string, prompt: string,
): { url: string; headers: Record<string, string>; body: string } {
  const rpdOnly = quotaPolicy(provider, model) === "rpd";
  const bearer: Record<string, string> = {
    Authorization: `Bearer ${key}`,
    "Content-Type": "application/json",
  };
  const chatBody = JSON.stringify({
    model,
    messages: [{ role: "user", content: prompt }],
    ...(provider === "groq" ? {
      max_completion_tokens: 1024,
      response_format: { type: "json_object" },
      // These reasoning controls are GPT-OSS-specific; don't send them to Qwen.
      ...(model.startsWith("openai/gpt-oss") ? {
        reasoning_effort: "low",
        reasoning_format: "hidden",
      } : {}),
    } : {}),
  });

  switch (provider) {
    case "openai":
      return {
        url: "https://api.openai.com/v1/chat/completions",
        headers: bearer,
        body: JSON.stringify({ model, messages: [{ role: "user", content: prompt }], max_completion_tokens: 4096 }),
      };
    case "sambanova":
      return {
        url: "https://api.sambanova.ai/v1/chat/completions",
        headers: bearer,
        body: JSON.stringify({ model, messages: [{ role: "user", content: prompt }], max_tokens: 4096 }),
      };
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
        body: JSON.stringify({ model, messages: [{ role: "user", content: prompt }], max_tokens: 4096 }),
      };
    case "nvidia":
      return {
        url: "https://integrate.api.nvidia.com/v1/chat/completions",
        headers: bearer,
        body: JSON.stringify({
          model, messages: [{ role: "user", content: prompt }],
          max_tokens: 4096,
        }),
      };
    case "novita":
      return {
        url: "https://api.novita.ai/openai/v1/chat/completions",
        headers: bearer,
        body: JSON.stringify({
          model, messages: [{ role: "user", content: prompt }],
          ...(rpdOnly ? {} : { max_tokens: 4096 }),
        }),
      };
    case "requesty":
      return {
        url: "https://router.requesty.ai/v1/chat/completions",
        headers: {
          ...bearer,
          "HTTP-Referer": "https://kxko.app",
          "X-Title": "Kxko",
        },
        body: JSON.stringify({
          model, messages: [{ role: "user", content: prompt }],
          ...(rpdOnly ? {} : { max_tokens: 4096 }),
        }),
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
          max_tokens: 4096,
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
            maxOutputTokens: 4096,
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

// Shrink a tool-decision prompt structurally. Returns null when it cannot keep
// the owner task and every tool name, so the caller skips the provider.
function compactForGroq(prompt: string, limit: number): string | null {
  if (prompt.length <= limit) return prompt;
  const marker = "INPUT JSON:";
  const at = prompt.lastIndexOf(marker);
  if (at < 0) return null;
  let input: any;
  try {
    input = JSON.parse(prompt.slice(at + marker.length).trim());
  } catch {
    return null;
  }
  const tools = (input?.available_tools ?? []).map((item: any) => {
    const fn = item?.function ?? {};
    const required: string[] = fn.parameters?.required ?? [];
    const args = Object.keys(fn.parameters?.properties ?? {});
    for (const name of required) if (!args.includes(name)) args.push(name);
    return fn.name + "(" + args.map((a) => required.includes(a) ? a + "*" : a).join(",") + ")";
  }).join(";");
  const header = 'Choose the next action. Return ONLY JSON: {"kind":"tool_calls","calls":[{"name":"...","arguments":{}}]}' +
    ' or {"kind":"final","content":"..."}. Use only listed tool names; * marks required arguments.' +
    " Never claim success without a tool result.";
  const conversation: any[] = input?.conversation ?? [];
  const task = conversation.find((m) => m?.role === "user");
  const latest = conversation.filter((m) => m !== task && m?.role !== "system").slice(-3);
  for (const size of [1200, 700, 350]) {
    const clip = (m: any) => {
      const text = String(m?.content ?? JSON.stringify(m?.tool_calls ?? ""));
      return (m?.role ?? "?") + ": " + (text.length > size ? text.slice(0, size) + " [cut]" : text);
    };
    const out = header + "\nTOOLS: " + tools + "\nTASK " + (task ? clip(task) : "") +
      "\nLATEST:\n" + latest.map(clip).join("\n");
    if (task && out.length <= limit) return out;
  }
  return null;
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
  const candidates = [...new Set(models)];
  // Groq's free-tier request is constrained by both the model context and
  // the shared 5,000-token/minute budget. The old chars/4 estimate was too
  // optimistic for JSON-heavy tool catalogues and could still send oversized
  // prompts, producing HTTP 400 "Please reduce the length of the message".
  // Keep the system/task prefix and newest tail, with a conservative chars/2
  // estimate and room for the 1,024-token completion.
  const groqPrompt = compactForGroq(prompt, 7000);
  if (groqPrompt === null) {
    attempts.push({
      credential: credential.name, provider: "groq", model: "",
      status: 413, elapsed_ms: 0,
      detail: "Skipped: task and tool catalogue cannot fit Groq limits without cutting them",
    });
    return null;
  }
  const estimatedPromptTokens = Math.ceil(groqPrompt.length / 2);
  if (estimatedPromptTokens + 1024 > 5000) {
    attempts.push({
      credential: credential.name, provider: "groq", model: "",
      status: 413, elapsed_ms: 0,
      detail: "Prompt remains above Groq free-tier token-per-minute budget after safe compaction",
    });
    return null;
  }

  // Sequential requests protect the shared free quota. A 401/403/429 applies
  // to the credential, so do not burn further requests on the same key.
  for (const model of candidates) {
    if (Date.now() + 1000 >= deadline) break;
    const result = await requestGroqModel(
      credential, model, groqPrompt, deadline, new AbortController().signal,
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
    // Token-per-day caps may be model-specific, so another allowlisted model
    // can still work. Request-per-day, RPM, free-model and unknown 429s are
    // treated as credential/provider-level limits: do not burn more calls on
    // sibling models with the same exhausted credential.
    if ([401, 403].includes(result.status) ||
        (result.status === 429 && quotaKind(result.detail ?? "") !== "token")) break;
  }
  return null;
}
async function attemptProviderModelsInParallel(
  credential: { name: string; provider: string; key: string },
  models: string[], prompt: string, deadline: number,
  attempts: Array<{ credential: string; provider: string; model: string; status: number; elapsed_ms: number; detail: string | null }>,
): Promise<{ model: string; text: string; elapsed_ms: number } | null> {
  // Probe models sequentially so one credential never exceeds its concurrency
  // allowance. RPD exhaustion is distinguished from token and short-window limits.
  const candidates = [...new Set(models)];
  for (const model of candidates) {
    const started = Date.now();
    const remaining = deadline - started;
    if (remaining <= 1000) break;

    try {
      const request = requestFor(credential.provider, credential.key, model, prompt);
      let response: Response;
      let data: any = {};
      let requestyRetries = 0;
      while (true) {
        response = await fetch(request.url, {
          method: "POST",
          headers: request.headers,
          body: request.body,
          signal: AbortSignal.timeout(Math.min(PER_PROVIDER_TIMEOUT_MS, deadline - Date.now())),
        });
        data = await response.json().catch(() => ({}));
        const raw429 = typeof data?.error?.message === "string" ? data.error.message
          : typeof data?.error === "string" ? data.error
          : typeof data?.message === "string" ? data.message : "";
        // Retry only transient Requesty concurrency 429s. Free-model rate limits
        // are provider quota exhaustion, not concurrency; skip immediately.
        if (credential.provider !== "requesty" || response.status !== 429 ||
            isDailyQuotaError(raw429) || quotaKind(raw429) === "free_model" ||
            requestyRetries >= 2) break;
        const delay = Math.max(retryDelayMs(response, data), 1200 * (requestyRetries + 1));
        if (Date.now() + delay + 1000 >= deadline) break;
        requestyRetries++;
        console.log("[KXKO_AI] requesty_serial_backoff", JSON.stringify({
          credential: credential.name, model, retry: requestyRetries,
          delay_ms: delay, quota_kind: quotaKind(raw429),
        }));
        await new Promise((resolve) => setTimeout(resolve, delay));
      }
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

        if ([401, 403].includes(response.status) ||
            (response.status === 429 && quotaKind(raw) !== "token")) {
          console.log("[KXKO_AI] provider_skipped_after_quota_or_auth_failure", JSON.stringify({
            credential: credential.name, provider: credential.provider,
            model, status: response.status, daily_quota: isDailyQuotaError(raw),
            quota_kind: quotaKind(raw),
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


async function requestVisionModel(
  provider: "gemini" | "cohere",
  key: string,
  model: string,
  prompt: string,
  mimeType: string,
  imageBase64: string,
): Promise<{ text: string; elapsed_ms: number; status: number }> {
  const started = Date.now();
  let response: Response;
  let data: any = {};
  if (provider === "gemini") {
    response = await fetch(
      `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent`,
      {
        method: "POST",
        headers: { "x-goog-api-key": key, "Content-Type": "application/json" },
        body: JSON.stringify({
          contents: [{
            role: "user",
            parts: [
              { text: prompt },
              { inlineData: { mimeType, data: imageBase64 } },
            ],
          }],
          generationConfig: {
            temperature: 0.1,
            maxOutputTokens: 4096,
            responseMimeType: "application/json",
          },
        }),
        signal: AbortSignal.timeout(30000),
      },
    );
    data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data?.error?.message ?? "Gemini vision request failed";
      throw Object.assign(new Error(safeDetail(String(detail), key)), { status: response.status });
    }
  } else {
    const dataUrl = `data:${mimeType};base64,${imageBase64}`;
    response = await fetch("https://api.cohere.com/v2/chat", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${key}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        model,
        messages: [{
          role: "user",
          content: [
            { type: "text", text: prompt },
            { type: "image_url", image_url: { url: dataUrl, detail: "high" } },
          ],
        }],
        max_tokens: 4096,
        response_format: { type: "json_object" },
      }),
      signal: AbortSignal.timeout(30000),
    });
    data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data?.message ?? data?.error?.message ?? "Cohere vision request failed";
      throw Object.assign(new Error(safeDetail(String(detail), key)), { status: response.status });
    }
  }
  const text = extractText(provider, data).trim();
  if (!text) throw Object.assign(new Error("Vision model returned no text"), { status: 502 });
  return { text, elapsed_ms: Date.now() - started, status: response.status };
}

async function runRobloxVision(body: Record<string, unknown>, cycleId: string): Promise<Response> {
  const prompt = typeof body.prompt === "string" ? body.prompt : "";
  const image = body.image && typeof body.image === "object"
    ? body.image as Record<string, unknown> : {};
  const mimeType = typeof image.mime_type === "string" ? image.mime_type : "";
  const imageBase64 = typeof image.data === "string" ? image.data : "";
  if (!prompt.trim() || prompt.length > 12000) {
    return json(400, { error: "vision prompt missing or too long" });
  }
  if (!["image/png", "image/jpeg", "image/webp"].includes(mimeType)) {
    return json(400, { error: "unsupported image MIME type" });
  }
  // 5 MiB decoded limit keeps the request within both providers' practical
  // image limits and avoids oversized Edge Function payloads.
  if (!imageBase64 || imageBase64.length > 7_000_000 ||
      !/^[A-Za-z0-9+/]+={0,2}$/.test(imageBase64)) {
    return json(413, { error: "image missing, malformed, or larger than 5 MiB" });
  }

  const routes = [
    {
      provider: "gemini" as const,
      credential: "Kxko_Api#3",
      key: setting("Kxko_Api#3"),
      model: setting("AI_GEMINI_VISION_MODEL", "gemini-3.8-flash"),
    },
    {
      provider: "cohere" as const,
      credential: "KXKO_API#7",
      key: setting("KXKO_API#7"),
      model: "command-a-vision-07-2025",
    },
  ];
  const attempts: Array<{
    credential: string; provider: string; model: string;
    status: number; elapsed_ms: number; detail: string | null;
  }> = [];

  for (const route of routes) {
    if (!route.key) {
      attempts.push({
        credential: route.credential, provider: route.provider, model: route.model,
        status: 0, elapsed_ms: 0, detail: "Vision credential is not configured",
      });
      continue;
    }
    const started = Date.now();
    try {
      const result = await requestVisionModel(
        route.provider, route.key, route.model, prompt, mimeType, imageBase64,
      );
      attempts.push({
        credential: route.credential, provider: route.provider, model: route.model,
        status: result.status, elapsed_ms: result.elapsed_ms, detail: null,
      });
      console.log("[KXKO_AI] roblox_vision_succeeded", JSON.stringify({
        provider: route.provider, model: route.model, elapsed_ms: result.elapsed_ms,
      }));
      await persistProviderAttempts(attempts, cycleId);
      return json(200, {
        task: "roblox_vision", provider: route.provider, credential: route.credential,
        model: route.model, text: result.text, elapsed_ms: result.elapsed_ms,
        cycle_id: cycleId, attempts,
      });
    } catch (error) {
      const status = Number((error as any)?.status ?? 0);
      const detail = safeDetail(error, route.key);
      attempts.push({
        credential: route.credential, provider: route.provider, model: route.model,
        status, elapsed_ms: Date.now() - started, detail,
      });
      console.log("[KXKO_AI] roblox_vision_failed", JSON.stringify({
        provider: route.provider, model: route.model, status,
        elapsed_ms: Date.now() - started, detail,
      }));
      // A credential-level refusal means another model call with that key is
      // not useful; proceed to the independent backup provider.
    }
  }
  await persistProviderAttempts(attempts, cycleId);
  return json(502, {
    error: "All configured cloud vision providers failed",
    task: "roblox_vision", cycle_id: cycleId, attempts,
  });
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return json(405, { error: "POST only" });

  const agentSecret = Deno.env.get("KXKO_AGENT_SECRET") ?? "";
  const supplied = req.headers.get("x-kxko-agent-key") ?? "";
  if (!agentSecret || !constantTimeEqual(supplied, agentSecret)) {
    return json(401, { error: "unauthorized" });
  }

  let body: { task?: unknown; prompt?: unknown; explicit_owner_request?: unknown; event_type?: unknown; status?: unknown; task_id?: unknown; reason?: unknown; model?: unknown; cycle_id?: unknown; details?: unknown };
  try {
    body = await req.json();
  } catch {
    return json(400, { error: "invalid JSON" });
  }

  const task = typeof body.task === "string" ? body.task : "";

  // Dashboard approval is time-limited and is checked afresh for every incident batch.
  // Read the dashboard approval window without exposing the service-role key.
  if (task === "nvidia_repair_authorization_status") {
    const base = setting("SUPABASE_URL");
    const serviceKey = setting("SUPABASE_SERVICE_ROLE_KEY");
    if (!base || !serviceKey) return json(503, { error: "Supabase authorization lookup unavailable" });
    try {
      const endpointBase = base.endsWith("/") ? base.slice(0, -1) : base;
      const response = await fetch(endpointBase + "/rest/v1/kxko_permission_mode?select=allow_until,updated_at&order=updated_at.desc&limit=1", {
        headers: { apikey: serviceKey, Authorization: "Bearer " + serviceKey, Accept: "application/json" },
        signal: AbortSignal.timeout(3000),
      });
      if (!response.ok) return json(502, { error: "Permission mode lookup failed" });
      const rows = await response.json();
      const row = Array.isArray(rows) ? rows[0] : null;
      const until = row && typeof row.allow_until === "string" ? Date.parse(row.allow_until) : 0;
      const active = Number.isFinite(until) && until > Date.now();
      return json(200, { success: true, owner_approval_active: active, authorization_mode: active ? "dashboard_approve_everything" : "normal", allow_until: active ? row.allow_until : null, checked_at: new Date().toISOString() });
    } catch (error) {
      console.log("[KXKO_AI] nvidia_authorization_lookup_failed", safeDetail(error, serviceKey));
      return json(502, { error: "Permission mode lookup failed" });
    }
  }

  // Authenticated telemetry from the local NVIDIA recovery supervisor.
  // The service-role key never leaves this Edge Function.
  if (task === "nvidia_supervisor_status") {
    const eventTypes = new Set([
      "heartbeat", "incident_detected", "diagnosis_completed",
      "repair_completed", "repair_failed", "escalation_failed",
    ]);
    const eventType = typeof body.event_type === "string" ? body.event_type : "";
    const status = typeof body.status === "string" ? body.status.slice(0, 80) : "";
    if (!eventTypes.has(eventType) || !status) {
      return json(400, { error: "invalid supervisor event" });
    }
    const base = setting("SUPABASE_URL");
    const serviceKey = setting("SUPABASE_SERVICE_ROLE_KEY");
    if (!base || !serviceKey) {
      return json(503, { error: "Supabase telemetry credentials unavailable" });
    }
    const rawDetails = body.details && typeof body.details === "object" && !Array.isArray(body.details)
      ? body.details : {};
    const detailsText = JSON.stringify(rawDetails);
    if (detailsText.length > 12000) {
      return json(413, { error: "supervisor event details too large" });
    }
    const cycleId = typeof body.cycle_id === "string" &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(body.cycle_id)
      ? body.cycle_id : null;
    const row = {
      event_type: eventType,
      status,
      task_id: typeof body.task_id === "string" ? body.task_id.slice(0, 200) : null,
      reason: typeof body.reason === "string" ? body.reason.slice(0, 200) : null,
      model: typeof body.model === "string" ? body.model.slice(0, 200) : null,
      cycle_id: cycleId,
      details: rawDetails,
    };
    try {
      const endpointBase = base.endsWith("/") ? base.slice(0, -1) : base;
      const response = await fetch(
        endpointBase + "/rest/v1/kxko_nvidia_supervisor_events",
        {
          method: "POST",
          headers: {
            apikey: serviceKey,
            Authorization: "Bearer " + serviceKey,
            "Content-Type": "application/json",
            Prefer: "return=minimal",
          },
          body: JSON.stringify(row),
          signal: AbortSignal.timeout(3000),
        },
      );
      if (!response.ok) {
        console.log("[KXKO_AI] nvidia_supervisor_telemetry_failed", JSON.stringify({ status: response.status }));
        return json(502, { error: "telemetry write failed" });
      }
      return json(200, { success: true, recorded: true });
    } catch (error) {
      console.log("[KXKO_AI] nvidia_supervisor_telemetry_failed", safeDetail(error, serviceKey));
      return json(502, { error: "telemetry write failed" });
    }
  }
  if (task === "roblox_vision") {
    return await runRobloxVision(body as Record<string, unknown>, crypto.randomUUID());
  }
  const prompt = typeof body.prompt === "string" ? body.prompt : "";
  const configuredTasks = setting(
    "AI_ASSIST_TASKS",
    "complex_work,blender_planning,research_summary",
  ).split(",").map((item) => item.trim()).filter(Boolean);
  const allowedTasks = new Set([
    "complex_work", "decision_eval", "agent_tool_decision",
    "nvidia_dev_test", "problem_escalation", ...configuredTasks,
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

  // Explicit, owner-authenticated NVIDIA test route. It returns before the normal
  // production routing loop, so NVIDIA can never become an automatic fallback.
  if (task === "nvidia_dev_test") {
    const credential = { name: "Kxko_Api#6", provider: "nvidia", key: setting("Kxko_Api#6") };
    if (!credential.key) return json(503, { error: "NVIDIA dev-test credential is not configured" });
    const models = await modelsFor("nvidia", task, credential.key);
    if (!models.length) return json(503, { error: "No available NVIDIA dev-test model found; check AI_NVIDIA_MODEL or the live model catalogue" });
    const attempts: Array<{ credential: string; provider: string; model: string; status: number; elapsed_ms: number; detail: string | null }> = [];
    const cycleId = crypto.randomUUID();
    const winner = await attemptProviderModelsInParallel(
      credential, models, prompt, Date.now() + TOTAL_UPSTREAM_BUDGET_MS, attempts,
    );
    await persistProviderAttempts(attempts, cycleId);
    if (!winner) return json(502, { error: "NVIDIA dev-test failed", cycle_id: cycleId, attempts });
    return json(200, {
      task, provider: "nvidia", credential: credential.name, model: winner.model,
      text: winner.text, elapsed_ms: winner.elapsed_ms, cycle_id: cycleId,
      dev_test_only: true, attempts,
    });
  }

  // Dedicated owner-authorized recovery escalation: NVIDIA first, then approved free-tier fallbacks; never part of routine provider sweeps.
  if (task === "problem_escalation") {
    if (body?.explicit_owner_request !== true) {
      return json(403, {
        error: "NVIDIA is reserved for explicit owner-authorized development, testing, fixing, or debugging requests.",
        provider: "nvidia",
      });
    }
    const credential = { name: "Kxko_Api#6", provider: "nvidia", key: setting("Kxko_Api#6") };
    // Missing credentials or an unavailable NVIDIA catalogue must not prevent
    // independent free-tier recovery providers from taking over.
    const models = credential.key ? await modelsFor("nvidia", task, credential.key) : [];
    const attempts: Array<{ credential: string; provider: string; model: string; status: number; elapsed_ms: number; detail: string | null }> = [];
    const cycleId = crypto.randomUUID();
    // NVIDIA can take longer on reasoning prompts, and an individual model
    // may time out even when the credential and route are healthy. Try the
    // small, pre-filtered candidate set sequentially; the helper stops on the
    // first valid response and never fans out concurrent requests.
    const escalationCandidates = models.slice(0, 3);
    console.log("[KXKO_AI] nvidia_escalation_candidates", JSON.stringify({
      count: escalationCandidates.length,
      models: escalationCandidates,
    }));
    const totalDeadline = Date.now() + TOTAL_UPSTREAM_BUDGET_MS;
    // Keep NVIDIA first, but reserve most of the request budget for independent
    // free-tier providers if NVIDIA is rate-limited or times out.
    const nvidiaDeadline = Math.min(totalDeadline, Date.now() + 26000);
    let winner = models.length && credential.key
      ? await attemptProviderModelsInParallel(
        credential, escalationCandidates, prompt, nvidiaDeadline, attempts,
      )
      : null;
    if (!winner) {
      attempts.push({
        credential: credential.name, provider: "nvidia", model: "",
        status: 0, elapsed_ms: 0,
        detail: credential.key ? "NVIDIA model catalogue unavailable; proceeding to independent fallbacks"
          : "NVIDIA credential unavailable; proceeding to independent fallbacks",
      });
    }
    let winningProvider = "nvidia";
    let winningCredential = credential.name;

    if (!winner) {
      console.log("[KXKO_AI] nvidia_escalation_fallback_started", JSON.stringify({
        cycle_id: cycleId, remaining_budget_ms: Math.max(0, totalDeadline - Date.now()),
      }));
      const freeFallbackProviders = new Set([
        "groq", "gemini", "cloudflare", "requesty", "openrouter", "novita", "sambanova",
      ]);
      const fallbackCredentials = Object.entries(routing())
        .map(([name, provider]) => ({ name, provider, key: setting(name) }))
        .filter((item) => item.key && freeFallbackProviders.has(item.provider) &&
          ALLOWED_PROVIDERS.has(item.provider))
        .filter((item) => item.name !== credential.name);

      for (const fallback of fallbackCredentials) {
        if (Date.now() + 1500 >= totalDeadline) break;
        try {
          const fallbackModels = (await modelsFor(
            fallback.provider, "problem_escalation", fallback.key,
          )).slice(0, 2);
          if (!fallbackModels.length) continue;
          console.log("[KXKO_AI] escalation_fallback_attempt", JSON.stringify({
            cycle_id: cycleId, provider: fallback.provider, credential: fallback.name,
            models: fallbackModels,
          }));
          winner = await attemptProviderModelsInParallel(
            fallback, fallbackModels, prompt, totalDeadline, attempts,
          );
          if (winner) {
            winningProvider = fallback.provider;
            winningCredential = fallback.name;
            break;
          }
        } catch (error) {
          attempts.push({
            credential: fallback.name, provider: fallback.provider, model: "",
            status: 0, elapsed_ms: 0, detail: safeDetail(error, fallback.key),
          });
        }
      }
    }

    await persistProviderAttempts(attempts, cycleId);
    if (!winner) {
      return json(502, {
        error: "NVIDIA and configured free-tier escalation fallbacks failed",
        provider: "nvidia", cycle_id: cycleId, attempts,
      });
    }
    return json(200, {
      task, provider: winningProvider, credential: winningCredential, model: winner.model,
      text: winner.text, elapsed_ms: winner.elapsed_ms, cycle_id: cycleId,
      problem_escalation: true, fallback_used: winningProvider !== "nvidia", attempts,
    });
  }

  const routeMap = routing();
  const credentials = Object.entries(routeMap).map(([name, provider]) => ({
    name, provider, key: setting(name),
  }));
  const configuredCredentials = credentials.filter((item) => item.key);
  const supported = configuredCredentials.filter((item) =>
    ALLOWED_PROVIDERS.has(item.provider) &&
    item.provider !== "nvidia" &&
    (item.provider !== "cerebras" || CEREBRAS_PAID_ENABLED)
  );
  const disabledPaid = configuredCredentials.filter((item) =>
    (item.provider === "cerebras" && !CEREBRAS_PAID_ENABLED) ||
    (item.provider === "openai" && !PAID_PROVIDERS_ENABLED)
  );
  const unsupported = configuredCredentials.filter((item) =>
    !ALLOWED_PROVIDERS.has(item.provider) &&
    !(item.provider === "openai" && !PAID_PROVIDERS_ENABLED) &&
    !(item.provider === "cerebras" && !CEREBRAS_PAID_ENABLED)
  );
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
    const models = (await modelsFor(credential.provider, task, credential.key))
      .filter((model) => !/deepseek|anthropic/i.test(model));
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

    if (credential.provider === "groq" || credential.provider === "openrouter" || credential.provider === "openai" || credential.provider === "sambanova" ||
        credential.provider === "gemini" || credential.provider === "cloudflare" ||
        credential.provider === "cohere" || credential.provider === "cerebras" ||
        credential.provider === "novita" || credential.provider === "requesty") {
      const winner = credential.provider === "groq"
        ? await attemptGroqModelsInParallel(credential, models, prompt, deadline, attempts)
        : await attemptProviderModelsInParallel(credential, models, prompt, deadline, attempts);
      if (winner) {
        let winnerText = winner.text;
        if (task === "agent_tool_decision") {
          const validation = validateAgentToolDecision(winnerText, prompt);
          if (!validation.ok) {
            // Do not report HTTP 200 for a provider response that cannot be
            // consumed by the Windows tool executor. Mark it failed and move
            // to the next independent provider instead of forcing Ollama to
            // recover from a narrative answer on every cycle.
            for (let index = attempts.length - 1; index >= 0; index--) {
              const attempt = attempts[index];
              if (
                attempt.credential === credential.name &&
                attempt.model === winner.model &&
                attempt.status >= 200 && attempt.status < 300
              ) {
                attempt.status = 502;
                attempt.detail = "Rejected invalid agent decision: " + validation.reason;
                break;
              }
            }
            console.log("[KXKO_AI] agent_tool_decision_rejected", JSON.stringify({
              credential: credential.name,
              provider: credential.provider,
              model: winner.model,
              reason: validation.reason,
            }));
            continue;
          }
          winnerText = validation.text;
        }
        if (!firstWinner) firstWinner = {
          task, provider: credential.provider, credential: credential.name,
          model: winner.model, text: winnerText,
        };
        // A validated response completes this gateway request. Do not spend
        // additional provider quotas or add latency by sweeping later providers.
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
            daily_quota: isDailyQuotaError(rawDetail),
            quota_kind: quotaKind(rawDetail),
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

    // A successful answer ends the sweep. Trying every remaining provider
    // after a valid response only adds latency and consumes other free quotas.
    if (providerSucceeded) break;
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
