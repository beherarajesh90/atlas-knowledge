import { ChevronLeft, ChevronRight, Minus, Plus } from "lucide-react";
import { AnnotationMode, getDocument, GlobalWorkerOptions, TextLayer, type PDFDocumentProxy } from "pdfjs-dist/legacy/build/pdf.mjs";
import workerUrl from "pdfjs-dist/legacy/build/pdf.worker.min.mjs?url";
import { useEffect, useRef, useState } from "react";
import type { Passage } from "../api/types";
import { Banner, Loading } from "../components/ui";
import { findPassage, type Span } from "../lib/match";

GlobalWorkerOptions.workerSrc = workerUrl;

const ZOOMS = [0.75, 1, 1.25, 1.5, 2, 2.5];
const MAX_IMAGE = 40_000_000; // pixels in one picture inside the PDF, as on the server
const MAX_CANVAS = 16_000_000; // pixels in the drawn page

interface Props {
  bytes: ArrayBuffer;
  passage: Passage;
  /** False when the document was opened from the library, with no passage to point at. */
  marked: boolean;
  /** The passage was looked for on its page and not found. */
  onMiss: (chunkId: string) => void;
  onFail: () => void;
}

/** One page of a PDF as it looks, with the cited passage marked on it. Annotations, and with them
 * links, forms and scripts, are not drawn. */
