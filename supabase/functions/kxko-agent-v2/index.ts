import "jsr:@supabase/functions-js/edge-runtime.d.ts";
import { isAllowedAutomaticModel, isStrictlyFree, rankModelsForProfile } from "./pricing.ts";

const MAX_MESSAGES = 256;
const MAX_TOOLS = 160;
const MAX_BODY_BYTES = 6_000_000;
const REQUEST_TIMEOUT_MS = 150_000;
const MODEL_CACHE_MS = 5 * 60 * 1000;

type ModelRecord = {
  id: string;
  name?: string;
  pricing?: Record<string, string | number | null>;
  supported_parameters?: string[];
  context_length?: number;
};

let modelCache: { expiresAt: number; models: ModelRecord[] } | null = null;

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

function constantTimeEqual(a: string, b: string): boolean {
  const x = new TextEncoder().encode(a);
  const y = new TextEncoder().encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  }
  return diff === 0;
}

function safeDetail(value: unknown, secret: string): string {
  let detail = value instanceof Error ? value.message : String(value ?? "Unknown error");
  if (secret) detail = detail.split(secret).join("[redacted]");
  return detail.slice(0, 4000);
}

async function freeToolModels(apiKey: string): Promise<ModelRecord[]> {
  if (modelCache && modelCache.expiresAt > Date.now()) return modelCache.models;
  const response = await fetch(
    "https://openrouter.ai/api/v1/models?supported_parameters=tools&sort=throughput-high-to-low",
    {
      headers: { Authorization: "Bearer " + apiKey },
      signal: AbortSignal.timeout(10_000),
    },
  );
  if (!response.ok) {
    throw new Error("OpenRouter tool-model catalogue returned HTTP " + response.status);
  }
  const payload = await response.json();
  const models = (payload?.data ?? [])
    .filter((model: any) =>
      typeof model?.id === "string" &&
      !/^nvidia\//i.test(model.id) &&
      Array.isArray(model?.supported_parameters) &&
      model.supported_parameters.includes("tools") &&
      Array.isArray(model?.architecture?.output_modalities) &&
      model.architecture.output_modalities.includes("text") &&
      model?.pricing?.prompt !== undefined &&
      model?.pricing?.completion !== undefined
    )
    .map((model: any) => ({
      id: String(model.id),
      name: typeof model.name === "string" ? model.name : String(model.id),
      pricing: model.pricing,
      supported_parameters: model.supported_parameters,
      context_length: Number(model.context_length ?? 0),
    })) as ModelRecord[];
  modelCache = { expiresAt: Date.now() + MODEL_CACHE_MS, models };
  return models;
}

async function resolveModels(
  requested: string | undefined,
  apiKey: string,
  profile: string,
): Promise<string[]> {
  const configured = (Deno.env.get("KXKO_AGENT_MODEL") ?? "openrouter/free").trim();
  const selected = (requested || configured || "openrouter/free").trim();
  if (!isAllowedAutomaticModel({ id: selected })) {
    throw new Error("This model family is disabled by the owner and cannot be selected automatically.");
  }
  const models = (await freeToolModels(apiKey)).filter(isAllowedAutomaticModel);

  if (selected === "openrouter/free") {
    const preferredId = (Deno.env.get("KXKO_AGENT_FREE_MODEL") ?? "").trim();
    const free = models.filter((item) =>
      isStrictlyFree(item.pricing) &&
      (item.context_length ?? 0) >= 32_000
    );
    const preferred = preferredId ? free.find((item) => item.id === preferredId) : undefined;
    const rankedFree = rankModelsForProfile(free, profile);
    const ordered = [
      ...(preferred ? [preferred] : []),
      ...rankedFree.filter((item) => item.id !== preferred?.id),
    ];
    if (!ordered.length) {
      throw new Error("No currently available free model advertises native tool calls and at least 32k context.");
    }
    if (preferredId && !preferred) {
      console.log("[KXKO_V2] configured free model unavailable or lacks tool support; using live catalogue fallbacks");
    }
    return [...new Set(ordered.map((item) => item.id))].slice(0, 3);
  }

  const record = models.find((item) => item.id === selected);
  if (!record) throw new Error("Requested model is not listed as supporting native tool calls.");
  const isFree = (
    isStrictlyFree(record.pricing) &&
    (record.context_length ?? 0) >= 32_000
  );
  if (isFree) {
    // When a pinned free model becomes unavailable mid-task, try other live
    // free tool-capable models before returning an error to the Windows host.
    const fallbacks = rankModelsForProfile(
      models.filter((item) =>
        item.id !== selected &&
        isStrictlyFree(item.pricing) &&
        (item.context_length ?? 0) >= 32_000
      ),
      profile,
    );
    return [selected, ...fallbacks.map((item) => item.id)].slice(0, 3);
  }

  const paidAllowed = (Deno.env.get("KXKO_AGENT_ALLOW_PAID") ?? "false").trim() === "true";
  if (!paidAllowed) {
    throw new Error("Paid models are disabled unless KXKO_AGENT_ALLOW_PAID is explicitly enabled.");
  }
  return [selected];
}

