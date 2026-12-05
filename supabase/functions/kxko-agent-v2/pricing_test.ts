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
