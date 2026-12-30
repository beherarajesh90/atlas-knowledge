import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { Source, Sources } from "../api/types";
import { Badge, Banner, Button, EmptyState, ErrorState, PageHeader, PermissionDenied, SkeletonRows, errorText, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

const STATUS: Record<Source["status"], { label: string; tone: "neutral" | "success" | "warning" | "danger" }> = {
  new: { label: "Not run yet", tone: "neutral" },
  ok: { label: "Up to date", tone: "success" },
  paused: { label: "Waiting for you", tone: "warning" },
  error: { label: "Can't be read", tone: "danger" },
  off: { label: "Not configured", tone: "neutral" },
};

const KIND: Record<string, string> = { folder: "Folder", slack_export: "Slack export", slack: "Slack" };

export function SourcesPage() {
  const { role } = useWorkspace();
  const sources = useQuery({ queryKey: ["sources"], queryFn: () => api<Sources>("/admin/connectors"), enabled: role === "admin", refetchInterval: 5000 });
  if (role !== "admin") return <PermissionDenied what="sources" />;
  return (
    <>
      <PageHeader title="Sources" description="Folders and Slack channels Atlas keeps itself in step with. Who can read a synced document is decided by the source." />
      {sources.isPending ? <SkeletonRows rows={2} cols={3} /> : sources.isError ? (
        <ErrorState error={sources.error} retry={() => void sources.refetch()} />
      ) : (
        <>
          {sources.data.sources.length === 0 ? (
            <EmptyState title="No sources yet">The server's operator adds them. This workspace's id is {sources.data.workspace_id}.</EmptyState>
          ) : (
            sources.data.sources.map((s) => <SourcePanel key={s.id} source={s} />)
          )}
          <p className="muted small">Workspace id: <code>{sources.data.workspace_id}</code></p>
        </>
      )}
    </>
  );
}

function SourcePanel({ source }: { source: Source }) {
  const qc = useQueryClient();
  // The digest of what was shown when they asked to confirm, so that only that is confirmed.
  const [confirming, setConfirming] = useState<string | null>(null);
  const act = useMutation({
    mutationFn: (digest: string | null) => api<void>(`/admin/connectors/${source.id}/${digest ? "confirm-removals" : "sync"}`, { method: "POST", body: digest ? { digest } : undefined }),
    onSettled: () => { setConfirming(null); void qc.invalidateQueries({ queryKey: ["sources"] }); },
  });
  const status = STATUS[source.status];
  return (
    <section className="panel" aria-label={`Source ${source.name}`}>
      <h2>{source.name} <Badge tone={status.tone}>{status.label}</Badge></h2>
      <p className="muted small">
        {KIND[source.kind] ?? source.kind}. {source.documents} {source.documents === 1 ? "document" : "documents"}
        {source.last_run_at ? `, last checked ${formatDate(source.last_run_at)}` : ""}
      </p>
      {source.message ? <Banner tone={source.status === "ok" ? "success" : "warning"}>{source.message}</Banner> : null}
      {source.problems.length > 0 ? (
        <>
          <h3>Left out</h3>
          <ul className="plain-list">
            {source.problems.map((p) => <li key={p.item} className="row"><span>{p.item}</span><span className="muted small">{p.problem}</span></li>)}
          </ul>
        </>
      ) : null}
      <div className="inline-form">
        <Button busy={act.isPending} disabled={source.status === "off"} onClick={() => act.mutate(null)}>Check now</Button>
        {source.status === "paused" ? (
          confirming ? (
            <span className="confirm">
              Delete the {source.pending_removals} that are gone?
              <Button variant="danger" busy={act.isPending} onClick={() => act.mutate(confirming)}>Delete</Button>
              <Button variant="ghost" onClick={() => setConfirming(null)}>Cancel</Button>
            </span>
          ) : <Button onClick={() => setConfirming(source.pending_digest)}>Confirm removals</Button>
        ) : null}
      </div>
      {act.isError ? <Banner tone="danger">{errorText(act.error)}</Banner> : null}
    </section>
  );
}
