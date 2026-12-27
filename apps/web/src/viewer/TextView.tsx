import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { api, isRefused } from "../api/client";
import type { ExtractedText, Passage } from "../api/types";
import { Badge, Banner, Button, errorText, Loading } from "../components/ui";
import { extractionBadge, extractionNote, positionLabel } from "../lib/formats";
import { withoutRepeats } from "../lib/passages";

const BEFORE = 10;
const MORE = 30;
const MOST = 500; // the server's limit for one request

export const REPLACED = "This passage is no longer available. The document may have changed, or your access to it ended.";

/** The text Atlas read, around one passage. `marked` is off when the document was opened from the
 * library, where nothing was cited. */
export function TextView({ passage, marked }: { passage: Passage; marked: boolean }) {
  const [range, setRange] = useState(() => {
    const from = Math.max(0, passage.ordinal - BEFORE);
    return { from, to: from + MORE };
  });
  const q = useQuery({
    queryKey: ["viewer-text", passage.document_id, passage.version_id, range.from, range.to],
    queryFn: () =>
      api<ExtractedText>(`/documents/${passage.document_id}/text?offset=${range.from}&limit=${range.to - range.from}`),
    placeholderData: keepPreviousData,
    retry: false,
    gcTime: 0,
  });
  const cited = useRef<HTMLDivElement>(null);
  const found = q.data?.passages.some((p) => p.chunk_id === passage.chunk_id);

  // Once, when the passage first appears: put it in the upper part of the view.
  const placed = useRef(false);
  useLayoutEffect(() => {
    const el = cited.current;
    const body = el?.closest(".viewer-body");
    if (!el || !body || placed.current || !marked) return;
    placed.current = true;
    body.scrollTop += el.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight / 4;
  });

  if (q.isError) {
    return isRefused(q.error) ? (
      <Banner tone="warning">{REPLACED}</Banner>
    ) : (
      <Trouble onRetry={() => void q.refetch()}>The text couldn't be loaded ({errorText(q.error)}).</Trouble>
    );
  }
  if (!q.data) return <Loading label="Opening the text" />;
  if (q.data.version_id !== passage.version_id || (marked && range.from <= passage.ordinal && !found && !q.isPlaceholderData)) {
    return <Banner tone="warning">{REPLACED}</Banner>;
  }

  const near = new Set(marked ? passage.neighbours.map((n) => n.ordinal) : []);
  const shown = withoutRepeats(q.data.passages, passage.chunk_id);
  const { total, locator, notes } = q.data;
  return (
    <div className="viewer-text">
      {near.size > 0 ? <Legend /> : null}
      {notes.map((n) => <Banner key={n} tone="warning">{n}</Banner>)}
      {range.from > 0 ? (
        <Button
          variant="ghost"
          busy={q.isFetching}
          onClick={() => setRange((r) => {
            const from = Math.max(0, r.from - MORE);
            return { from, to: Math.min(r.to, from + MOST) };
          })}
        >
          Show earlier
        </Button>
      ) : null}
      {shown.map((p, i) => {
        const before = shown[i - 1];
        const where = [p.section, positionLabel(locator, p.page)].filter(Boolean).join(" · ");
        const headed = where && (!before || before.section !== p.section || before.page !== p.page);
        const isCited = marked && p.chunk_id === passage.chunk_id;
        const tone = isCited ? " cited" : near.has(p.ordinal) ? " near" : "";
        return (
          <div key={p.chunk_id} ref={isCited ? cited : undefined} className={`viewer-passage${tone}`}>
            {headed ? <h3 className="viewer-where">{where}</h3> : null}
            {extractionBadge(p.extraction) ? (
              <Badge tone="warning" title={extractionNote(p.extraction) ?? undefined}>{extractionBadge(p.extraction)}</Badge>
            ) : null}
            {/* Paragraphs are marked one by one, so the wash doesn't run across the gaps. */}
            {p.text.split(/\n{2,}/).map((para, n) => (
              <p key={n}>{isCited ? <mark className="wash">{para}</mark> : near.has(p.ordinal) ? <mark className="wash faint">{para}</mark> : para}</p>
            ))}
          </div>
        );
      })}
      {range.to < total ? (
        <Button
          variant="ghost"
          busy={q.isFetching}
          onClick={() => setRange((r) => {
            const to = r.to + MORE;
            return { from: Math.max(r.from, to - MOST), to };
          })}
        >
          Show later
        </Button>
      ) : null}
    </div>
  );
}

/** Something that may work on a second try. */
export function Trouble({ children, onRetry }: { children: ReactNode; onRetry: () => void }) {
  return (
    <Banner tone="warning">
      {children}{" "}
      <button type="button" className="link-btn" onClick={onRetry}>
        Try again
      </button>
    </Banner>
  );
}

export function Legend() {
  return (
    <p className="viewer-legend small muted">
      <span className="swatch" aria-hidden="true" /> Cited passage
      <span className="swatch faint" aria-hidden="true" /> Atlas may also have read this
    </p>
  );
}
