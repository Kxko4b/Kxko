import { isStrictlyFree, numericPrice } from "./pricing.ts";

Deno.test("accepts a fully free model with all advertised dimensions at zero", () => {
  if (!isStrictlyFree({
    prompt: "0",
    completion: "0",
    request: "0",
    image: "0",
    cache_read: "0",
  })) {
    throw new Error("Expected all-zero model pricing to be free.");
  }
});

Deno.test("rejects a model with a request-based fee", () => {
  if (isStrictlyFree({
    prompt: "0",
    completion: "0",
    request: "0.0001",
  })) {
    throw new Error("A request fee must not pass the free-tier gate.");
  }
});

Deno.test("rejects paid modality/cache dimensions even when text is free", () => {
  for (const pricing of [
    { prompt: "0", completion: "0", image: "0.01" },
    { prompt: "0", completion: "0", cache_write: "0.001" },
  ]) {
    if (isStrictlyFree(pricing)) {
      throw new Error("Every advertised non-zero price must be rejected.");
    }
  }
});

Deno.test("rejects missing or unknown optional pricing dimensions", () => {
  for (const pricing of [
    { prompt: "0" },
    { completion: "0" },
    { prompt: "0", completion: "0", request: null },
    { prompt: "0", completion: "0", image: undefined },
  ]) {
    if (isStrictlyFree(pricing)) {
      throw new Error("Missing or unknown price data must fail closed.");
    }
  }
});

Deno.test("invalid numeric prices are not considered free", () => {
  if (numericPrice("not-a-price") !== Number.POSITIVE_INFINITY) {
    throw new Error("Invalid prices must fail closed.");
  }
  if (isStrictlyFree({ prompt: "unknown", completion: "0" })) {
    throw new Error("An invalid prompt price must fail closed.");
  }
});


import { rankModelsForProfile } from "./pricing.ts";

Deno.test("engineering profile prefers coding and reasoning models", () => {
  const models = [
    { id: "fast-general/free" },
    { id: "provider/coder-model:free" },
    { id: "provider/reasoning-model:free" },
  ];
  const ranked = rankModelsForProfile(models, "engineering");
  if (ranked.map((item) => item.id).join(",") !==
      "provider/coder-model:free,provider/reasoning-model:free,fast-general/free") {
    throw new Error("Engineering profile did not prefer coding/reasoning capability.");
  }
});

Deno.test("research profile prefers reasoning while fast profile preserves throughput order", () => {
  const models = [
    { id: "fast-general/free" },
    { id: "provider/reasoning-model:free" },
  ];
  const research = rankModelsForProfile(models, "research");
  const fast = rankModelsForProfile(models, "fast");
  if (research[0].id !== "provider/reasoning-model:free") {
    throw new Error("Research profile did not rank reasoning model first.");
  }
  if (fast[0].id !== "fast-general/free") {
    throw new Error("Fast profile should preserve the catalogue throughput order.");
  }
});


import { freeToolModelFallbacks } from "./pricing.ts";

Deno.test("paid model configuration falls back only to strictly free 32k tool models", () => {
  const models = [
    { id: "paid/coder-model", pricing: { prompt: "0.1", completion: "0.2" }, context_length: 128_000 },
    { id: "small/free-reasoner", pricing: { prompt: "0", completion: "0" }, context_length: 8_000 },
    { id: "fast/free", pricing: { prompt: "0", completion: "0" }, context_length: 64_000 },
    { id: "reasoning/free", pricing: { prompt: "0", completion: "0" }, context_length: 64_000 },
    { id: "unknown-price/free", pricing: { prompt: "0", completion: null }, context_length: 64_000 },
  ];
  const fallbacks = freeToolModelFallbacks(models, "engineering", "paid/coder-model", 3);
  if (fallbacks.join(",") !== "fast/free,reasoning/free") {
    throw new Error("Fallbacks must exclude paid/unknown-price/small-context models.");
  }
});

Deno.test("pinned free model is excluded from its own fallback list", () => {
  const models = [
    { id: "reasoning/free", pricing: { prompt: "0", completion: "0" }, context_length: 64_000 },
    { id: "coder/free", pricing: { prompt: "0", completion: "0" }, context_length: 64_000 },
  ];
  const fallbacks = freeToolModelFallbacks(models, "engineering", "reasoning/free", 2);
  if (fallbacks.includes("reasoning/free") || !fallbacks.includes("coder/free")) {
    throw new Error("The pinned model must not be repeated in the fallback list.");
  }
});
