import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Download, X } from "lucide-react";
import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { api, apiBytes, isRefused } from "../api/client";
import type { ExtractedText, Passage } from "../api/types";
import { Banner, Button, errorText } from "../components/ui";
import { extractionNote, positionLabel, viewerKind } from "../lib/formats";
import { saveBytes } from "../lib/save";
import { TableView } from "./TableView";
import { REPLACED, TextView, Trouble } from "./TextView";
import type { ViewerTarget } from "./useViewer";

// PDF.js is large, so it is fetched the first time a PDF is opened.
const PdfView = lazy(() => import("./PdfView"));

interface Props {
  target: ViewerTarget;
  onOpen: (next: ViewerTarget) => void;
  onClose: () => void;
  /** A sheet over the page, for pages that have no column for it. */
  sheet?: boolean;
}

const fileUrl = (p: Passage) => `/documents/${p.document_id}/file?version=${p.version_id}`;

export function Viewer({ target, onOpen, onClose, sheet }: Props) {
  // Opened from the library there is no passage yet, so start at the first one.
  const first = useQuery({
    queryKey: ["viewer-first", target.documentId],
    queryFn: () => api<ExtractedText>(`/documents/${target.documentId}/text?limit=1`),
    enabled: !target.chunkId,
    retry: false,
    gcTime: 0,
  });
  const chunkId = target.chunkId ?? first.data?.passages[0]?.chunk_id;
  const marked = Boolean(target.chunkId);

  // Asked again for every passage and on return to the tab, so withdrawn access is respected.
  const q = useQuery({
    queryKey: ["passage", chunkId],
    queryFn: () => api<Passage>(`/sources/${chunkId}`),
    enabled: Boolean(chunkId),
    placeholderData: keepPreviousData,
    refetchOnWindowFocus: true,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  // A failed check keeps the earlier answer in the query, so it must not be shown.
  const passage = q.isError || first.isError ? undefined : q.data;
  const kind = passage ? viewerKind(passage.mime_type) : null;

  const file = useQuery({
    queryKey: ["viewer-file", passage?.document_id, passage?.version_id],
    queryFn: () => apiBytes(fileUrl(passage!)),
    enabled: kind === "image" || kind === "pdf",
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
  const download = useMutation({
    mutationFn: async (p: Passage) => saveBytes(await apiBytes(fileUrl(p)), p.filename ?? "document"),
    gcTime: 0,
  });

  const [missed, setMissed] = useState<string | null>(null);
  // The passage whose page PDF.js could not open or draw. The next one is tried afresh.
  const [undrawable, setUndrawable] = useState<string | null>(null);
  const forget = download.reset;
  useEffect(() => forget(), [forget, passage?.version_id]);

  // Focus moves in when the viewer opens and back to where it was when it closes.
  const root = useRef<HTMLElement>(null);
  useEffect(() => {
    const came = document.activeElement as HTMLElement | null;
    root.current?.focus({ preventScroll: true });
    return () => came?.focus({ preventScroll: true });
  }, []);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && e.target.closest("input, textarea, select");
      if (e.key === "Escape" && !e.defaultPrevented && !typing) close.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const group = target.group ?? [];
  const at = group.findIndex((g) => g.chunkId === target.chunkId);
  const step = (to: number) => onOpen({ ...group[to]!, group });
  const where = passage
    ? [passage.filename, passage.section, positionLabel(passage.locator, passage.page)].filter(Boolean).join(" · ")
    : "";
  const error = first.error ?? q.error;
  const gone = isRefused(error) || (first.isSuccess && !chunkId);

  return (
    <aside ref={root} tabIndex={-1} className={`viewer${sheet ? " viewer-sheet" : ""}`} aria-label={`Document: ${target.title}`}>
      <header className="viewer-head">
        <div className="viewer-name">
          <h2>{passage?.document_title ?? target.title}</h2>
          <p className="muted small">{where}</p>
        </div>
        {passage ? (
          <Button busy={download.isPending} onClick={() => download.mutate(passage)}>
            <Download size={14} aria-hidden="true" /> Download original
          </Button>
        ) : null}
        <button className="icon-btn" onClick={onClose} aria-label="Close document" title="Close">
          <X size={16} aria-hidden="true" />
        </button>
      </header>
      {download.isError && passage ? <Banner tone="danger">{errorText(download.error)}</Banner> : null}

      {passage && marked ? (
        <details
          className="viewer-quote"
          key={passage.chunk_id}
          // Open where the page can't show the words itself.
          open={(kind === "pdf" && (Boolean(passage.extraction) || missed === passage.chunk_id)) || undefined}
        >
          <summary className="small">Passage text</summary>
          {extractionNote(passage.extraction) ? <p className="small muted">{extractionNote(passage.extraction)}</p> : null}
          <blockquote>{passage.text}</blockquote>
        </details>
      ) : null}

      <div className="viewer-body" aria-busy={q.isPlaceholderData || undefined}>
        {gone ? (
          <Banner tone="warning">{marked ? REPLACED : "This document can't be shown. It may have changed, or your access to it ended."}</Banner>
        ) : error ? (
          // Nothing of the document is shown until the check succeeds.
          <Trouble onRetry={() => void (first.isError ? first.refetch() : q.refetch())}>Atlas couldn't open this just now ({errorText(error)}).</Trouble>
        ) : !passage ? (
          <Placeholder />
        ) : (
          // A PDF stays loaded while stepping between its passages.
          <Shown key={kind === "pdf" ? passage.version_id : passage.chunk_id}>
            {kind === "image" ? <Picture title={passage.document_title} mime={passage.mime_type} bytes={file.data} failed={file.isError} /> : null}
            {extractionNote(passage.extraction) ? <Banner tone="warning">{extractionNote(passage.extraction)}</Banner> : null}
            {kind === "pdf" ? (
              file.isError || undrawable === passage.chunk_id ? (
                <>
                  <Trouble onRetry={() => (file.isError ? void file.refetch() : setUndrawable(null))}>
                    {file.isError ? `The file couldn't be fetched (${errorText(file.error)}).` : "This PDF couldn't be drawn."} Here is the text Atlas read.
                  </Trouble>
                  <TextView key={passage.chunk_id} passage={passage} marked={marked} />
                </>
              ) : !file.data ? (
                <Placeholder />
              ) : (
                <Suspense fallback={<Placeholder />}>
                  <PdfView bytes={file.data} passage={passage} marked={marked} onMiss={setMissed} onFail={() => setUndrawable(passage.chunk_id)} />
                </Suspense>
              )
            ) : kind === "table" ? (
              <TableView passage={passage} marked={marked} />
            ) : (
              <TextView passage={passage} marked={marked} />
            )}
          </Shown>
        )}
      </div>

      {at >= 0 && group.length > 1 ? (
        <footer className="viewer-foot">
          <span className="muted small num">Source {at + 1} of {group.length}</span>
          <Button disabled={at === 0} onClick={() => step(at - 1)}>
            <ChevronLeft size={14} aria-hidden="true" /> Previous
          </Button>
          <Button disabled={at === group.length - 1} onClick={() => step(at + 1)}>
            Next <ChevronRight size={14} aria-hidden="true" />
          </Button>
        </footer>
      ) : null}
    </aside>
  );
}

function Shown({ children }: { children: ReactNode }) {
  return <div className="viewer-shown">{children}</div>;
}

/** A page-shaped wait. */
function Placeholder() {
  return (
    <div className="viewer-page viewer-placeholder" role="status">
      <span className="sr-only">Opening the document</span>
      {[60, 92, 88, 95, 40, 90, 85, 70].map((w, i) => <div key={i} className="skeleton" style={{ width: `${w}%` }} />)}
    </div>
  );
}

/** The uploaded picture. The bytes are drawn by an <img>, which runs nothing they contain. */
function Picture({ title, mime, bytes, failed }: { title: string; mime: string; bytes: ArrayBuffer | undefined; failed: boolean }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!bytes) return;
    const next = URL.createObjectURL(new Blob([bytes], { type: mime }));
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [bytes, mime]);
  if (failed) return <Banner tone="warning">The picture couldn't be loaded. Its text is below.</Banner>;
  return url ? <img className="viewer-picture" src={url} alt={`${title}, as uploaded. The text read from it follows.`} /> : <Placeholder />;
}
