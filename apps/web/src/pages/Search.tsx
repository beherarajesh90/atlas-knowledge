import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Search as SearchIcon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Hit } from "../api/types";
import { Banner, Button, EmptyState, PageHeader, PermissionDenied, errorText } from "../components/ui";
import { ScopePicker, refusedChoice } from "../components/ScopePicker";
import { extractionNote, positionLabel } from "../lib/formats";
import { ALL, describeScope, isBlocked, toLabels, toRequest, type ScopeChoice } from "../lib/scope";
import { Viewer } from "../viewer/Viewer";
import { useViewer } from "../viewer/useViewer";
import { useWorkspace } from "../workspace/WorkspaceContext";

export function SearchPage() {
  const { role, current } = useWorkspace();
  const qc = useQueryClient();
  const [choice, setChoice] = useState<ScopeChoice>(ALL);
  const viewer = useViewer();
  const [query, setQuery] = useState("");
  const [asked, setAsked] = useState("");
  const search = useMutation({
    mutationFn: ({ q, within }: { q: string; within: ScopeChoice }) =>
      api<{ hits: Hit[] }>("/search", { method: "POST", body: { query: q, limit: 10, scope: toRequest(within) } }),
    onError: async (error, { within }) => {
      const marked = await refusedChoice(qc, current.tenant_id, within, error);
      // Only mark the choice that was searched with. The person may have picked another since.
      if (marked !== within) setChoice((now) => (now === within ? marked : now));
    },
  });
  if (role === "auditor") return <PermissionDenied what="document search" />;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const q = query.trim();
    if (!q || isBlocked(choice)) return;
    setAsked(q);
    search.mutate({ q, within: choice });
  };
  const widen = () => {
    setChoice(ALL);
    search.mutate({ q: asked, within: ALL });
  };
  // What the results on screen were limited to, which the control may have moved on from.
  const searched = search.variables ? describeScope(toLabels(search.variables.within)) : null;
  const hits = search.data?.hits ?? [];
  return (
    <>
      <PageHeader title="Search" description="Passages from documents you can read. Results combine keyword and meaning matches." />
      <form className="inline-form" onSubmit={submit} role="search">
        <div className="field grow">
          <label htmlFor="q">What are you looking for?</label>
          <input id="q" value={query} onChange={(e) => setQuery(e.target.value)} maxLength={500} />
        </div>
        <Button variant="primary" type="submit" busy={search.isPending} disabled={!query.trim() || isBlocked(choice)}>
          <SearchIcon size={14} aria-hidden="true" /> Search
        </Button>
      </form>
      <div className="search-scope">
        <ScopePicker value={choice} onChange={setChoice} />
      </div>
      {search.isError ? <Banner tone="danger">{errorText(search.error)}</Banner> : null}
      {search.isSuccess && hits.length === 0 ? (
        <EmptyState title={`Nothing found for "${asked}"`} action={searched ? <Button onClick={widen}>Search all documents</Button> : undefined}>
          Only documents you can read are searched, and a file is searchable once it has finished processing.
        </EmptyState>
      ) : null}
      {searched && search.isSuccess ? <p className="muted small" role="status">{searched}</p> : null}
      <ol className="results" aria-live="polite">
        {hits.map((h) => (
          <li key={h.chunk_id} className="result">
            <h2>
              <button type="button" className="link-btn" onClick={() => viewer.open({ chunkId: h.chunk_id, documentId: h.document_id, title: h.document_title })}>
                {h.document_title}
              </button>
            </h2>
            <p className="muted small">
              {[h.section, positionLabel(h.locator, h.page)].filter(Boolean).join(" · ") || "Document"}
            </p>
            {extractionNote(h.extraction) ? <p className="muted small">{extractionNote(h.extraction)}</p> : null}
            {h.review_overdue ? <p className="muted small">This document's review date has passed.</p> : null}
            <p>{h.text.length > 600 ? `${h.text.slice(0, 600)}…` : h.text}</p>
          </li>
        ))}
      </ol>
      {viewer.target ? <Viewer sheet target={viewer.target} onOpen={viewer.open} onClose={viewer.close} /> : null}
    </>
  );
}
