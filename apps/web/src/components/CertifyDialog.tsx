import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { CertifiedAnswer } from "../api/types";
import { Banner, Button, errorText } from "./ui";

interface Props {
  /** Certifying a saved answer, or changing a certified one. */
  from: { messageId: string; question: string; content: string; researched: boolean } | { existing: CertifiedAnswer };
  /** Titles of the documents the answer rests on: who gets it follows from them. */
  documents: string[];
  onClose: () => void;
  onSaved?: () => void;
}

const inDays = (days: number) => new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);

export function CertifyDialog({ from, documents, onClose, onSaved }: Props) {
  const qc = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const existing = "existing" in from ? from.existing : null;
  const [questions, setQuestions] = useState<string[]>(() => ("existing" in from ? from.existing.questions : [from.question]));
  const [content, setContent] = useState("existing" in from ? from.existing.content : from.content);
  const [reviewBy, setReviewBy] = useState(existing?.review_by ?? inDays(182));

  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);

  const wordings = questions.map((q) => q.trim()).filter(Boolean);
  const save = useMutation({
    mutationFn: () => {
      if ("existing" in from) {
        const old = from.existing;
        // Only what changed is sent: new text makes a new certified answer, a date does not.
        return api<CertifiedAnswer>(`/certified-answers/${old.id}`, {
          method: "PATCH",
          body: {
            questions: wordings,
            ...(content.trim() !== old.content ? { content: content.trim() } : {}),
            ...(reviewBy !== old.review_by ? { review_by: reviewBy } : {}),
          },
        });
      }
      return api<CertifiedAnswer>("/certified-answers", {
        method: "POST",
        body: { message_id: from.messageId, questions: wordings, content: content.trim(), review_by: reviewBy },
      });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["certified"] });
      onSaved?.();
      dialog.current?.close();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (wordings.length && content.trim() && reviewBy) save.mutate();
  };
  const set = (i: number, value: string) => setQuestions(questions.map((q, j) => (j === i ? value : q)));

  return (
    <dialog ref={dialog} className="dialog dialog-wide" aria-labelledby="certify-h" onClose={onClose}>
      <div className="panel-head">
        <h2 id="certify-h">{existing ? "Change a certified answer" : "Certify this answer"}</h2>
        <button type="button" className="icon-btn" onClick={() => dialog.current?.close()} aria-label="Close"><X size={16} aria-hidden="true" /></button>
      </div>
      <p className="muted small">
        Someone who asks one of these questions, in the same words, gets this answer marked as verified, without a model.
      </p>
      <form className="certify-form" onSubmit={submit}>
        {questions.map((q, i) => (
          <div className="field" key={i}>
            <label htmlFor={`wording-${i}`}>{i === 0 ? "Question" : `Also asked as (${i})`}</label>
            <div className="inline-form">
              <input id={`wording-${i}`} className="grow" value={q} onChange={(e) => set(i, e.target.value)} maxLength={2000} />
              {i > 0 ? (
                <button type="button" className="icon-btn" aria-label={`Remove wording ${i}`} onClick={() => setQuestions(questions.filter((_, j) => j !== i))}>
                  <X size={14} aria-hidden="true" />
                </button>
              ) : null}
            </div>
          </div>
        ))}
        {questions.length < 10 ? (
          <div>
            <Button variant="ghost" onClick={() => setQuestions([...questions, ""])}><Plus size={14} aria-hidden="true" /> Add another wording</Button>
          </div>
        ) : null}
        <div className="field">
          <label htmlFor="certified-text">Answer</label>
          <textarea id="certified-text" rows={6} value={content} onChange={(e) => setContent(e.target.value)} maxLength={8000} />
          <span className="muted small">Keep the numbers in square brackets: they point to the sources.</span>
        </div>
        <div className="field">
          <label htmlFor="certified-until">Review by</label>
          <input id="certified-until" type="date" value={reviewBy} min={inDays(1)} max={inDays(366)} onChange={(e) => setReviewBy(e.target.value)} required />
          <span className="muted small">It stops being served after this date, and also when a source changes.</span>
        </div>
        <div className="certify-who">
          <p className="small">People who can read all of these get it, and see whatever you typed above:</p>
          <ul>{documents.map((d, i) => <li key={i}>{d}</li>)}</ul>
          {"researched" in from && from.researched ? <p className="muted small">Research also read other documents. Those count too.</p> : null}
        </div>
        {save.isError ? <Banner tone="danger">{errorText(save.error)}</Banner> : null}
        <div className="form-actions">
          <Button variant="primary" type="submit" busy={save.isPending} disabled={!wordings.length || !content.trim()}>
            {existing ? "Save" : "Certify"}
          </Button>
          <Button onClick={() => dialog.current?.close()}>Cancel</Button>
        </div>
      </form>
    </dialog>
  );
}
