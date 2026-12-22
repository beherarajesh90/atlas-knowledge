import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { AuditEvent, Page } from "../api/types";
import { Badge, Button, EmptyState, ErrorState, PageHeader, PermissionDenied, SkeletonRows, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

const ACTIONS = [
  "workspace.create", "invitation.create", "invitation.accept", "invitation.revoke",
  "member.role_change", "member.remove", "group.create", "group.delete",
  "group.member_add", "group.member_remove", "document.create", "document.acl_change",
  "document.owner_reassign", "document.delete",
];

export function AuditPage() {
  const { role } = useWorkspace();
  const [action, setAction] = useState("");
  const allowed = role === "admin" || role === "auditor";
  const q = useInfiniteQuery({
    queryKey: ["audit", action],
    enabled: allowed,
    initialPageParam: "",
    queryFn: ({ pageParam }) =>
      api<Page<AuditEvent>>(`/admin/audit-events?limit=50${action ? `&action=${action}` : ""}${pageParam ? `&cursor=${pageParam}` : ""}`),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  if (!allowed) return <PermissionDenied what="the audit log" />;
  const events = q.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <>
      <PageHeader title="Audit log" description="Who changed what, newest first. The log is append-only: entries can't be edited or deleted." />
      <div className="toolbar">
        <div className="field">
          <label htmlFor="audit-action">Action</label>
          <select id="audit-action" value={action} onChange={(e) => setAction(e.target.value)}>
            <option value="">All actions</option>
            {ACTIONS.map((a) => <option key={a} value={a}>{a}</option>)}
          </select>
        </div>
      </div>
      {q.isPending ? <SkeletonRows rows={8} cols={4} /> : q.isError ? (
        <ErrorState error={q.error} retry={() => void q.refetch()} />
      ) : events.length === 0 ? (
        <EmptyState title="No events match">Try another action, or come back after something changes.</EmptyState>
      ) : (
        <>
          <div className="table-wrap">
            <table>
              <thead><tr><th>When</th><th>Action</th><th>Outcome</th><th>Target</th><th>Reference</th></tr></thead>
              <tbody>
                {events.map((e) => (
                  <tr key={e.id}>
                    <td className="nowrap num">{formatDate(e.created_at)}</td>
                    <td><code>{e.action}</code></td>
                    <td><Badge tone={e.outcome === "success" ? "success" : e.outcome === "denied" ? "warning" : "danger"}>{e.outcome}</Badge></td>
                    <td className="muted small">{e.resource_type}{e.resource_id ? ` ${e.resource_id.slice(0, 8)}` : ""}</td>
                    <td className="muted small"><code>{e.correlation_id?.slice(0, 8) ?? ""}</code></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {q.hasNextPage ? (
            <div className="more"><Button onClick={() => void q.fetchNextPage()} busy={q.isFetchingNextPage}>Load older events</Button></div>
          ) : null}
        </>
      )}
    </>
  );
}
