import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Doc, TestCase } from "../api/types";
import { Banner, Button, ErrorState, Loading, errorText } from "./ui";

export interface CaseSource {
  question: string;
  reportId?: string;
  gapId?: string;
  /** Documents its answer cited, ticked to start with. */
  documents?: { id: string; title: string }[];
  /** It comes from a report whose documents you can read, which already protect the case. */
  covered?: boolean;
}

export function CaseDialog({ from, onClose, onSaved }: { from: CaseSource; onClose: () => void; onSaved: () => void }) {
  const qc = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [question, setQuestion] = useState(from.question);
  const [abstain, setAbstain] = useState(false);
  const [expected, setExpected] = useState("");
  // Kept with their titles, so a ticked document is listed whatever the search shows.
  const [picked, setPicked] = useState(from.documents ?? []);
  const [find, setFind] = useState("");
  const wanted = find.trim();
  const docs = useQuery({
    queryKey: ["documents", "for-cases", wanted],
    queryFn: () => api<{ items: Doc[] }>(`/documents?limit=100${wanted ? `&q=${encodeURIComponent(wanted)}` : ""}`),
  });

  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);

  const save = useMutation({
    mutationFn: () =>
      api<TestCase>("/test-cases", {
        method: "POST",
        body: {
          question: question.trim(),
          should_abstain: abstain,
          ...(abstain ? {} : { expected: expected.trim(), document_ids: picked.map((d) => d.id) }),
          ...(from.reportId ? { report_id: from.reportId } : {}),
          ...(from.gapId ? { gap_id: from.gapId } : {}),
        },
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["test-cases"] });
      onSaved();
      dialog.current?.close();
    },
  });
  const ready = question.trim() && (abstain || (expected.trim() && (from.covered || picked.length > 0)));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready) save.mutate();
  };
  const ticked = new Set(picked.map((d) => d.id));
  const others = (docs.data?.items ?? []).filter((d) => !ticked.has(d.id));
  const shown = [...picked, ...others];

  return (
    <dialog ref={dialog} className="dialog dialog-wide" aria-labelledby="case-h" onClose={onClose}>
      <div className="panel-head">
        <h2 id="case-h">Make a test case</h2>
        <button type="button" className="icon-btn" onClick={() => dialog.current?.close()} aria-label="Close"><X size={16} aria-hidden="true" /></button>
      </div>
      <p className="muted small">
        A test case is kept until you delete it, or until a document it cites is deleted. If you keep the question exactly
        as it was asked, the case also goes when the report or question it came from goes. Reword it to keep it.
      </p>
      <form className="certify-form" onSubmit={submit}>
        <div className="field">
          <label htmlFor="case-question">Question</label>
          <textarea id="case-question" rows={2} value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={2000} />
        </div>
        <fieldset className="choices">
          <legend>What should happen</legend>
          <label className="check"><input type="radio" name="kind" checked={!abstain} onChange={() => setAbstain(false)} /> It should be answered</label>
          <label className="check"><input type="radio" name="kind" checked={abstain} onChange={() => setAbstain(true)} /> Atlas should say it couldn't find it</label>
        </fieldset>
        {abstain ? null : (
          <>
            <div className="field">
              <label htmlFor="case-expected">The answer must contain</label>
              <input id="case-expected" value={expected} onChange={(e) => setExpected(e.target.value)} maxLength={500} />
              <span className="muted small">A short phrase or figure. Separate accepted alternatives with |.</span>
            </div>
            <fieldset className="choices">
              <legend>Documents the answer must cite</legend>
              <p className="muted small">
                Only people who can read them see this case.{from.covered ? " The documents behind the shared answer count too, ticked or not." : " Tick at least one."}
              </p>
              <input aria-label="Find a document" placeholder="Find a document by title" value={find} maxLength={200} onChange={(e) => setFind(e.target.value)} />
              {docs.isError ? <ErrorState error={docs.error} /> : (
                <div className="choice-list">
                  {shown.map((d) => (
                    <label key={d.id} className="check">
                      <input type="checkbox" checked={ticked.has(d.id)} onChange={(e) => setPicked(e.target.checked ? [...picked, { id: d.id, title: d.title }] : picked.filter((p) => p.id !== d.id))} /> {d.title}
                    </label>
                  ))}
                  {docs.isPending ? <Loading label="Loading documents" /> : shown.length === 0 ? <p className="muted small">No document you can read matches.</p> : null}
                </div>
              )}
            </fieldset>
          </>
        )}
        {save.isError ? <Banner tone="danger">{errorText(save.error)}</Banner> : null}
        <div className="form-actions">
          <Button variant="primary" type="submit" busy={save.isPending} disabled={!ready}>Save test case</Button>
          <Button onClick={() => dialog.current?.close()}>Cancel</Button>
        </div>
      </form>
    </dialog>
  );
}
