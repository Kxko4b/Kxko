/** Free-tier price checks shared by the Kxko V2 gateway and Deno tests. */

export function numericPrice(value: unknown): number {
  if (value === null || value === undefined || value === "") {
    return Number.POSITIVE_INFINITY;
  }
  const number = Number(value);
  return Number.isFinite(number) ? number : Number.POSITIVE_INFINITY;
}

/**
 * A model is considered free only when prompt/completion and every other
 * advertised price dimension are explicitly zero. Missing or null price
 * dimensions are unknown, so they fail closed instead of risking a charge.
 */
export function isStrictlyFree(
  pricing: Record<string, unknown> | null | undefined,
): boolean {
  if (
    !pricing ||
    numericPrice(pricing.prompt) !== 0 ||
    numericPrice(pricing.completion) !== 0
  ) {
    return false;
  }
  return Object.values(pricing).every((value) => numericPrice(value) === 0);
}


export type ProfiledModel = {
  id: string;
  name?: string;
};

/** Exclude model families the owner has opted out of from every automatic route. */
export function isAllowedAutomaticModel(model: ProfiledModel): boolean {
  const label = (String(model.id || "") + " " + String(model.name || "")).toLowerCase();
  return !/deepseek|anthropic/.test(label);
}

/**
 * The catalogue is already throughput-sorted. Keep that order for fast work,
 * but bias engineering/research toward live models whose names advertise
 * reasoning or coding capability. This is a preference, not a hard filter:
 * every selected model still has to support native tools and be strictly free.
 */
export function rankModelsForProfile<T extends ProfiledModel>(
  models: T[],
  profile: string,
): T[] {
  const normalized = String(profile || "fast").toLowerCase();
  if (normalized !== "engineering" && normalized !== "research") {
    // Preserve catalogue throughput order except that Meta/Llama models are
    // intentionally demoted behind other providers' free models.
    return [...models].sort((left, right) => {
      const leftMeta = /meta[-/]?llama|llama-3/i.test(String(left.id || "") + " " + String(left.name || ""));
      const rightMeta = /meta[-/]?llama|llama-3/i.test(String(right.id || "") + " " + String(right.name || ""));
      return Number(leftMeta) - Number(rightMeta);
    });
  }

  const score = (model: ProfiledModel): number => {
    const label = (String(model.id || "") + " " + String(model.name || "")).toLowerCase();
    let value = /meta[-/]?llama|llama-3/i.test(label) ? -3 : 0;
    if (/reason|reasoning|think|thinking|qwq|glm-z1|magistral|nemotron|(?:^|[-/])r1(?:[-/:.]|$)/i.test(label)) {
      value += 3;
    }
    if (/coder|codegen|starcoder|qwen.*coder/i.test(label)) {
      value += normalized === "engineering" ? 5 : 1;
    }
    if (normalized === "research" && /research|long-context|long context/i.test(label)) {
      value += 1;
    }
    return value;
  };

  return models
    .map((model, index) => ({ model, index, score: score(model) }))
    .sort((left, right) => right.score - left.score || left.index - right.index)
    .map((entry) => entry.model);
}
