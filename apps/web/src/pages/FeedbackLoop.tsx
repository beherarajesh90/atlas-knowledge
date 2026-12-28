import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, apiBytes } from "../api/client";
import type { GapGroup, Report, TestCase } from "../api/types";
import { CaseDialog, type CaseSource } from "../components/CaseDialog";
import { Badge, Banner, Button, EmptyState, ErrorState, Loading, errorText } from "../components/ui";
import { saveBytes } from "../lib/save";

const day = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { dateStyle: "medium" });

/** The dialog and the note that it saved, shared by the two tabs that make cases. */
function useCaseMaking() {
  const [from, setFrom] = useState<CaseSource | null>(null);
  const [saved, setSaved] = useState(false);
  const make = (source: CaseSource) => { setSaved(false); setFrom(source); };
  const element = (
    <>
      {saved ? <Banner tone="success">Saved. It is listed under Test cases.</Banner> : null}
      {from ? <CaseDialog from={from} onClose={() => setFrom(null)} onSaved={() => setSaved(true)} /> : null}
    </>
  );
  return { make, element };
}

export function GapsTab() {
  const qc = useQueryClient();
  const cases = useCaseMaking();
  const q = useQuery({ queryKey: ["content-gaps"], queryFn: () => api<GapGroup[]>("/content-gaps") });
  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/content-gaps/${id}`, { method: "DELETE" }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["content-gaps"] }),
  });
  if (q.isPending) return <Loading label="Loading unanswered questions" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  return (
    <>
      <Banner>
        Questions that weren't answered for the person who asked. A document they couldn't read causes this as much as a
        missing one. Kept for 90 days, without a name.
      </Banner>
      {cases.element}
      {q.data.length === 0 ? (
        <EmptyState title="Nothing collected">An admin can turn on collecting unanswered questions in Settings.</EmptyState>
      ) : (
        <ul className="certified-list">
          {q.data.map((g) => (
            <li key={g.items[0]?.id} className="certified-entry">
              <div className="certified-head">
                <h3>{g.question}</h3>
                {g.items.length > 1 ? <Badge tone="accent">{g.items.length} similar questions</Badge> : null}
              </div>
              <ul className="plain-list">
                {g.items.map((i) => (
                  <li key={i.id} className="row">
                    <span>{i.question} <span className="muted small">{day(i.day)}</span></span>
                    <span className="row-tools">
                      <Button onClick={() => cases.make({ question: i.question, gapId: i.id })}>Make a test case</Button>
                      <button type="button" className="icon-btn" aria-label={`Delete: ${i.question}`} title="Delete" onClick={() => remove.mutate(i.id)}>
                        <Trash2 size={14} aria-hidden="true" />
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
      {remove.isError ? <Banner tone="danger">{errorText(remove.error)}</Banner> : null}
    </>
  );
}

export function ReportsTab() {
  const cases = useCaseMaking();
  const q = useQuery({ queryKey: ["feedback-reports"], queryFn: () => api<Report[]>("/feedback-reports") });
  if (q.isPending) return <Loading label="Loading shared reports" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  if (q.data.length === 0) {
    return <EmptyState title="Nothing shared yet">After a thumbs down, people can choose to share the question and answer.</EmptyState>;
  }
  return (
    <>
      <Banner>People chose to share these. No name is attached, and each goes if they take it back.</Banner>
      {cases.element}
      <ul className="certified-list">
        {q.data.map((r) => (
          <li key={r.id} className="certified-entry">
            <div className="certified-head">
              <h3>{r.question}</h3>
              <span className="muted small">{day(r.day)}</span>
            </div>
            {r.answer === null ? (
              <p className="muted">The answer rests on documents you can't read.</p>
            ) : (
              <p className="answer-text">{r.answer}</p>
            )}
            {r.sources.length ? (
              <details>
                <summary className="muted small">{r.sources.length} {r.sources.length === 1 ? "passage" : "passages"} behind it</summary>
                <ol className="certified-sources">
                  {r.sources.map((s) => (
                    <li key={s.n} value={s.n}>
                      {s.title}{s.cited ? " (cited)" : ""}
                      {s.passage ? <p className="small">{s.passage}</p> : <p className="muted small">The document has changed since, so this passage isn't shown.</p>}
                    </li>
                  ))}
                </ol>
              </details>
            ) : null}
            <div className="form-actions">
              <Button onClick={() => cases.make({
                question: r.question,
                reportId: r.id,
                documents: [...new Map(r.sources.filter((s) => s.cited).map((s) => [s.document_id, { id: s.document_id, title: s.title }])).values()],
                covered: r.sources.length > 0,
              })}>
                Make a test case
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

export function CasesTab() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["test-cases"], queryFn: () => api<TestCase[]>("/test-cases") });
  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/test-cases/${id}`, { method: "DELETE" }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["test-cases"] }),
  });
  const download = useMutation({
    mutationFn: async () => saveBytes(await apiBytes("/test-cases/export"), "cases.jsonl"),
  });
  if (q.isPending) return <Loading label="Loading test cases" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  if (q.data.length === 0) {
    return <EmptyState title="No test cases yet">Make one from a shared report or an unanswered question.</EmptyState>;
  }
  return (
    <>
      <div className="toolbar">
        <Button busy={download.isPending} onClick={() => download.mutate()}><Download size={14} aria-hidden="true" /> Export</Button>
      </div>
      <p className="muted small">
        Run them with <code>python -m atlas.evaluation.live_run --cases cases.jsonl --out results.jsonl --upload</code>.
        The exported file holds the questions, so treat it like the documents.
      </p>
      {download.isError ? <Banner tone="danger">{errorText(download.error)}</Banner> : null}
      <div className="table-wrap">
        <table>
          <thead><tr><th>Question</th><th>Expected</th><th>Must cite</th><th>Goes with its source</th><th /></tr></thead>
          <tbody>
            {q.data.map((c) => (
              <tr key={c.id}>
                <td>{c.question}</td>
                <td className="small">{c.should_abstain ? <Badge>Not answered</Badge> : c.expected}</td>
                <td className="small">{c.documents.map((d) => d.title).join(", ")}</td>
                <td className="small">{c.linked ? "Yes" : "No"}</td>
                <td>
                  <button type="button" className="icon-btn" aria-label={`Delete test case: ${c.question}`} title="Delete" onClick={() => remove.mutate(c.id)}>
                    <Trash2 size={14} aria-hidden="true" />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {remove.isError ? <Banner tone="danger">{errorText(remove.error)}</Banner> : null}
    </>
  );
}
