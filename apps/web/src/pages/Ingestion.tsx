import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { Job } from "../api/types";
import { Badge, EmptyState, ErrorState, PageHeader, PermissionDenied, SkeletonRows, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

const TONE = { queued: "neutral", running: "warning", succeeded: "success", failed: "danger" } as const;

export function IngestionPage() {
  const { role } = useWorkspace();
  const [status, setStatus] = useState("");
  const allowed = role === "admin" || role === "knowledge_manager";
  const jobs = useQuery({
    queryKey: ["jobs", status],
    enabled: allowed,
    queryFn: () => api<Job[]>(`/ingestion/jobs?limit=100${status ? `&status=${status}` : ""}`),
    refetchInterval: 5000,
  });
  if (!allowed) return <PermissionDenied what="the processing queue" />;
  const list = jobs.data ?? [];
  return (
    <>
      <PageHeader
        title="Processing"
        description={role === "admin" ? "Every upload in this workspace and how far it got." : "Your uploads and how far they got."}
      />
      <div className="toolbar">
        <div className="field">
          <label htmlFor="job-status">Status</label>
          <select id="job-status" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All</option>
            <option value="queued">Queued</option>
            <option value="running">Running</option>
            <option value="failed">Failed</option>
            <option value="succeeded">Done</option>
          </select>
        </div>
      </div>
      {jobs.isPending ? <SkeletonRows rows={6} cols={5} /> : jobs.isError ? (
        <ErrorState error={jobs.error} retry={() => void jobs.refetch()} />
      ) : list.length === 0 ? (
        <EmptyState title="No uploads yet">Uploaded files show up here while they are processed.</EmptyState>
      ) : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Document</th><th>File</th><th>Status</th><th>Tries</th><th>Started</th></tr></thead>
            <tbody>
              {list.map((j) => (
                <tr key={j.id}>
                  <td>{j.document_title}</td>
                  <td className="muted small">v{j.version_number} {j.filename}</td>
                  <td>
                    <Badge tone={TONE[j.status]}>{j.status === "succeeded" ? "done" : j.status}</Badge>
                    {j.error_message ? <div className="muted small">{j.error_message}</div> : null}
                  </td>
                  <td className="num">{j.attempt_count}</td>
                  <td className="muted nowrap num">{formatDate(j.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
