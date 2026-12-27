import { useMutation } from "@tanstack/react-query";
import { Search as SearchIcon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Hit } from "../api/types";
import { Banner, Button, EmptyState, PageHeader, PermissionDenied, errorText } from "../components/ui";
import { extractionNote, positionLabel } from "../lib/formats";
import { Viewer } from "../viewer/Viewer";
import { useViewer } from "../viewer/useViewer";
import { useWorkspace } from "../workspace/WorkspaceContext";

export function SearchPage() {
  const { role } = useWorkspace();
  const viewer = useViewer();
  const [query, setQuery] = useState("");
  const [asked, setAsked] = useState("");
  const search = useMutation({
    mutationFn: (q: string) => api<{ hits: Hit[] }>("/search", { method: "POST", body: { query: q, limit: 10 } }),
  });
  if (role === "auditor") return <PermissionDenied what="document search" />;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const q = query.trim();
    if (!q) return;
    setAsked(q);
    search.mutate(q);
  };
  const hits = search.data?.hits ?? [];
  return (
    <>
      <PageHeader title="Search" description="Passages from documents you can read. Results combine keyword and meaning matches." />
      <form className="inline-form" onSubmit={submit} role="search">
        <div className="field grow">
          <label htmlFor="q">What are you looking for?</label>
          <input id="q" value={query} onChange={(e) => setQuery(e.target.value)} maxLength={500} />
        </div>
        <Button variant="primary" type="submit" busy={search.isPending} disabled={!query.trim()}>
          <SearchIcon size={14} aria-hidden="true" /> Search
        </Button>
      </form>
      {search.isError ? <Banner tone="danger">{errorText(search.error)}</Banner> : null}
      {search.isSuccess && hits.length === 0 ? (
        <EmptyState title={`Nothing found for "${asked}"`}>
          Only documents you can read are searched, and a file is searchable once it has finished processing.
        </EmptyState>
      ) : null}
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
            <p>{h.text.length > 600 ? `${h.text.slice(0, 600)}…` : h.text}</p>
          </li>
        ))}
      </ol>
      {viewer.target ? <Viewer sheet target={viewer.target} onOpen={viewer.open} onClose={viewer.close} /> : null}
    </>
  );
}
