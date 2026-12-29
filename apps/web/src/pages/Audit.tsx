import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, apiBytes } from "../api/client";
import type { AuditEvent, Page } from "../api/types";
import { Badge, Banner, Button, EmptyState, ErrorState, PageHeader, PermissionDenied, SkeletonRows, errorText, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

const ACTIONS = [
  "workspace.create", "invitation.create", "invitation.accept", "invitation.revoke",
  "member.role_change", "member.remove", "group.create", "group.delete",
  "group.member_add", "group.member_remove", "document.create", "document.acl_change",
  "document.owner_reassign", "document.delete", "document.purge_request", "document.purge",
  "document.hold", "document.release", "document.malware_rejected", "audit.export", "access.denied",
];

type Grant = { principal_type: string; principal_id: string; permission: string };

function grantList(v: unknown, names: Map<string, string>): string {
  if (!Array.isArray(v)) return "";
  return (v as Grant[]).map((g) => `${g.permission} for ${g.principal_type === "workspace" ? "everyone" : (names.get(g.principal_id) ?? `${g.principal_type} ${g.principal_id.slice(0, 8)}`)}`).join(", ");
}

/** One plain line describing what an event changed, when its detail says so. */
function summarize(e: AuditEvent, names: Map<string, string>): string {
  const d = e.detail;
  if (e.action === "document.acl_change") {
    const added = grantList(d.added, names);
    const removed = grantList(d.removed, names);
    return [added && `Added ${added}`, removed && `Removed ${removed}`].filter(Boolean).join(". ");
  }
  if (e.action === "access.denied") return `${String(d.method ?? "")} ${String(d.route ?? "")}`.trim();
  return "";
}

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
  // Admins can resolve people to emails; auditors see short ids.
  const members = useQuery({
    queryKey: ["members"],
    enabled: role === "admin",
    queryFn: () => api<{ user_id: string; email: string }[]>("/members"),
  });
  const names = new Map((members.data ?? []).map((m) => [m.user_id, m.email]));
  // Fetched with the session's token and handed to the browser as a download: a plain link
  // could not send it.
  const download = useMutation({
    mutationFn: async () => {
      const bytes = await apiBytes(`/admin/audit-events.csv${action ? `?action=${action}` : ""}`);
      const url = URL.createObjectURL(new Blob([bytes], { type: "text/csv" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "atlas-audit.csv";
      link.click();
      URL.revokeObjectURL(url);
    },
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
        <Button busy={download.isPending} onClick={() => download.mutate()}>Download as CSV</Button>
      </div>
      {download.isError ? <Banner tone="danger">{errorText(download.error)}</Banner> : null}
      {q.isPending ? <SkeletonRows rows={8} cols={4} /> : q.isError ? (
        <ErrorState error={q.error} retry={() => void q.refetch()} />
      ) : events.length === 0 ? (
        <EmptyState title="No events match">Try another action, or come back after something changes.</EmptyState>
      ) : (
        <>
          <div className="table-wrap">
            <table>
              <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Outcome</th><th>Target</th><th>Reference</th></tr></thead>
              <tbody>
                {events.map((e) => (
                  <tr key={e.id}>
                    <td className="nowrap num">{formatDate(e.created_at)}</td>
                    <td className="small">{e.actor_email ?? <span className="muted">System</span>}</td>
                    <td><code>{e.action}</code>{summarize(e, names) ? <div className="muted small">{summarize(e, names)}</div> : null}</td>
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
