/** Is the candidate better, worse or the same as the baseline for one measure?
 * `tolerance` is the share of the baseline below which a difference counts as noise, for timings
 * and token counts. Rates and counts that must be exact use no tolerance. */
export function verdict(a: number | null | undefined, b: number | null | undefined, better: "higher" | "lower", tolerance = 0): { text: string; tone: "success" | "danger" | "neutral" } {
  if (a == null || b == null || a === b) return { text: "same", tone: "neutral" };
  if (tolerance > 0 && a !== 0 && Math.abs(b - a) / Math.abs(a) < tolerance) return { text: "about the same", tone: "neutral" };
  const improved = better === "higher" ? b > a : b < a;
  return improved ? { text: "better", tone: "success" } : { text: "worse", tone: "danger" };
}
