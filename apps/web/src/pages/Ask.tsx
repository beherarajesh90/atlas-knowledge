import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { BadgeCheck, History as HistoryIcon, MessageSquarePlus, Pencil, Send, Square, ThumbsDown, ThumbsUp, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client";
import { streamAnswer } from "../api/stream";
import type { AnswerSource, ChatMessage, ConversationDetail, ConversationPage, FeedbackReason, ResearchStep } from "../api/types";
import { Badge, Banner, Button, ErrorState, Loading, PageHeader, PermissionDenied, errorText, formatDate } from "../components/ui";
import { CertifyDialog } from "../components/CertifyDialog";
import { ScopePicker, refusedChoice } from "../components/ScopePicker";
import { positionLabel } from "../lib/formats";
import { describeStep } from "../lib/trace";
import { ALL, describeScope, fromLabels, isBlocked, toLabels, toRequest, type ScopeChoice, type ScopeLabels } from "../lib/scope";
import { Viewer } from "../viewer/Viewer";
import { useViewer, type ViewerTarget } from "../viewer/useViewer";
import { useWorkspace } from "../workspace/WorkspaceContext";

/** What is shown while an answer is still being written. */
interface Live {
  question: string;
  sources: AnswerSource[];
  text: string;
  phase: "searching" | "researching" | "writing";
  steps: ResearchStep[];
  scope: ScopeLabels | null;
}

/** A problem that stopped the answer. The server also keeps a short failed message in the
 * conversation, so this adds the useful detail and a way to try again. */
interface Notice {
  question: string;
  code: string;
  message: string;
}

const MODEL_HELP: Record<string, string> = {
  llm_unavailable: "The language model is not reachable. If you run Atlas on your own machine, check that Ollama is running.",
  llm_timeout: "The language model took too long to answer. Try again in a moment.",
  connection_lost: "The connection closed before the answer finished. Try again.",
};

/** The viewer target for a source. Cited sources can be stepped through together. */
/** While an answer streams, the sources it has cited are the ones numbered in its text. */
const citedSoFar = (live: { text: string; sources: AnswerSource[] }) =>
  live.sources.map((s) => ({ ...s, cited: live.text.includes(`[${s.n}]`) }));

function targetFor(s: AnswerSource, sources: AnswerSource[]): ViewerTarget {
  const item = (x: AnswerSource) => ({ chunkId: x.chunk_id, documentId: x.document_id, title: x.title, n: x.n });
  const cited = sources.filter((x) => x.cited);
  return { ...item(s), group: cited.some((x) => x.chunk_id === s.chunk_id) ? cited.map(item) : undefined };
}

/** Plain text with [n] markers turned into buttons for sources that exist. Nothing here is
 * parsed as HTML or markdown, so a document cannot inject links or images into an answer. */
function AnswerText({ text, sources, onPick }: { text: string; sources: AnswerSource[]; onPick: (s: AnswerSource) => void }) {
  const parts = text.split(/(\[\d{1,3}\])/g);
  const out: ReactNode[] = parts.map((part, i) => {
    const m = /^\[(\d{1,3})\]$/.exec(part);
    const source = m ? sources.find((s) => s.n === Number(m[1])) : undefined;
    if (!source) return part;
    return (
      <button
        key={i}
        type="button"
        className="cite"
        onClick={() => onPick(source)}
        aria-label={`Source ${source.n}: ${source.title}`}
        title={source.title}
      >
        {source.n}
      </button>
    );
  });
  return <p className="answer-text">{out}</p>;
}

function SourceRow({ s, selected, onPick }: { s: AnswerSource; selected: boolean; onPick: (s: AnswerSource) => void }) {
  return (
    <li>
      <button type="button" className={`source-row${selected ? " selected" : ""}`} aria-pressed={selected} onClick={() => onPick(s)}>
        <span className="cite static" aria-hidden="true">{s.n}</span>
        <span className="source-title">{s.title}</span>
        <span className="muted small">{[s.section, positionLabel(s.locator ?? "page", s.page)].filter(Boolean).join(" · ")}</span>
        {s.text === null ? <Badge tone="warning" title="The passage cited here is no longer in the document.">Has changed</Badge> : null}
        {s.review_overdue ? <Badge tone="warning">Review overdue</Badge> : null}
      </button>
    </li>
  );
}

function Sources({ sources, selected, onPick }: { sources: AnswerSource[]; selected: string | null; onPick: (s: AnswerSource) => void }) {
  const cited = sources.filter((s) => s.cited);
  const rest = sources.filter((s) => !s.cited);
  if (sources.length === 0) return null;
  return (
    <div className="sources">
      {cited.length > 0 ? (
        <>
          <p className="sources-label">Sources</p>
          <ul className="source-list">
            {cited.map((s) => <SourceRow key={s.chunk_id} s={s} selected={selected === s.chunk_id} onPick={onPick} />)}
          </ul>
        </>
      ) : null}
      {rest.length > 0 ? (
        <details>
          <summary className="muted small">{rest.length} other {rest.length === 1 ? "passage" : "passages"} considered</summary>
          <ul className="source-list">
            {rest.map((s) => <SourceRow key={s.chunk_id} s={s} selected={selected === s.chunk_id} onPick={onPick} />)}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function Steps({ steps }: { steps: ResearchStep[] }) {
  return (
    <ol className="trace-list">
      {steps.map((s, i) => <li key={i}>{describeStep(s)}</li>)}
    </ol>
  );
}

/** How a researched answer was put together, under the answer. */
function Trace({ steps }: { steps: ResearchStep[] }) {
  return (
    <details className="trace">
      <summary className="muted small">Researched in {steps.length} {steps.length === 1 ? "step" : "steps"}</summary>
      <Steps steps={steps} />
    </details>
  );
}

interface AnswerProps {
  m: ChatMessage;
  selected: string | null;
  onPick: (s: AnswerSource) => void;
  /** Offered on the latest answer when a limited question found nothing. */
  onWiden?: () => void;
  /** Offered on the latest answer when it was a certified one. */
  onAskModel?: () => void;
}

/** Who checked a certified answer, or that it no longer holds. */
function Verified({ certified, onAskModel }: { certified: NonNullable<ChatMessage["certified"]>; onAskModel?: () => void }) {
  if (!certified.current) {
    return <p className="muted small verified-gone">This was a verified answer. It has since been withdrawn or needs review.</p>;
  }
  const on = certified.at ? ` on ${new Date(certified.at).toLocaleDateString(undefined, { dateStyle: "medium" })}` : "";
  return (
    <div className="verified">
      <span className="verified-mark">
        <BadgeCheck size={15} aria-hidden="true" /> Verified{certified.by ? ` by ${certified.by}` : ""}{on}
      </span>
      {onAskModel ? <Button variant="ghost" onClick={onAskModel}>Ask the model instead</Button> : null}
    </div>
  );
}

function AssistantMessage({ m, selected, onPick, onWiden, onAskModel }: AnswerProps) {
  if (m.withheld) {
    return <p className="answer-note">{m.content}</p>;
  }
  if (m.status === "abstained") {
    return (
      <div className="answer-note">
        <p>{m.content}</p>
        <p className="muted small">Atlas answers only from documents you are allowed to read.</p>
        {onWiden ? <div><Button onClick={onWiden}>Ask all documents</Button></div> : null}
      </div>
    );
  }
  if (m.status === "failed") return <Banner tone="danger">{m.content}</Banner>;
  if (m.status === "cancelled") return <p className="answer-note muted">{m.content}</p>;
  return (
    <>
      {m.status === "ungrounded" ? (
        <Banner tone="warning">
          This answer has no citations, so it cannot be checked against a document. Treat it with care.
        </Banner>
      ) : null}
      {m.certified ? <Verified certified={m.certified} onAskModel={onAskModel} /> : null}
      <AnswerText text={m.content} sources={m.sources} onPick={onPick} />
      <Sources sources={m.sources} selected={selected} onPick={onPick} />
    </>
  );
}

const REASONS: { value: FeedbackReason; label: string }[] = [
  { value: "wrong", label: "The answer is wrong" },
  { value: "incomplete", label: "It leaves something out" },
  { value: "wrong_source", label: "It cites the wrong document" },
  { value: "unclear", label: "It is hard to follow" },
  { value: "other", label: "Something else" },
];

/** Thumbs up or down on an answer. Only the rating, reason and note leave the chat. */
function Feedback({ m, conversationId }: { m: ChatMessage; conversationId: string }) {
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState<FeedbackReason>("wrong");
  const [note, setNote] = useState("");
  const [share, setShare] = useState(false);
  const [unshared, setUnshared] = useState(false);
  const save = useMutation({
    mutationFn: (body: { rating: 1 | -1; reason?: FeedbackReason; comment?: string; share?: boolean }) =>
      api<{ shared: boolean } | undefined>(`/messages/${m.id}/feedback`, { method: "PUT", body }),
    onSuccess: (data) => {
      setAsking(false);
      setShare(false);
      setUnshared(data?.shared === false);
      void qc.invalidateQueries({ queryKey: ["conversation", conversationId] });
    },
  });
  const clear = useMutation({
    mutationFn: () => api<void>(`/messages/${m.id}/feedback`, { method: "DELETE" }),
    onSuccess: () => {
      setShare(false);
      setUnshared(false);
      void qc.invalidateQueries({ queryKey: ["conversation", conversationId] });
    },
  });
  const rated = m.feedback;
  // The answer is hidden now, but a copy shared earlier must still be possible to take back.
  if (m.withheld) {
    return rated ? (
      <div className="feedback">
        <Button variant="ghost" busy={clear.isPending} onClick={() => clear.mutate()}>Take back my rating</Button>
        {clear.isError ? <Banner tone="danger">{errorText(clear.error)}</Banner> : null}
      </div>
    ) : null;
  }
  return (
    <div className="feedback">
      <div className="feedback-row" role="group" aria-label="Rate this answer">
        <button
          className="icon-btn"
          aria-pressed={rated === 1}
          aria-label="Good answer"
          title="Good answer"
          disabled={save.isPending || clear.isPending}
          onClick={() => (rated === 1 ? clear.mutate() : save.mutate({ rating: 1 }))}
        >
          <ThumbsUp size={15} aria-hidden="true" />
        </button>
        <button
          className="icon-btn"
          aria-pressed={rated === -1}
          aria-label="Poor answer"
          title="Poor answer"
          disabled={save.isPending || clear.isPending}
          onClick={() => {
            if (rated === -1) return clear.mutate();
            setShare(false); // unticked every time the form opens
            setAsking((v) => !v);
          }}
        >
          <ThumbsDown size={15} aria-hidden="true" />
        </button>
        {rated ? (
          <span className="muted small">
            {unshared
              ? "Your rating is saved, but nothing was shared: a document behind this answer has just changed."
              : "Thanks, your rating is saved."}
          </span>
        ) : null}
      </div>
      {asking ? (
        <form
          className="feedback-form"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate({ rating: -1, reason, comment: note.trim() || undefined, share });
          }}
        >
          <div className="field">
            <label htmlFor={`why-${m.id}`}>What went wrong?</label>
            <select id={`why-${m.id}`} value={reason} onChange={(e) => setReason(e.target.value as FeedbackReason)}>
              {REASONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor={`note-${m.id}`}>Note (optional)</label>
            <textarea id={`note-${m.id}`} rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
          </div>
          <label className="check">
            <input type="checkbox" checked={share} onChange={(e) => setShare(e.target.checked)} />{" "}
            Share this question and answer with the curators so they can fix it
          </label>
          <p className="muted small">
            Workspace admins and knowledge managers see the rating, the reason and this note.{" "}
            {share
              ? "They also get a copy of the question, the answer and the passages behind it, without your name. The wording may identify you, and copies a curator exports can't be recalled. Removing your rating takes the copy back."
              : "They do not see your question or the answer, so describe the problem in general terms."}
          </p>
          {save.isError ? <Banner tone="danger">{errorText(save.error)}</Banner> : null}
          <div className="form-actions">
            <Button variant="primary" type="submit" busy={save.isPending}>Send</Button>
            <Button onClick={() => setAsking(false)}>Cancel</Button>
          </div>
        </form>
      ) : null}
    </div>
  );
}

function History({ activeId, onNew }: { activeId: string | undefined; onNew: () => void }) {
  const { current } = useWorkspace();
  const nav = useNavigate();
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["conversations", current.tenant_id], queryFn: () => api<ConversationPage>("/conversations?limit=30") });
  const [confirming, setConfirming] = useState<string | null>(null);
  const del = useMutation({
    mutationFn: (id: string) => api<void>(`/conversations/${id}`, { method: "DELETE" }),
    onSuccess: async (_d, id) => {
      setConfirming(null);
      await qc.invalidateQueries({ queryKey: ["conversations"] });
      if (id === activeId) nav("/ask");
    },
  });
  return (
    <nav className="history" aria-label="Conversations">
      <Button onClick={onNew}>
        <MessageSquarePlus size={14} aria-hidden="true" /> New question
      </Button>
      {list.isPending ? <Loading label="Loading conversations" /> : null}
      {list.isError ? <ErrorState error={list.error} retry={() => void list.refetch()} /> : null}
      {list.data && list.data.items.length === 0 ? <p className="muted small">Your earlier questions will appear here. Only you can see them.</p> : null}
      <details className="history-details" open={window.matchMedia("(min-width: 1101px)").matches}>
      <summary>Earlier questions{list.data ? ` (${list.data.items.length})` : ""}</summary>
      <ul className="history-list">
        {list.data?.items.map((c) => (
          <li key={c.id} className={c.id === activeId ? "active" : ""}>
            <button className="history-item" onClick={() => nav(`/ask/${c.id}`)} aria-current={c.id === activeId ? "page" : undefined}>
              <span className="history-title">{c.title}</span>
              <span className="muted small">{formatDate(c.updated_at)}</span>
            </button>
            {confirming === c.id ? (
              <span className="history-confirm">
                <Button variant="danger" busy={del.isPending} onClick={() => del.mutate(c.id)}>Delete</Button>
                <Button variant="ghost" onClick={() => setConfirming(null)}>Keep</Button>
              </span>
            ) : (
              <button className="icon-btn history-del" onClick={() => setConfirming(c.id)} aria-label={`Delete conversation: ${c.title}`} title="Delete">
                <Trash2 size={14} aria-hidden="true" />
              </button>
            )}
          </li>
        ))}
      </ul>
      </details>
      {del.isError ? <Banner tone="danger">{errorText(del.error)}</Banner> : null}
    </nav>
  );
}

function Title({ convo }: { convo: ConversationDetail }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(convo.title);
  const rename = useMutation({
    mutationFn: (title: string) => api(`/conversations/${convo.id}`, { method: "PATCH", body: { title } }),
    onSuccess: async () => {
      setEditing(false);
      await qc.invalidateQueries({ queryKey: ["conversations"] });
      await qc.invalidateQueries({ queryKey: ["conversation", convo.id] });
    },
  });
  if (!editing) {
    return (
      <div className="thread-title">
        <h2>{convo.title}</h2>
        <button className="icon-btn" onClick={() => { setValue(convo.title); setEditing(true); }} aria-label="Rename conversation" title="Rename">
          <Pencil size={14} aria-hidden="true" />
        </button>
      </div>
    );
  }
  return (
    <form
      className="inline-form thread-title"
      onSubmit={(e) => { e.preventDefault(); if (value.trim()) rename.mutate(value.trim()); }}
    >
      <div className="field grow">
        <label htmlFor="rename" className="sr-only">Conversation name</label>
        <input id="rename" value={value} onChange={(e) => setValue(e.target.value)} maxLength={200} autoFocus />
      </div>
      <Button variant="primary" type="submit" busy={rename.isPending}>Save</Button>
      <Button variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
      {rename.isError ? <Banner tone="danger">{errorText(rename.error)}</Banner> : null}
    </form>
  );
}

// The server saves a stopped answer a moment after the connection closes, so look again shortly.
function refreshSoon(qc: QueryClient) {
  void qc.invalidateQueries({ queryKey: ["conversation"] });
  void qc.invalidateQueries({ queryKey: ["conversations"] });
  for (const ms of [700, 2500]) {
    window.setTimeout(() => {
      void qc.invalidateQueries({ queryKey: ["conversation"] });
      void qc.invalidateQueries({ queryKey: ["conversations"] });
    }, ms);
  }
}

export function AskPage() {
  const { role, current } = useWorkspace();
  const { conversationId } = useParams<{ conversationId?: string }>();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [draft, setDraft] = useState("");
  const [live, setLive] = useState<Live | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const viewer = useViewer();
  const selected = viewer.target?.chunkId ?? null;
  const [announce, setAnnounce] = useState("");
  const [certifying, setCertifying] = useState<string | null>(null);
  const [certifiedId, setCertifiedId] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const idRef = useRef<string | undefined>(conversationId);
  idRef.current = conversationId;
  // How many saved messages the conversation had when the current question was asked, so the
  // live bubble and the saved copy are never both on screen.
  const baseCount = useRef(0);
  // The conversation the answer in progress belongs to (undefined until the server names it).
  const liveFor = useRef<string | undefined>(undefined);
  // Research is chosen per question and starts off. The server says whether it can be offered.
  const [research, setResearch] = useState(false);
  const options = useQuery({
    queryKey: ["answer-options", current.tenant_id],
    queryFn: () => api<{ research: boolean; collect_gaps: boolean }>("/answers/options"),
    enabled: role !== "auditor",
  });
  const canResearch = options.data?.research === true;
  // What questions are limited to. It belongs to one conversation: kept while you ask in it,
  // restored from its last question when you come back, and reset for a new one.
  const location = useLocation();
  const [choice, setChoice] = useState<ScopeChoice>(() => {
    const sent = location.state as { scope?: ScopeChoice; workspace?: string } | null;
    return sent?.workspace === current.tenant_id && sent.scope ? sent.scope : ALL;
  });
  const [choiceFor, setChoiceFor] = useState<string | undefined>(undefined);

  const convo = useQuery({
    queryKey: ["conversation", conversationId],
    queryFn: () => api<ConversationDetail>(`/conversations/${conversationId}`),
    enabled: Boolean(conversationId),
    retry: false,
    // It may have been continued elsewhere, and what it was limited to is taken from it.
    staleTime: 0,
  });

  const restoring = Boolean(conversationId) && choiceFor !== conversationId;
  // Reset only on leaving a conversation. A new one gets its id in state a moment before the URL.
  const previousId = useRef(conversationId);
  useEffect(() => {
    if (previousId.current && !conversationId) {
      setChoice(ALL);
      setChoiceFor(undefined);
    }
    previousId.current = conversationId;
  }, [conversationId]);
  useEffect(() => {
    if (!conversationId || choiceFor === conversationId || convo.data?.id !== conversationId) return;
    // A cached copy can be older than the last question, which could restore a wider choice.
    if (convo.isFetching || convo.isError) return;
    const last = [...convo.data.messages].reverse().find((m) => m.role === "user");
    setChoice(fromLabels(last?.scope));
    setChoiceFor(conversationId);
  }, [conversationId, choiceFor, convo.data, convo.isFetching, convo.isError]);

  // Stop any answer in progress when the page is left.
  useEffect(() => () => abort.current?.abort(), []);
  // Another conversation means another set of sources, and an answer still being written for the
  // old one must not appear in the new one.
  useEffect(() => {
    setNotice(null);
    if (abort.current && liveFor.current !== conversationId) {
      abort.current.abort();
      abort.current = null;
      setLive(null);
      refreshSoon(qc);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId]);
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [live?.text, live?.phase, live?.steps.length, convo.data?.messages.length]);

  if (role === "auditor") return <PermissionDenied what="questions about document content" />;

  const busy = live !== null;
  // Only a first question over everything can be kept, so the notice shows exactly then, and the
  // server keeps a question only when told the notice was on screen.
  const noticed = (within: ScopeChoice) => options.data?.collect_gaps === true && !idRef.current && within.kind === "all";

  async function ask(question: string, within: ScopeChoice = choice, skipCertified = false) {
    const controller = new AbortController();
    abort.current = controller;
    liveFor.current = idRef.current;
    baseCount.current = convo.data?.messages.length ?? 0;
    setNotice(null);
    setLive({ question, sources: [], text: "", phase: "searching", steps: [], scope: toLabels(within) });
    setAnnounce("Searching your documents");
    let newId = idRef.current;
    const fail = (code: string, message: string) => {
      setNotice({ question, code, message });
      setAnnounce("The answer could not be completed");
    };
    try {
      await streamAnswer(
        {
          question,
          conversation_id: idRef.current,
          mode: research && canResearch ? "research" : "normal",
          scope: toRequest(within),
          ...(skipCertified ? { skip_certified: true } : {}),
          ...(noticed(within) ? { gap_notice: true } : {}),
        },
        {
          onMeta: (id) => {
            newId = id;
            liveFor.current = id;
            setChoiceFor(id); // the new conversation keeps the choice it was asked with
            if (!idRef.current) nav(`/ask/${id}`, { replace: true });
          },
          onSources: (sources) => setLive((l) => (l ? { ...l, sources } : l)),
          onStatus: (state) => {
            const researching = state === "researching";
            setLive((l) => (l ? { ...l, phase: researching ? "researching" : "writing" } : l));
            setAnnounce(researching ? "Researching" : "Writing the answer");
          },
          onStep: (step) => {
            setLive((l) => (l ? { ...l, steps: [...l.steps, step] } : l));
            setAnnounce(describeStep(step));
          },
          onDelta: (text) => setLive((l) => (l ? { ...l, text: l.text + text } : l)),
          onDone: () => setAnnounce("Answer ready"),
          onError: fail,
        },
        controller.signal,
      );
    } catch (err) {
      if (!controller.signal.aborted) {
        fail("error", errorText(err));
        const marked = await refusedChoice(qc, current.tenant_id, within, err);
        if (marked !== within && abort.current === controller) setChoice(marked);
      }
    }
    // Stopped, or the person moved to another conversation: whoever did that already tidied up.
    if (abort.current !== controller) return;
    abort.current = null;
    // Reload what the server saved. It is the validated version: unknown citations removed, and
    // an answer whose source access changed is withheld.
    await qc.invalidateQueries({ queryKey: ["conversations"] });
    if (newId) await qc.invalidateQueries({ queryKey: ["conversation", newId] });
    setLive(null);
  }

  function stop() {
    abort.current?.abort();
    abort.current = null;
    setAnnounce("Stopped");
    setLive(null);
    refreshSoon(qc);
  }

  function submit(e?: FormEvent) {
    e?.preventDefault();
    const q = draft.trim();
    if (!q || busy || restoring || isBlocked(choice)) return;
    setDraft("");
    viewer.close();
    void ask(q);
  }

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  }

  const messages = convo.data?.messages ?? [];
  // Certifying is for a first answer: a follow-up means nothing on its own.
  const firstAnswer = messages.find((m) => m.role === "assistant");
  const curator = role === "admin" || role === "knowledge_manager";
  // While an answer is live, hide the saved copy of the question that started it.
  const shown = live ? messages.slice(0, baseCount.current) : messages;
  const empty = !conversationId && !live && !notice;

  /** The question behind an answer, and what it was limited to. */
  const askedBefore = (index: number) => shown.slice(0, index).reverse().find((m) => m.role === "user");
  function widen(question: string) {
    setChoice(ALL);
    viewer.close();
    void ask(question, ALL);
  }

  return (
    <>
      <PageHeader
        title="Ask"
        description="Answers come only from documents you can read, and every claim points to its source."
      />
      <div className={`ask${viewer.target ? " with-source" : ""}`}>
        <History activeId={conversationId} onNew={() => { abort.current?.abort(); abort.current = null; setLive(null); setNotice(null); setChoice(ALL); setChoiceFor(undefined); refreshSoon(qc); nav("/ask"); }} />
        <section className="thread-wrap" aria-label="Conversation">
          {viewer.target ? (
            <Button variant="ghost" className="back-to-history" onClick={viewer.close}>
              <HistoryIcon size={14} aria-hidden="true" /> Earlier questions
            </Button>
          ) : null}
          {convo.isError ? (
            <ErrorState error={convo.error} />
          ) : convo.isPending && conversationId && !live ? (
            <Loading label="Opening the conversation" />
          ) : (
            <>
              {convo.data ? <Title convo={convo.data} /> : null}
              {empty ? (
                <div className="ask-empty">
                  <h2>Ask about your documents</h2>
                  <p className="muted">
                    Try a plain question, such as how many days of annual leave staff get. If the documents you can read
                    do not cover it, Atlas says so instead of guessing.
                  </p>
                </div>
              ) : null}
              <ol className="thread" aria-busy={busy}>
                {shown.map((m, index) => {
                  const question = m.role === "assistant" ? askedBefore(index) : undefined;
                  const searched = describeScope(question?.scope);
                  const latest = index === shown.length - 1 && !busy;
                  return (
                  <li key={m.id} className={`msg msg-${m.role}`}>
                    <p className="msg-who">{m.role === "user" ? "You" : "Atlas"}</p>
                    {m.role === "user" ? (
                      <p className="user-text">{m.content}</p>
                    ) : (
                      <>
                        {searched ? <p className="muted small searched">{searched}</p> : null}
                        <AssistantMessage
                          m={m}
                          selected={selected}
                          onPick={(s) => viewer.open(targetFor(s, m.sources))}
                          onWiden={latest && searched && question ? () => widen(question.content) : undefined}
                          onAskModel={latest && question && !restoring ? () => { viewer.close(); void ask(question.content, choice, true); } : undefined}
                        />
                        {!m.withheld && m.trace.length > 0 ? <Trace steps={m.trace} /> : null}
                        {conversationId && (m.withheld || ["complete", "ungrounded", "abstained"].includes(m.status)) ? (
                          <Feedback m={m} conversationId={conversationId} />
                        ) : null}
                        {curator && question && m.id === firstAnswer?.id && m.status === "complete" && !m.withheld && !m.certified ? (
                          <div className="certify-row">
                            {certifiedId === m.id ? (
                              <p className="muted small" role="status">Certified. Anyone who can read its sources gets it for the same words.</p>
                            ) : (
                              <Button variant="ghost" onClick={() => setCertifying(m.id)}>
                                <BadgeCheck size={14} aria-hidden="true" /> Certify
                              </Button>
                            )}
                            {certifying === m.id ? (
                              <CertifyDialog
                                from={{ messageId: m.id, question: question.content, content: m.content, researched: m.mode === "research" }}
                                documents={[...new Set(m.sources.map((s) => s.title))]}
                                onSaved={() => setCertifiedId(m.id)}
                                onClose={() => setCertifying(null)}
                              />
                            ) : null}
                          </div>
                        ) : null}
                      </>
                    )}
                  </li>
                  );
                })}
                {live ? (
                  <>
                    <li className="msg msg-user">
                      <p className="msg-who">You</p>
                      <p className="user-text">{live.question}</p>
                    </li>
                    <li className="msg msg-assistant">
                      <p className="msg-who">Atlas</p>
                      {describeScope(live.scope) ? <p className="muted small searched">{describeScope(live.scope)}</p> : null}
                      {live.text ? (
                        <AnswerText text={live.text} sources={live.sources} onPick={(s) => viewer.open(targetFor(s, citedSoFar(live)))} />
                      ) : (
                        <p className="muted pending">
                          <span className="spinner" aria-hidden="true" />
                          {live.phase === "searching" ? "Searching your documents…" : live.phase === "researching" ? "Researching…" : "Reading the passages…"}
                        </p>
                      )}
                      {live.steps.length > 0 ? <Steps steps={live.steps} /> : null}
                      {live.sources.length > 0 ? (
                        <Sources sources={citedSoFar(live)} selected={selected} onPick={(s) => viewer.open(targetFor(s, citedSoFar(live)))} />
                      ) : null}
                    </li>
                  </>
                ) : null}
              </ol>
              {notice ? (
                <Banner tone="danger">
                  {MODEL_HELP[notice.code] ?? notice.message}
                  <span className="banner-action">
                    <Button onClick={() => { setDraft(notice.question); setNotice(null); }}>Edit and retry</Button>
                  </span>
                </Banner>
              ) : null}
              <div ref={endRef} />
            </>
          )}
          <form className="composer" onSubmit={submit}>
            <div className="field grow">
              <ScopePicker value={choice} onChange={setChoice} disabled={busy || restoring} />
              <label htmlFor="question">Your question</label>
              <textarea
                id="question"
                rows={2}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={onKey}
                maxLength={2000}
                placeholder={`Ask a question in ${current.name}`}
              />
              <span className="muted small">Enter to send, Shift and Enter for a new line.</span>
              {noticed(choice) ? (
                <span className="muted small gap-notice">
                  Questions Atlas can't answer are shared with your curators. Your name isn't attached, though the wording
                  may identify you. Copies a curator exports can't be recalled.
                </span>
              ) : null}
              {canResearch ? (
                <label className="check research-toggle">
                  <input type="checkbox" checked={research} disabled={busy} onChange={(e) => setResearch(e.target.checked)} />{" "}
                  <span>Research <span className="muted small">searches several times before answering, so it takes longer</span></span>
                </label>
              ) : null}
            </div>
            {busy ? (
              <Button onClick={stop}><Square size={14} aria-hidden="true" /> Stop</Button>
            ) : (
              <Button variant="primary" type="submit" disabled={!draft.trim() || restoring || isBlocked(choice)}>
                <Send size={14} aria-hidden="true" /> Ask
              </Button>
            )}
          </form>
          <p className="sr-only" role="status" aria-live="polite">{announce}</p>
        </section>
        {viewer.target ? <Viewer target={viewer.target} onOpen={viewer.open} onClose={viewer.close} /> : null}
      </div>
    </>
  );
}
