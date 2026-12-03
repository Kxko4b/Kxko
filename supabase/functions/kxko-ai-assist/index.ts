// Kxko AI gateway: tries configured cloud providers in order, then returns
// a single successful JSON response to the local Kxko agent.
// Secrets stay in Supabase and are never returned or written to logs.

import "jsr:@supabase/functions-js/edge-runtime.d.ts";

const MAX_PROMPT_CHARS = 40000;
const PER_PROVIDER_TIMEOUT_MS = 22000;
const TOTAL_UPSTREAM_BUDGET_MS = 112000;

const DEFAULT_ROUTING: Record<string, string> = {
  OPENROUTER_API_KEY: "openrouter",
  "Kxko_Api#1": "groq",
  "Kxko_Api#2": "deepseek",
  "Kxko_Api#3": "gemini",
  "Kxko_Api#4": "sambanova",
  "Kxko_Api#5": "cloudflare",
  Claude_Key: "anthropic",
};

const ALLOWED_PROVIDERS = new Set([
  "openrouter", "groq", "deepseek", "gemini", "anthropic", "xai", "openai", "sambanova", "cloudflare",
]);

const MODEL_SETTINGS: Record<string, { env: string; fallback: string; fallbackEnv?: string }> = {
  openrouter: { env: "AI_ASSIST_MODEL", fallback: "openrouter/free", fallbackEnv: "AI_OPENROUTER_FALLBACK_MODEL" },
  groq: { env: "AI_GROQ_MODEL", fallback: "openai/gpt-oss-120b", fallbackEnv: "AI_GROQ_FALLBACK_MODEL" },
  deepseek: { env: "AI_DEEPSEEK_MODEL", fallback: "deepseek-flash", fallbackEnv: "AI_DEEPSEEK_FALLBACK_MODEL" },
  gemini: { env: "AI_GEMINI_MODEL", fallback: "gemini-3.8-flash", fallbackEnv: "AI_GEMINI_FALLBACK_MODEL" },
  anthropic: { env: "AI_ANTHROPIC_MODEL", fallback: "claude-sonnet-4-6", fallbackEnv: "AI_ANTHROPIC_FALLBACK_MODEL" },
  xai: { env: "AI_XAI_MODEL", fallback: "grok-4.7", fallbackEnv: "AI_XAI_FALLBACK_MODEL" },
  // Direct OpenAI routing is supported when explicitly mapped and configured.
  openai: { env: "AI_OPENAI_MODEL", fallback: "", fallbackEnv: "AI_OPENAI_FALLBACK_MODEL" },
  sambanova: { env: "AI_SAMBANOVA_MODEL", fallback: "DeepSeek-V3.1", fallbackEnv: "AI_SAMBANOVA_FALLBACK_MODEL" },
  cloudflare: { env: "AI_CLOUDFLARE_MODEL", fallback: "@cf/meta/llama-3.3-70b-instruct-fp8-fast", fallbackEnv: "AI_CLOUDFLARE_FALLBACK_MODEL" },
};

const setting = (name: string, fallback = "") =>
  (Deno.env.get(name) ?? fallback).trim();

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
  let primary = setting(cfg.env, cfg.fallback);
  if (provider === "openrouter" && task === "decision_eval") {
    primary = setting("AI_DECISION_MODEL", primary);
  }

  if (provider === "groq") {
    return [...new Set([
      primary,
      "qwen/qwen3.8-27b",
      "openai/gpt-oss-20b",
      setting(cfg.fallbackEnv ?? ""),
    ].filter(Boolean))];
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
        signal: AbortSignal.timeout(7000),
      });
      if (response.ok) {
        const data = await response.json();
        const available = new Set((data?.data ?? []).map((m: any) => m?.id).filter((id: any) => typeof id === "string"));
        const liveFree = freeModels.filter((id) => available.has(id));
        if (liveFree.length) return [...new Set([...liveFree, setting(cfg.fallbackEnv ?? "")].filter(Boolean))];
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
        signal: AbortSignal.timeout(7000),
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
      "@cf/meta/llama-3.2-3b-instruct",
      "@cf/openai/gpt-oss-120b",
      "@cf/openai/gpt-oss-20b",
      "@cf/qwen/qwen3.8-27b",
      "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
      setting(cfg.fallbackEnv ?? ""),
    ].filter(Boolean))];
  }

  const models = [primary];
  if (cfg.fallbackEnv) {
    const builtInFallback = provider === "gemini" ? "gemini-3.6-flash" : "";
    models.push(setting(cfg.fallbackEnv, builtInFallback));
  }
  return [...new Set(models.filter(Boolean))];
}