// The Windows host sends the same system prompt and tool catalogue for every
// action in a session. Marking that pre-generated prefix as cacheable lets
// providers that support prompt caching (Anthropic, Google) reuse it instead of
// charging full input tokens on every tool decision. Other providers ignore the
// markers or cache automatically, so unsupported models keep working unchanged.
function applyPromptCache(payload: Record<string, unknown>, model: string, enabled: boolean): void {
  if (!enabled) return;
  const supportsExplicitCache =
    model.startsWith("anthropic/") || model.startsWith("google/");
  if (!supportsExplicitCache) return;
  const messages = payload.messages;
  if (Array.isArray(messages) && messages.length > 0) {
    const first = messages[0] as Record<string, unknown>;
    if (first && first.role === "system" && typeof first.content === "string") {
      first.content = [{
        type: "text",
        text: first.content,
        cache_control: { type: "ephemeral" },
      }];
    }
  }
  const tools = payload.tools;
  if (Array.isArray(tools) && tools.length > 0) {
    const last = tools[tools.length - 1] as Record<string, unknown>;
    if (last && typeof last === "object") {
      last.cache_control = { type: "ephemeral" };
    }
  }
}

function validMessages(value: unknown): value is Array<Record<string, unknown>> {
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_MESSAGES) return false;
  return value.every((item) =>
    item !== null &&
    typeof item === "object" &&
    !Array.isArray(item) &&
    typeof item.role === "string" &&
    ["system", "user", "assistant", "tool"].includes(item.role)
  );
}

function validTools(value: unknown): value is Array<Record<string, unknown>> {
  if (!Array.isArray(value) || value.length > MAX_TOOLS) return false;
  return value.every((item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return false;
    const fn = (item as any).function;
    return item.type === "function" &&
      fn && typeof fn === "object" &&
      typeof fn.name === "string" &&
      fn.parameters && typeof fn.parameters === "object";
  });
}

