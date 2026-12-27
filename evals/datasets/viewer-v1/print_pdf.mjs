// Prints handbook.md to a two-column PDF with a browser, to give the passage matching a file
// made very differently from the other PDFs here. Run from apps/web:
//
//     node ../../evals/datasets/viewer-v1/print_pdf.mjs
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(new URL("../../../apps/web/package.json", import.meta.url));
const { chromium } = require("@playwright/test");

const here = (name) => fileURLToPath(new URL(name, import.meta.url));
// Printed with real ligature characters, as some typesetting tools produce them. The font has to
// map its ligature shapes back to those characters; some map them to private codes.
const ligated = (s) => s.replaceAll("fi", "\ufb01").replaceAll("fl", "\ufb02");
const escape = (s) => s.replaceAll("&", "&amp;").replaceAll("<", "&lt;");

const blocks = readFileSync(here("handbook.md"), "utf8").replaceAll("\r\n", "\n").trim().split("\n\n");
const body = blocks
  .map((block) => {
    if (block.startsWith("## ")) return `<h2>${escape(block.slice(3))}</h2>`;
    if (block.startsWith("# ")) return `<h1>${escape(block.slice(2))}</h1>`;
    if (block.startsWith("Year ")) return `<pre>${escape(block)}</pre>`;
    return `<p>${escape(ligated(block))}</p>`;
  })
  .join("\n");

const html = `<!doctype html><html lang="en-GB"><meta charset="utf-8"><style>
body { font-family: "Times New Roman", serif; font-size: 11pt; line-height: 1.4; column-count: 2; column-gap: 8mm; text-align: justify; hyphens: auto; }
h1 { column-span: all; font-size: 17pt; } h2 { font-size: 12pt; break-after: avoid; }
pre { font-family: "Times New Roman", serif; font-size: 10pt; break-inside: avoid; }
</style>${body}</html>`;

const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage();
await page.setContent(html, { waitUntil: "networkidle" });
const margin = (text) => `<div style="font-size:8pt;width:100%;text-align:center">${text}</div>`;
await page.pdf({
  path: here("corpus/handbook-print.pdf"),
  format: "A4",
  margin: { top: "18mm", bottom: "18mm", left: "16mm", right: "16mm" },
  displayHeaderFooter: true,
  headerTemplate: margin("Lanternfield Observatory, internal"),
  footerTemplate: margin('Page <span class="pageNumber"></span> of <span class="totalPages"></span>'),
});
await browser.close();
