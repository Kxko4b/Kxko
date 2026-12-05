/** Free-tier price checks shared by the Kxko V2 gateway and Deno tests. */

export function numericPrice(value: unknown): number {
  const number = Number(value);
  return Number.isFinite(number) ? number : Number.POSITIVE_INFINITY;
}

/**
 * A model is considered free only when prompt/completion and every other
 * advertised price dimension are zero. Missing prompt/completion pricing is
 * not treated as free; null optional dimensions are acceptable.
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
  return Object.values(pricing).every((value) =>
    value === null || value === undefined || numericPrice(value) === 0
  );
}
