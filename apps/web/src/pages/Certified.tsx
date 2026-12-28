import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { CertifiedAnswer } from "../api/types";
import { CertifyDialog } from "../components/CertifyDialog";
import { Badge, Banner, Button, EmptyState, ErrorState, PageHeader, PermissionDenied, SkeletonRows, errorText, formatDate } from "../components/ui";
import { REVIEW_REASON } from "../lib/certified";
import { useWorkspace } from "../workspace/WorkspaceContext";

function Entry({ answer, onEdit }: { answer: CertifiedAnswer; onEdit: () => void }) {
  const qc = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const withdraw = useMutation({
    mutationFn: () => api<void>(`/certified-answers/${answer.id}`, { method: "DELETE" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["certified"] }),
  });
  const live = answer.needs_review.length === 0;
  return (
    <li className="certified-entry">
      <div className="certified-head">
        <h2>{answer.questions[0]}</h2>
        {live ? <Badge tone="success">Live</Badge> : <Badge tone="warning">Needs review</Badge>}
      </div>
      {live ? null : (
        <ul className="certified-reasons">
          {answer.needs_review.map((r) => <li key={r}>{REVIEW_REASON[r]}</li>)}
        </ul>
      )}
      {answer.questions.length > 1 ? <p className="muted small">Also asked as: {answer.questions.slice(1).join(" · ")}</p> : null}
      <p className="answer-text">{answer.content}</p>
      <ol className="certified-sources">
        {answer.sources.map((s) => <li key={s.n} value={s.n}>{s.title}{s.cited ? "" : " (read, not cited)"}</li>)}
      </ol>
      <p className="muted small">
        Certified{answer.by ? ` by ${answer.by}` : ""} on {formatDate(answer.at)}. Review by {new Date(`${answer.review_by}T00:00:00`).toLocaleDateString(undefined, { dateStyle: "medium" })}.
      </p>
      <div className="form-actions">
        <Button onClick={onEdit}>Change</Button>
        {confirming ? (
          <>
            <Button variant="danger" busy={withdraw.isPending} onClick={() => withdraw.mutate()}>Withdraw it</Button>
            <Button variant="ghost" onClick={() => setConfirming(false)}>Keep</Button>
          </>
        ) : (
          <Button variant="ghost" onClick={() => setConfirming(true)}>Withdraw</Button>
        )}
      </div>
      {withdraw.isError ? <Banner tone="danger">{errorText(withdraw.error)}</Banner> : null}
    </li>
  );
}

export function CertifiedPage() {
  const { role, current } = useWorkspace();
  const allowed = role === "admin" || role === "knowledge_manager";
  const list = useQuery({
    queryKey: ["certified", current.tenant_id],
    queryFn: () => api<CertifiedAnswer[]>("/certified-answers"),
    enabled: allowed,
  });
  const [editing, setEditing] = useState<CertifiedAnswer | null>(null);
  if (!allowed) return <PermissionDenied what="certified answers" />;
  return (
    <>
      <PageHeader
        title="Certified answers"
        description="Answers a curator has checked. You see the ones whose documents you can all read."
      />
      {list.isPending ? <SkeletonRows rows={3} cols={2} /> : list.isError ? (
        <ErrorState error={list.error} retry={() => void list.refetch()} />
      ) : list.data.length === 0 ? (
        <EmptyState title="Nothing certified yet">
          Ask a question, check the answer against its sources, then choose Certify under it.
        </EmptyState>
      ) : (
        <ul className="certified-list">
          {list.data.map((a) => <Entry key={a.id} answer={a} onEdit={() => setEditing(a)} />)}
        </ul>
      )}
      {editing ? (
        <CertifyDialog from={{ existing: editing }} documents={[...new Set(editing.sources.map((s) => s.title))]} onClose={() => setEditing(null)} />
      ) : null}
    </>
  );
}