export default function PdfView({ bytes, passage, marked, onMiss, onFail }: Props) {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  // From the library nothing was cited, so the document starts at its first page.
  const start = marked ? (passage.page ?? 1) : 1;
  const [page, setPage] = useState(start);
  const [zoom, setZoom] = useState(1);
  const [width, setWidth] = useState(0);
  const [drawn, setDrawn] = useState(false);
  const [missed, setMissed] = useState(false);
  const holder = useRef<HTMLDivElement>(null);
  const fail = useRef(onFail);
  fail.current = onFail;
  const miss = useRef(onMiss);
  miss.current = onMiss;

  useEffect(() => {
    const task = getDocument({
      data: new Uint8Array(bytes.slice(0)), // PDF.js takes the buffer it is given
      cMapUrl: "/pdfjs/cmaps/",
      cMapPacked: true,
      standardFontDataUrl: "/pdfjs/standard_fonts/",
      wasmUrl: "/pdfjs/wasm/",
      iccUrl: "/pdfjs/iccs/",
      enableXfa: false,
      maxImageSize: MAX_IMAGE,
    });
    let gone = false;
    task.promise.then(
      (d) => {
        if (!gone) setDoc(d);
      },
      () => {
        if (!gone) fail.current();
      },
    );
    return () => {
      gone = true;
      setDoc(null);
      void task.destroy();
    };
  }, [bytes]);

  // Another passage of the same document: go to its page.
  useEffect(() => setPage(start), [passage.chunk_id, start]);
  // What was found on each page, so zooming doesn't search again.
  const searched = useRef(new Map<string, { cited: Span[] | null; near: Span[] }>());

  useEffect(() => {
    const el = holder.current;
    if (!el) return;
    const watch = new ResizeObserver(([entry]) => setWidth(Math.floor(entry!.contentRect.width)));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);

  // A passage that was read by recognition, or describes a picture, has no words to find.
  const look = marked && !passage.extraction;
  // Scroll to the mark once per passage, not again after a zoom.
  const placed = useRef("");

  useEffect(() => {
    const el = holder.current;
    if (!doc || !el || !width) return;
    let gone = false;
    let task: { cancel: () => void } | undefined;
    let layer: TextLayer | undefined;
    setMissed(false);
    void (async () => {
      const pdfPage = await doc.getPage(Math.min(page, doc.numPages));
      if (gone) return;
      const scale = (width / pdfPage.getViewport({ scale: 1 }).width) * zoom;
      const viewport = pdfPage.getViewport({ scale });
      const sheet = document.createElement("div");
      sheet.className = "pdf-sheet";
      sheet.style.width = `${Math.floor(viewport.width)}px`;
      sheet.style.height = `${Math.floor(viewport.height)}px`;
      // Some PDFs measure their pages in units larger than a point.
      sheet.style.setProperty("--total-scale-factor", String(scale * viewport.userUnit));
      const canvas = document.createElement("canvas");
      const sharp = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(MAX_CANVAS / (viewport.width * viewport.height)));
      canvas.width = Math.floor(viewport.width * sharp);
      canvas.height = Math.floor(viewport.height * sharp);
      const words = document.createElement("div");
      words.className = "textLayer";
      sheet.append(canvas, words);
      const render = pdfPage.render({
        canvas,
        viewport,
        transform: sharp === 1 ? undefined : [sharp, 0, 0, sharp, 0, 0],
        annotationMode: AnnotationMode.DISABLE,
      });
      task = render;
      layer = new TextLayer({ textContentSource: pdfPage.streamTextContent(), container: words, viewport });
      await Promise.all([render.promise, layer.render()]);
      if (gone) return;

      const items = layer.textContentItemsStr;
      const key = `${passage.chunk_id}:${page}:${look}`;
      let found = searched.current.get(key);
      if (!found) {
        found = {
          cited: look && passage.page === page ? findPassage(items, passage.text) : null,
          near: look ? passage.neighbours.filter((n) => n.page === page).flatMap((n) => findPassage(items, n.text) ?? []) : [],
        };
        searched.current.set(key, found);
      }
      const { cited, near } = found;
      paint(layer.textDivs, items, cited ?? [], near);
      el.replaceChildren(sheet);
      setDrawn(true);
      if (look && passage.page === page && !cited) {
        setMissed(true);
        miss.current(passage.chunk_id);
      }

      const first = sheet.querySelector("mark.cited");
      const body = el.closest(".viewer-body");
      if (first && body && placed.current !== passage.chunk_id) {
        placed.current = passage.chunk_id;
        body.scrollTop += first.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight / 4;
      }
    })().catch(() => {
      if (!gone) fail.current(); // a cancelled draw also lands here, with `gone` set
    });
    return () => {
      gone = true;
      task?.cancel();
      layer?.cancel();
    };
  }, [doc, page, zoom, width, look, passage]);

  const pages = doc?.numPages ?? 0;
  const turn = (by: number) => setPage((p) => Math.min(Math.max(1, p + by), pages || 1));
  const turnRef = useRef(turn);
  turnRef.current = turn;

  // Arrows turn pages while the viewer has focus, unless they are needed to scroll a wide page.
  // Listened for on the window, because a page button that becomes disabled drops the focus.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const by = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
      if (!by || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.defaultPrevented) return;
      const el = holder.current;
      const inside = e.target === document.body || (e.target instanceof Node && el?.closest(".viewer")?.contains(e.target));
      if (!el || !inside || el.scrollWidth > el.clientWidth) return;
      if (e.target instanceof HTMLElement && e.target.closest("input, textarea, select")) return;
      e.preventDefault();
      turnRef.current(by);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const zoomAt = ZOOMS.indexOf(zoom);
  const elsewhere = look ? [...new Set(passage.neighbours.map((n) => n.page))].filter((p): p is number => p !== null && p !== page) : [];
  const fainter = look && passage.neighbours.some((n) => n.page === page);
  return (
    <div className="pdf">
      <div className="pdf-bar">
        <button className="icon-btn" onClick={() => turn(-1)} disabled={page <= 1} aria-label="Previous page" title="Previous page">
          <ChevronLeft size={16} aria-hidden="true" />
        </button>
        <span className="small num" aria-live="polite">
          {pages ? `Page ${Math.min(page, pages)} of ${pages}` : ""}
        </span>
        <button className="icon-btn" onClick={() => turn(1)} disabled={!pages || page >= pages} aria-label="Next page" title="Next page">
          <ChevronRight size={16} aria-hidden="true" />
        </button>
        <span className="pdf-bar-gap" />
        <button className="icon-btn" onClick={() => setZoom(ZOOMS[zoomAt - 1]!)} disabled={zoomAt === 0} aria-label="Zoom out" title="Zoom out">
          <Minus size={16} aria-hidden="true" />
        </button>
        <button className="icon-btn" onClick={() => setZoom(ZOOMS[zoomAt + 1]!)} disabled={zoomAt === ZOOMS.length - 1} aria-label="Zoom in" title="Zoom in">
          <Plus size={16} aria-hidden="true" />
        </button>
      </div>
      {missed && passage.page === page ? (
        <Banner tone="warning">The passage couldn't be found on this page, so nothing is marked. The words Atlas read are under Passage text.</Banner>
      ) : null}
      {fainter || elsewhere.length ? (
        <p className="small muted">
          {fainter ? <><span className="swatch" aria-hidden="true" /> Atlas may also have read the fainter text. </> : null}
          {elsewhere.map((p) => (
            <button key={p} type="button" className="link-btn" onClick={() => setPage(p)}>
              Atlas may also have read text on page {p}
            </button>
          ))}
        </p>
      ) : null}
      {!drawn ? <Loading label="Drawing the page" /> : null}
      <div ref={holder} className="pdf-page" tabIndex={0} role="group" aria-label={`Page ${page}`} />
    </div>
  );
}

/** Wrap the found characters of each piece of text in <mark>. Built from text nodes only. */
function paint(divs: HTMLElement[], items: string[], cited: Span[], near: Span[]) {
  const by = new Map<number, Uint8Array>();
  const fill = (spans: Span[], value: number) => {
    for (const s of spans) {
      let kinds = by.get(s.item);
      if (!kinds) by.set(s.item, (kinds = new Uint8Array(items[s.item]!.length)));
      kinds.fill(value, s.start, s.end);
    }
  };
  fill(near, 1);
  fill(cited, 2); // the cited passage wins where the two overlap
  for (const [item, kinds] of by) {
    const text = items[item]!;
    const parts: Node[] = [];
    for (let start = 0; start < text.length; ) {
      let end = start + 1;
      while (end < text.length && kinds[end] === kinds[start]) end++;
      const piece = document.createTextNode(text.slice(start, end));
      if (kinds[start]) {
        const mark = document.createElement("mark");
        mark.className = kinds[start] === 2 ? "cited" : "near";
        mark.append(piece);
        parts.push(mark);
      } else parts.push(piece);
      start = end;
    }
    divs[item]?.replaceChildren(...parts);
  }
}
