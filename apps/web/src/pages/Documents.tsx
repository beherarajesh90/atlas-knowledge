import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Doc, Page } from "../api/types";
import { Badge, Banner, Button, EmptyState, ErrorState, PageHeader, SkeletonRows, errorText, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";
import { DocumentPanel } from "./DocumentPanel";

type View = "readable" | "metadata";

export function StatusBadge({ doc }: { doc: Doc }) {
  if (doc.ingest_status === "pending") return <Badge tone="warning">Processing</Badge>;
  if (doc.ingest_status === "failed") return <Badge tone="danger">Failed</Badge>;
  if (doc.searchable) return <Badge tone="success">Searchable</Badge>;
  return <Badge>No file</Badge>;
}

export function DocumentsPage() {
  const { role, me } = useWorkspace();
  const canCreate = role === "admin" || role === "knowledge_manager";
  const hasMetadataView = role === "admin" || role === "auditor";
  const [view, setView] = useState<View>(role === "auditor" ? "metadata" : "readable");
  const [selected, setSelected] = useState<Doc | null>(null);
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const qc = useQueryClient();

  useEffect(() => setSelected(null), [view]);

  const path = view === "metadata" ? "/admin/documents" : "/documents";
  const list = useInfiniteQuery({
    queryKey: ["documents", view],
    initialPageParam: "",
    queryFn: ({ pageParam }) => api<Page<Doc>>(`${path}?limit=50${pageParam ? `&cursor=${pageParam}` : ""}`),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    // Keep checking while something is still being processed.
    refetchInterval: (q) =>
      q.state.data?.pages.some((p) => p.items.some((d) => d.ingest_status === "pending")) ? 3000 : false,
  });
  const docs = list.data?.pages.flatMap((p) => p.items) ?? [];

  const create = useMutation({
    mutationFn: () => {
      const form = new FormData();
      form.append("file", file as File);
      if (title.trim()) form.append("title", title.trim());
      return api<{ document_id: string }>("/documents/upload", { method: "POST", body: form });
    },
    onSuccess: () => {
      setTitle("");
      setFile(null);
      if (fileInput.current) fileInput.current.value = "";
      void qc.invalidateQueries({ queryKey: ["documents"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (file) create.mutate();
  };

  return (
    <>
      <PageHeader
        title="Documents"
        description={
          view === "metadata"
            ? "Titles, owners and dates for every document. Your role doesn't include reading document content."
            : "Documents you can read."
        }
        actions={
          hasMetadataView ? (
            <div className="segmented" role="group" aria-label="Document view">
              {role !== "auditor" ? (
                <button aria-pressed={view === "readable"} onClick={() => setView("readable")}>Shared with me</button>
              ) : null}
              <button aria-pressed={view === "metadata"} onClick={() => setView("metadata")}>All documents</button>
            </div>
          ) : null
        }
      />
      {canCreate ? (
        <form className="inline-form add-doc" onSubmit={submit}>
          <div className="field">
            <label htmlFor="doc-file">File (PDF, DOCX, Markdown or text, up to 20 MB)</label>
            <input
              id="doc-file"
              ref={fileInput}
              type="file"
              accept=".pdf,.docx,.md,.txt"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
          </div>
          <div className="field grow">
            <label htmlFor="doc-title">Title (optional, defaults to the file name)</label>
            <input id="doc-title" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} />
          </div>
          <Button variant="primary" type="submit" busy={create.isPending} disabled={!file}>
            <Upload size={14} aria-hidden="true" /> Upload
          </Button>
        </form>
      ) : null}
      {create.isError ? <Banner tone="danger">{errorText(create.error)}</Banner> : null}

      <div className={`doc-layout${selected ? " has-panel" : ""}`}>
        <section aria-label="Document list" className="doc-list">
          {list.isPending ? <SkeletonRows rows={6} cols={4} /> : list.isError ? (
            <ErrorState error={list.error} retry={() => void list.refetch()} />
          ) : docs.length === 0 ? (
            <EmptyState title={view === "metadata" ? "No documents in this workspace" : "Nothing shared with you yet"}>
              {view === "metadata"
                ? "Documents appear here once a knowledge manager adds them."
                : canCreate
                  ? "Upload a file above, or ask a colleague to share one with you."
                  : "When someone shares a document with you, it shows up here."}
            </EmptyState>
          ) : (
            <>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Title</th><th>Status</th><th>Owner</th><th>Added</th></tr></thead>
                  <tbody>
                    {docs.map((d) => (
                      <tr key={d.id} className={selected?.id === d.id ? "row-selected" : undefined}>
                        <td>
                          <button className="link-btn" aria-pressed={selected?.id === d.id} onClick={() => setSelected(d)}>{d.title}</button>
                        </td>
                        <td><StatusBadge doc={d} /></td>
                        <td className="muted">{d.owner_id === me.user_id ? "You" : d.owner_email}</td>
                        <td className="muted nowrap num">{formatDate(d.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {list.hasNextPage ? (
                <div className="more"><Button onClick={() => void list.fetchNextPage()} busy={list.isFetchingNextPage}>Load more</Button></div>
              ) : null}
            </>
          )}
        </section>
        {selected ? (
          <DocumentPanel
            key={`${view}:${selected.id}`}
            doc={selected}
            mode={view}
            onClose={() => setSelected(null)}
            onChanged={(next) => {
              void qc.invalidateQueries({ queryKey: ["documents"] });
              setSelected(next);
            }}
            onDeleted={() => {
              setSelected(null);
              void qc.invalidateQueries({ queryKey: ["documents"] });
            }}
          />
        ) : null}
      </div>
    </>
  );
}
