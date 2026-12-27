/**
 * Finds a stored passage in the text of a PDF page.
 *
 * The server and the browser read a PDF with different libraries, so lines and spacing don't
 * agree. Both sides are reduced to their characters, and long runs of the passage are looked for
 * in the page, in order. Too little found means nothing is marked, because a wrong mark is worse
 * than none.
 */

/** Characters `start` to `end` of one piece of page text. */
export interface Span {
  item: number;
  start: number;
  end: number;
}

const SHORTEST = 20; // characters; anything shorter turns up by chance
const DRIFT = 300; // how much other text, such as a header, may sit inside a passage
const FEWEST = 8; // characters in a passage worth looking for at all
const DENSEST = 60_000; // characters on a page; beyond this the search would freeze the tab
const IGNORED = /[\s\u00ad\u200b-\u200d\ufeff]/g;

/** One character with its combining marks, as the comparison reads it. */
const CLUSTER = /\P{M}\p{M}*|\p{M}+/gu;
const reduce = (cluster: string) => cluster.normalize("NFKC").replace(IGNORED, "");
const reduceAll = (s: string) => (s.match(CLUSTER) ?? []).map(reduce).join("");

/** A line of a table as the server's PDF reader decides it: two or more numbers. */
const isRow = (line: string) =>
  line.length <= 200 && line.split(/[\s|]+/).filter((c) => /^[(+-]?[€$£]?\d[\d.,:/]*[%)]?$/.test(c)).length >= 2;

function isTable(passage: string): boolean {
  const [, ...rows] = passage.split("\n").filter((l) => l.trim());
  return rows.length >= 2 && rows.every(isRow);
}

interface Run {
  p: number;
  t: number;
  length: number;
}

/** The longest stretch found in both `p[p0..p1)` and `t[t0..t1)`. */
function longest(p: string, t: string, p0: number, p1: number, t0: number, t1: number): Run {
  const best: Run = { p: p0, t: t0, length: 0 };
  const row = new Int32Array(Math.max(0, t1 - t0) + 1);
  for (let i = p0; i < p1; i++) {
    const ch = p.charCodeAt(i);
    for (let j = t1 - 1; j >= t0; j--) {
      const k = j - t0;
      const n = t.charCodeAt(j) === ch ? row[k]! + 1 : 0;
      row[k + 1] = n;
      // ">=" while going backwards keeps the earliest place on the page.
      if (n > 0 && (n > best.length || (n === best.length && i - n + 1 === best.p))) {
        best.length = n;
        best.p = i - n + 1;
        best.t = j - n + 1;
      }
    }
  }
  return best;
}

/** The longest run first, then what is left on either side of it, so the order is kept. */
function runs(p: string, t: string, p0: number, p1: number, t0: number, t1: number): Run[] {
  if (p1 - p0 < SHORTEST || t1 - t0 < SHORTEST) return [];
  const run = longest(p, t, p0, p1, t0, t1);
  if (run.length < SHORTEST) return [];
  const after = { p: run.p + run.length, t: run.t + run.length };
  return [
    ...runs(p, t, p0, run.p, Math.max(t0, run.t - (run.p - p0) - DRIFT), run.t),
    run,
    ...runs(p, t, after.p, p1, after.t, Math.min(t1, after.t + (p1 - after.p) + DRIFT)),
  ];
}

export function findPassage(items: readonly string[], passage: string): Span[] | null {
  let page = "";
  const at: Span[] = []; // where each character of `page` came from
  items.forEach((item, i) => {
    for (const m of item.matchAll(CLUSTER)) {
      const reduced = reduce(m[0]);
      page += reduced;
      for (let n = 0; n < reduced.length; n++) at.push({ item: i, start: m.index, end: m.index + m[0].length });
    }
  });
  const wanted = reduceAll(passage);
  if (wanted.length < FEWEST || page.length > DENSEST) return null;

  let found: Run[];
  if (wanted.length < SHORTEST) {
    // A short passage is marked only where there is one place it can be.
    const t = page.indexOf(wanted);
    found = t < 0 || page.indexOf(wanted, t + 1) >= 0 ? [] : [{ p: 0, t, length: wanted.length }];
  } else if (isTable(passage)) {
    found = [longest(wanted, page, 0, wanted.length, 0, page.length)];
  } else {
    found = runs(wanted, page, 0, wanted.length, 0, page.length);
  }
  if (found.reduce((sum, r) => sum + r.length, 0) * 2 < wanted.length) return null;

  const spans: Span[] = [];
  for (const run of found) {
    for (let n = run.t; n < run.t + run.length; n++) {
      const here = at[n]!;
      const last = spans.at(-1);
      // Spaces left out of the comparison are marked along with the words around them.
      if (last && last.item === here.item && here.start >= last.start && here.start - last.end <= 2) last.end = Math.max(last.end, here.end);
      else spans.push({ ...here });
    }
  }
  return spans;
}
