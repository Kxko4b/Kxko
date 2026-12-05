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
