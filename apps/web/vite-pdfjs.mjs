// PDF.js fetches fonts, character maps and image decoders while it draws. They are served from
// the app itself, under /pdfjs/, so opening a document asks nothing of another server.
import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const ROOT = new URL("./node_modules/pdfjs-dist/", import.meta.url);
const FOLDERS = ["cmaps", "standard_fonts", "wasm", "iccs"];
const TYPES = { wasm: "application/wasm", js: "text/javascript" };

/** Served path to file on disk. */
function assets() {
  const found = new Map();
  for (const folder of FOLDERS) {
    for (const name of readdirSync(new URL(`${folder}/`, ROOT))) {
      // quickjs runs the scripts inside a PDF. Nothing here runs them, so it isn't shipped.
      if (name.includes("quickjs") || name.includes("QUICKJS")) continue;
      found.set(`pdfjs/${folder}/${name}`, fileURLToPath(new URL(`${folder}/${name}`, ROOT)));
    }
  }
  return found;
}

export default function pdfjsAssets() {
  return {
    name: "pdfjs-assets",
    configureServer(server) {
      const files = assets();
      server.middlewares.use((req, res, next) => {
        const path = files.get((req.url ?? "").split("?")[0].slice(1));
        if (!path) return next();
        res.setHeader("Content-Type", TYPES[path.split(".").pop()] ?? "application/octet-stream");
        res.end(readFileSync(path));
      });
    },
    generateBundle() {
      for (const [fileName, path] of assets()) this.emitFile({ type: "asset", fileName, source: readFileSync(path) });
    },
  };
}
