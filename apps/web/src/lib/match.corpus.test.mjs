// Looks for every passage the server makes from the PDFs in evals/ on its page, the way the
// viewer does. The passages come from evals/viewer_passages.py. JavaScript, because it reads
// files and the web app has no Node types.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { getDocument } from "pdfjs-dist/legacy/build/pdf.mjs";
import { describe, expect, it } from "vitest";
import { findPassage } from "./match";

const datasets = new URL("../../../../evals/datasets/", import.meta.url);
const fonts = `${fileURLToPath(new URL("../../node_modules/pdfjs-dist/standard_fonts", import.meta.url))}/`;
const passages = JSON.parse(readFileSync(new URL("viewer-v1/passages.json", datasets), "utf8"));

const squash = (s) => s.normalize("NFKC").replace(/[\s\u00ad]/g, "");

async function measure(name) {
  const task = getDocument({ data: new Uint8Array(readFileSync(new URL(name, datasets))), standardFontDataUrl: fonts, verbosity: 0 });
  const doc = await task.promise;
  const out = { passages: 0, marked: 0, characters: 0, covered: 0, stray: 0, scattered: 0, disordered: 0 };
  const lastStart = new Map(); // page to where the previous passage on it began
  for (const passage of passages[name]) {
    const content = await (await doc.getPage(passage.page)).getTextContent();
    const items = content.items.filter((i) => typeof i.str === "string").map((i) => i.str);
    const wanted = squash(passage.text);
    const spans = findPassage(items, passage.text);
    out.passages += 1;
    out.characters += wanted.length;
    if (!spans) continue;
    out.marked += 1;
    const pieces = spans.map((s) => squash(items[s.item].slice(s.start, s.end)));
    out.covered += Math.min(wanted.length, pieces.join("").length);
    // Words marked that the passage doesn't hold.
    out.stray += pieces.filter((p) => !wanted.includes(p)).length;
    // Where on the page the marks begin and end, counted in characters.
    const before = items.reduce((at, item) => [...at, at.at(-1) + squash(item).length], [0]);
    const place = (item, offset) => before[item] + squash(items[item].slice(0, offset)).length;
    const first = place(spans[0].item, spans[0].start);
    const last = place(spans.at(-1).item, spans.at(-1).end);
    // Marks spread over far more of the page than the passage is long: a wrong copy of something.
    if (last - first > wanted.length * 1.25 + 150) out.scattered += 1;
    // Passages of a page come in order, so one that starts before the last was found elsewhere.
    if (first < (lastStart.get(passage.page) ?? 0)) out.disordered += 1;
    lastStart.set(passage.page, first);
  }
  await task.destroy();
  return out;
}

const total = (rows) => rows.reduce((sum, r) => Object.fromEntries(Object.entries(r).map(([k, v]) => [k, v + (sum[k] ?? 0)])), {});

describe("matching over the PDFs in evals/", () => {
  const groups = {
    "generated files (v4, v5, formats-v1)": Object.keys(passages).filter((n) => !n.startsWith("viewer-v1/")),
    "browser print": ["viewer-v1/corpus/handbook-print.pdf"],
    "word processor export": ["viewer-v1/corpus/handbook-word.pdf"],
  };
  for (const [label, names] of Object.entries(groups)) {
    it(label, async () => {
      const rows = [];
      for (const name of names) rows.push(await measure(name));
      const sum = total(rows);
      console.log(`${label}: ${sum.marked} of ${sum.passages} passages marked, ${Math.round((100 * sum.covered) / sum.characters)}% of characters, ${sum.stray} stray, ${sum.scattered} scattered, ${sum.disordered} out of order`);
      expect(sum.passages).toBeGreaterThan(0);
      // The rule set in the design: at least nine in ten.
      expect(sum.marked / sum.passages).toBeGreaterThanOrEqual(0.9);
      expect(sum.stray).toBe(0);
      expect(sum.scattered).toBe(0);
      expect(sum.disordered).toBe(0);
    });
  }
});