function isDailyQuotaError(detail: string): boolean {
  const normalized = detail.toLowerCase();
  return /daily.{0,30}(token|quota|limit)|(?:token|quota|limit).{0,30}daily|tokens per day|tpd|daily allowance|per-day quota/.test(normalized);
}

function safeDetail(value: unknown, key: string): string {
  let detail = typeof value === "string" ? value : String(value ?? "Unknown provider error");
  if (key) detail = detail.split(key).join("[REDACTED]");
  return detail.replace(/\s+/g, " ").slice(0, 240);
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
  if (provider === "openrouter" || provider === "groq" || provider === "deepseek" || provider === "sambanova" || provider === "cloudflare") {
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

  if (provider === "openai" || provider === "xai") {
    if (typeof data?.output_text === "string") return data.output_text;
    if (Array.isArray(data?.output)) {
      return data.output.flatMap((item: any) => Array.isArray(item?.content) ? item.content : [])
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

  return Array.isArray(data?.content)
    ? data.content.filter((part: any) => typeof part?.text === "string").map((part: any) => part.text).join("\n")
    : "";
}

function requestFor(provider: string, key: string, model: string, prompt: string) {
  const bearer = {
    Authorization: `Bearer ${key}`,
    "Content-Type": "application/json",
  };
  const chatBody = JSON.stringify({
    model,
    messages: [{ role: "user", content: prompt }],
    ...(provider === "groq" ? {
      max_completion_tokens: 2048,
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
    case "deepseek":
      return {
        url: "https://api.deepseek.com/chat/completions",
        headers: bearer,
        body: chatBody,
      };
    case "sambanova":
      return {
        url: "https://api.sambanova.ai/v1/chat/completions",
        headers: bearer,
        body: JSON.stringify({
          model,
          messages: [{ role: "user", content: prompt }],
          max_tokens: 4096,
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
    case "xai":
      return {
        url: "https://api.x.ai/v1/responses",
        headers: bearer,
        body: JSON.stringify({ model, input: prompt }),
      };
    case "openai":
      return {
        url: "https://api.openai.com/v1/responses",
        headers: bearer,
        body: JSON.stringify({ model, input: prompt, reasoning: { effort: "medium" } }),
      };
    case "anthropic":
      return {
        url: "https://api.anthropic.com/v1/messages",
        headers: {
          "x-api-key": key,
          "anthropic-version": "2023-06-01",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          model,
          max_tokens: Number(setting("AI_ANTHROPIC_MAX_TOKENS", "4096")) || 4096,
          messages: [{ role: "user", content: prompt }],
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
        retries < 2
      ) {
        const delay = retryDelayMs(response, data);
        if (
          delay > 0 &&
          delay <= 80000 &&
          Date.now() + delay + PER_PROVIDER_TIMEOUT_MS + 1000 < deadline
        ) {
          retries++;
          console.log("[KXKO_AI] groq_parallel_rate_limit_wait", JSON.stringify({
            credential: credential.name, model, retry: retries,
            max_retries: 2, delay_ms: delay,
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
  const controllers = models.map(() => new AbortController());
  console.log("[KXKO_AI] groq_parallel_started", JSON.stringify({
    credential: credential.name,
    models,
    concurrent_requests: models.length,
  }));

  return await new Promise((resolve) => {
    let remaining = models.length;
    let winnerChosen = false;

    const recordFailure = (model: string, result: GroqModelAttempt) => {
      attempts.push({
        credential: credential.name,
        provider: "groq",
        model,
        status: result.status,
        elapsed_ms: result.elapsed_ms,
        detail: result.detail,
      });
      console.log("[KXKO_AI] credential_failed", JSON.stringify({
        credential: credential.name,
        provider: "groq",
        model,
        status: result.status,
        elapsed_ms: result.elapsed_ms,
        detail: result.detail,
      }));
      remaining--;
      if (remaining === 0 && !winnerChosen) resolve(null);
    };

    models.forEach((model, index) => {
      void requestGroqModel(
        credential, model, prompt, deadline, controllers[index].signal,
      ).then((result) => {
        if (result.cancelled || winnerChosen) return;

        if (result.ok && result.text) {
          winnerChosen = true;
          console.log("[KXKO_AI] groq_parallel_winner", JSON.stringify({
            credential: credential.name,
            model: result.model,
            elapsed_ms: result.elapsed_ms,
            launched_models: models.length,
          }));
          // First valid model response wins. Cancel any slower requests so
          // they do not keep generating after Kxko already has an answer.
          controllers.forEach((controller, otherIndex) => {
            if (otherIndex !== index) controller.abort();
          });
          resolve({
            model: result.model,
            text: result.text,
            elapsed_ms: result.elapsed_ms,
          });
          return;
        }

        recordFailure(model, result);
      }).catch((error) => {
        if (winnerChosen || controllers[index].signal.aborted) return;
        recordFailure(model, {
          ok: false,
          model,
          status: 0,
          elapsed_ms: 0,
          detail: safeDetail(error, credential.key),
        });
      });
    });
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
  const allowedTasks = new Set(["complex_work", "decision_eval", ...configuredTasks]);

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
    name,
    provider,
    key: setting(name),
  }));
  const configuredCredentials = credentials.filter((item) => item.key);
  const supported = configuredCredentials.filter((item) => ALLOWED_PROVIDERS.has(item.provider));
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
  for (const credential of supported) {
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

    if (credential.provider === "groq") {
      const winner = await attemptGroqModelsInParallel(
        credential, models, prompt, deadline, attempts,
      );
      if (winner) {
        return json(200, {
          task,
          provider: "groq",
          credential: credential.name,
          model: winner.model,
          text: winner.text,
        });
      }
      if (Date.now() >= deadline) {
        console.log("[KXKO_AI] total_upstream_budget_exhausted");
        break;
      }
      // Every configured Groq model has been tried concurrently. Continue
      // to the next provider rather than retrying the same models serially.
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
          if (delay > 0 && delay <= 80000 && Date.now() + delay + PER_PROVIDER_TIMEOUT_MS + 1000 < deadline) {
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
          : typeof data?.error === "string" ? data.error : "Provider returned HTTP error";

        // Retry only short-lived capacity/rate-limit failures. Never retry
        // authentication, billing, or daily-quota failures.
        const retryAfterHeader = Number(response.headers.get("retry-after") ?? "");
        const groqMatch = rawDetail.match(/try again in ([0-9.]+)s/i);
        const groqDelayMs = groqMatch ? Math.ceil(Number(groqMatch[1]) * 1000) : 0;
        const retryDelayMs = credential.provider === "groq" && response.status === 429
          ? (retryAfterHeader > 0 ? retryAfterHeader * 1000 : groqDelayMs)
          : credential.provider === "gemini" && response.status === 503 ? 1200 : 0;
        if (retryDelayMs > 0 && retryDelayMs <= 45000 && Date.now() + retryDelayMs + 500 < deadline) {
          console.log("[KXKO_AI] transient_retry_scheduled", JSON.stringify({
            credential: credential.name, provider: credential.provider, model,
            status: response.status, delay_ms: retryDelayMs,
          }));
          await new Promise((resolve) => setTimeout(resolve, retryDelayMs + 200));
          const retryStarted = Date.now();
          try {
            response = await fetch(request.url, {
              method: "POST",
              headers: request.headers,
              body: request.body,
              signal: AbortSignal.timeout(Math.min(PER_PROVIDER_TIMEOUT_MS, Math.max(1000, deadline - Date.now()))),
            });
            data = await response.json().catch(() => ({}));
            console.log("[KXKO_AI] transient_retry_result", JSON.stringify({
              credential: credential.name, provider: credential.provider, model,
              status: response.status, elapsed_ms: Date.now() - retryStarted,
            }));
          } catch (error) {
            console.log("[KXKO_AI] transient_retry_transport_failed", JSON.stringify({
              credential: credential.name, provider: credential.provider,
              model, detail: safeDetail(error, credential.key),
            }));
          }
        }
      }
      if (!response.ok) {
        const rawDetail = typeof data?.error?.message === "string"
          ? data.error.message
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

        // A daily quota is model-specific: skip this exhausted model and
        // try the next Groq model before moving to another provider.
        const dailyQuotaExhausted = credential.provider === "groq" &&
          isDailyQuotaError(rawDetail);
        if (dailyQuotaExhausted) {
          const nextModel = models[models.indexOf(model) + 1] ?? null;
          console.log("[KXKO_AI] groq_daily_quota_exhausted_skip_model", JSON.stringify({
            credential: credential.name, model, next_model: nextModel,
            status: response.status,
          }));
          if (nextModel) continue;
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
        return json(200, {
          task,
          provider: credential.provider,
          credential: credential.name,
          model,
          text: output,
        });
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

    if (providerSucceeded) break;
    if (Date.now() >= deadline) {
      console.log("[KXKO_AI] total_upstream_budget_exhausted");
      break;
    }
  }

  return json(502, {
    error: "All configured AI credentials failed or the total provider budget expired",
    attempts,
    missing_credentials: credentials.filter((item) => !item.key).map((item) => item.name),
    supported_credentials: supported.map((item) => ({ name: item.name, provider: item.provider })),
    unsupported_credentials: unsupported.map((item) => item.name),
    total_budget_ms: TOTAL_UPSTREAM_BUDGET_MS,
  });
});