Deno.serve(async (request: Request) => {
  if (request.method !== "POST") return json(405, { error: "POST only" });

  const agentSecret = Deno.env.get("KXKO_AGENT_SECRET") ?? "";
  const supplied = request.headers.get("x-kxko-agent-key") ?? "";
  if (!agentSecret || !constantTimeEqual(supplied, agentSecret)) {
    return json(401, { error: "unauthorized" });
  }

  const contentLength = Number(request.headers.get("content-length") ?? 0);
  if (contentLength > MAX_BODY_BYTES) return json(413, { error: "request body too large" });

  let body: any;
  try {
    body = await request.json();
  } catch {
    return json(400, { error: "invalid JSON body" });
  }

  if (!validMessages(body?.messages)) {
    return json(400, { error: "messages must be a non-empty supported chat transcript" });
  }
  if (!validTools(body?.tools)) {
    return json(400, { error: "tools must be a list of function tool definitions" });
  }

  const serializedLength = new TextEncoder().encode(JSON.stringify(body)).length;
  if (serializedLength > MAX_BODY_BYTES) {
    return json(413, { error: "request body too large", bytes: serializedLength });
  }

  const apiKey = Deno.env.get("OPENROUTER_API_KEY") ?? "";
  if (!apiKey) return json(503, { error: "OpenRouter API credential is not configured" });

  let models: string[];
  try {
    models = await resolveModels(
      typeof body.model === "string" ? body.model : undefined,
      apiKey,
      typeof body.profile === "string" ? body.profile : "fast",
    );
  } catch (error) {
    return json(400, { error: safeDetail(error, apiKey) });
  }

  const payload: Record<string, unknown> = {
    messages: body.messages,
    stream: false,
    temperature: 0.2,
    max_tokens: (() => {
      const configured = Number(Deno.env.get("KXKO_AGENT_MAX_TOKENS") ?? 8192);
      return Number.isFinite(configured)
        ? Math.max(256, Math.min(16_000, Math.floor(configured)))
        : 8192;
    })(),
  };
  if (body.tools.length > 0) {
    payload.tools = body.tools;
    // Explicitly preserve parallel tool calling end-to-end. The host still
    // validates every call and executes dependent operations in safe order.
    payload.parallel_tool_calls = body.parallel_tool_calls !== false;
    payload.tool_choice = "auto";
  }

  const attempts: Array<{ model: string; status: number; detail: string }> = [];
  const totalDeadline = Date.now() + REQUEST_TIMEOUT_MS;
  const perModelTimeout = Math.max(10_000, Math.floor(REQUEST_TIMEOUT_MS / models.length));

  const promptCacheEnabled = body.prompt_cache !== false;

  for (const model of models) {
    const remaining = totalDeadline - Date.now();
    if (remaining <= 0) break;

    const attemptPayload: Record<string, unknown> = {
      ...payload,
      model,
      messages: structuredClone(body.messages),
    };
    if (body.tools.length > 0) {
      attemptPayload.tools = structuredClone(body.tools);
    }
    applyPromptCache(attemptPayload, model, promptCacheEnabled);
    try {
      const response = await fetch("https://openrouter.ai/api/v1/chat/completions", {
        method: "POST",
        headers: {
          Authorization: "Bearer " + apiKey,
          "Content-Type": "application/json",
          "HTTP-Referer": "https://kxko4b.github.io",
          "X-Title": "Kxko V2",
        },
        body: JSON.stringify(attemptPayload),
        signal: AbortSignal.timeout(Math.min(perModelTimeout, remaining)),
      });

      const raw = await response.text();
      let result: any;
      try {
        result = JSON.parse(raw);
      } catch {
        attempts.push({
          model,
          status: response.status,
          detail: "OpenRouter returned invalid JSON: " + raw.slice(0, 500),
        });
        continue;
      }

      if (!response.ok) {
        const detail = result?.error?.message ?? result?.message ?? "OpenRouter request failed";
        attempts.push({ model, status: response.status, detail: String(detail).slice(0, 1000) });
        if (response.status === 401 || response.status === 403) break;
        continue;
      }

      const choice = result?.choices?.[0];
      const message = choice?.message;
      if (!message || typeof message !== "object") {
        attempts.push({ model, status: 502, detail: "OpenRouter returned no assistant message." });
        continue;
      }

      return json(200, {
        message,
        model: result.model ?? model,
        finish_reason: choice.finish_reason ?? null,
        usage: result.usage ?? null,
        provider: "openrouter",
        attempts,
      });
    } catch (error) {
      attempts.push({ model, status: 0, detail: safeDetail(error, apiKey) });
    }
  }

  return json(502, {
    error: "All selected free tool-capable OpenRouter models failed.",
    provider: "openrouter",
    attempts,
  });

});
