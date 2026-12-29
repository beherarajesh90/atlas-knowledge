import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { Deletions } from "../api/types";
import { Badge, Banner, Button, EmptyState, ErrorState, PageHeader, PermissionDenied, SkeletonRows, errorText, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

export function DeletionsPage() {
  const { role } = useWorkspace();
  const qc = useQueryClient();
  const allowed = role === "admin" || role === "auditor";
  const [confirm, setConfirm] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["deletions"],
    enabled: allowed,
    queryFn: () => api<Deletions>("/admin/deletions"),
    // A purge happens in the background, moments after it is asked for.
    refetchInterval: (query) => (query.state.data?.waiting.some((d) => !d.purge_from && !d.held) ? 3000 : false),
  });
  const purge = useMutation({
    mutationFn: (id: string) => api<void>(`/documents/${id}/purge`, { method: "POST" }),
    onSettled: () => {
      setConfirm(null);
      void qc.invalidateQueries({ queryKey: ["deletions"] });
    },
  });
  const hold = useMutation({
    mutationFn: ({ id, held }: { id: string; held: boolean }) => api<void>(`/documents/${id}/hold`, { method: "PUT", body: { held } }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["deletions"] }),
  });
  if (!allowed) return <PermissionDenied what="deleted documents" />;
  return (
    <>
      <PageHeader
        title="Deletion"
        description="A deleted document stops being found at once. Its files and text are removed for good after the waiting time set in Settings."
      />
      {q.isPending ? <SkeletonRows rows={4} cols={4} /> : q.isError ? (
        <ErrorState error={q.error} retry={() => void q.refetch()} />
      ) : (
        <>
          <h2>Waiting to be purged</h2>
          {purge.isError ? <Banner tone="danger">{errorText(purge.error)}</Banner> : null}
          {hold.isError ? <Banner tone="danger">{errorText(hold.error)}</Banner> : null}
          {q.data.waiting.length === 0 ? <EmptyState title="Nothing is waiting">No deleted document still has its text.</EmptyState> : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Document</th><th>Deleted</th><th>Purged from</th><th><span className="sr-only">Actions</span></th></tr></thead>
                <tbody>
                  {q.data.waiting.map((d) => (
                    <tr key={d.id}>
                      <td>{d.title}</td>
                      <td className="nowrap num">{d.deleted_at ? formatDate(d.deleted_at) : ""}</td>
                      <td className="nowrap num">
                        {d.held ? <Badge tone="warning">On legal hold</Badge> : d.purge_from ? formatDate(d.purge_from) : "Now"}
                      </td>
                      <td>
                        {role === "admin" && !d.held && d.purge_from ? (
                          confirm === d.id ? (
                            <span className="confirm">
                              This can't be undone.
                              <Button variant="danger" busy={purge.isPending} onClick={() => purge.mutate(d.id)}>Purge {d.title}</Button>
                              <Button variant="ghost" onClick={() => setConfirm(null)}>Cancel</Button>
                            </span>
                          ) : (
                            <Button variant="ghost" aria-label={`Purge now: ${d.title}`} onClick={() => setConfirm(d.id)}>Purge now</Button>
                          )
                        ) : null}
                        {role === "admin" ? (
                          <Button
                            variant="ghost"
                            aria-label={`${d.own_hold ? "Lift the legal hold" : "Put on legal hold"}: ${d.title}`}
                            onClick={() => hold.mutate({ id: d.id, held: !d.own_hold })}
                          >
                            {d.own_hold ? "Lift hold" : "Hold"}
                          </Button>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {q.data.more_waiting ? <p className="muted small">Only the 200 deleted longest ago are listed.</p> : null}
          <h2>Purged</h2>
          {q.data.records.length === 0 ? <EmptyState title="Nothing has been purged yet">Records appear here after the first purge.</EmptyState> : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Document</th><th>Deleted</th><th>Purged</th><th>Check</th></tr></thead>
                <tbody>
                  {q.data.records.map((r) => (
                    <tr key={r.document_id}>
                      <td><code>{r.document_id.slice(0, 8)}</code></td>
                      <td className="nowrap num">{r.deleted_at ? formatDate(r.deleted_at) : ""}</td>
                      <td className="nowrap num">{formatDate(r.tried_at)}</td>
                      <td>
                        {r.checked ? <Badge tone="success">Nothing found</Badge> : (
                          <><Badge tone="danger">Failed, will retry</Badge> <span className="muted small">{r.problem} (tries: {r.attempts})</span></>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="muted small">
            A purge leaves backups as they are until they expire, and keeps what people wrote themselves: their questions, comments and
            conversation names. Those go with retention.
          </p>
        </>
      )}
    </>
  );
}
