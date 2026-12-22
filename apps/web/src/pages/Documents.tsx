import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Doc, Page } from "../api/types";
import { Banner, Button, EmptyState, ErrorState, PageHeader, SkeletonRows, errorText, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";
import { DocumentPanel } from "./DocumentPanel";

type View = "readable" | "metadata";

export function DocumentsPage() {
  const { role, me } = useWorkspace();
  const canCreate = role === "admin" || role === "knowledge_manager";
  const hasMetadataView = role === "admin" || role === "auditor";
  const [view, setView] = useState<View>(role === "auditor" ? "metadata" : "readable");
  const [selected, setSelected] = useState<Doc | null>(null);
  const [title, setTitle] = useState("");
  const qc = useQueryClient();

  useEffect(() => setSelected(null), [view]);

  const path = view === "metadata" ? "/admin/documents" : "/documents";
  const list = useInfiniteQuery({
    queryKey: ["documents", view],
    initialPageParam: "",
    queryFn: ({ pageParam }) => api<Page<Doc>>(`${path}?limit=50${pageParam ? `&cursor=${pageParam}` : ""}`),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const docs = list.data?.pages.flatMap((p) => p.items) ?? [];

  const create = useMutation({
    mutationFn: () => api<Doc>("/documents", { method: "POST", body: { title } }),
    onSuccess: (d) => {
      setTitle("");
      void qc.invalidateQueries({ queryKey: ["documents"] });
      if (view === "readable") setSelected(d);
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (title.trim()) create.mutate();
  };

  return (
    <>
      <PageHeader
        title="Documents"
        description={
          view === "metadata"
            ? "Titles, owners and dates for every document. Your role doesn't include reading document content or who it's shared with."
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
      <Banner tone="info">
        Upload and search aren't built yet. Adding a document registers a record so you can set up and test who can read it.
      </Banner>

      {canCreate ? (
        <form className="inline-form add-doc" onSubmit={submit}>
          <div className="field grow">
            <label htmlFor="doc-title">New document title</label>
            <input id="doc-title" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} />
          </div>
          <Button variant="primary" type="submit" busy={create.isPending} disabled={!title.trim()}>
            <Plus size={14} aria-hidden="true" /> Add document
          </Button>
        </form>
      ) : null}
      {create.isError ? <Banner tone="danger">{errorText(create.error)}</Banner> : null}

      <div className={`doc-layout${selected ? " has-panel" : ""}`}>
        <section aria-label="Document list" className="doc-list">
          {list.isPending ? <SkeletonRows rows={6} cols={3} /> : list.isError ? (
            <ErrorState error={list.error} retry={() => void list.refetch()} />
          ) : docs.length === 0 ? (
            <EmptyState title={view === "metadata" ? "No documents in this workspace" : "Nothing shared with you yet"}>
              {view === "metadata"
                ? "Documents appear here once a knowledge manager adds them."
                : canCreate
                  ? "Add a document above, or ask a colleague to share one with you."
                  : "When someone shares a document with you, it shows up here."}
            </EmptyState>
          ) : (
            <>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Title</th><th>Owner</th><th>Added</th></tr></thead>
                  <tbody>
                    {docs.map((d) => (
                      <tr key={d.id} className={selected?.id === d.id ? "row-selected" : undefined}>
                        <td>
                          <button className="link-btn" aria-pressed={selected?.id === d.id} onClick={() => setSelected(d)}>{d.title}</button>
                        </td>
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
