/** Stored passages repeat the last words of the one before, so that a sentence cut at the boundary
 * can still be found. Shown one after another, the repeat has to go. */

// Shorter matches are chance. The server never repeats more than 150 characters.
const MIN_REPEAT = 12;
const MAX_REPEAT = 300;

interface Passage {
  chunk_id: string;
  section: string | null;
  page: number | null;
  text: string;
}

function repeated(first: string, second: string): number {
  for (let n = Math.min(first.length, second.length, MAX_REPEAT); n >= MIN_REPEAT; n -= 1) {
    if (first.endsWith(second.slice(0, n))) return n;
  }
  return 0;
}

/** `keep` is the cited passage, which stays whole: the repeat comes off its neighbour instead. */
export function withoutRepeats<T extends Passage>(passages: T[], keep: string | null): T[] {
  const out = passages.map((p) => ({ ...p }));
  for (let i = 1; i < passages.length; i += 1) {
    const before = passages[i - 1]!;
    const after = passages[i]!;
    if (before.section !== after.section || before.page !== after.page) continue;
    const n = repeated(before.text, after.text);
    if (!n) continue;
    if (after.chunk_id === keep) out[i - 1]!.text = out[i - 1]!.text.slice(0, -n).trimEnd();
    else out[i]!.text = out[i]!.text.slice(n).trimStart();
  }
  return out;
}
