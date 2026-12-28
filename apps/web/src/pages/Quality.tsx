import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { EvalBlock, EvalCase, EvalRun, EvalRunDetail, FeedbackPage } from "../api/types";
import { Badge, Banner, Button, EmptyState, ErrorState, Loading, PageHeader, PermissionDenied, formatDate } from "../components/ui";
import { verdict } from "../lib/compare";
import { CasesTab, GapsTab, ReportsTab } from "./FeedbackLoop";
import { useWorkspace } from "../workspace/WorkspaceContext";

type Tab = "runs" | "feedback" | "gaps" | "reports" | "cases";
type Split = "report" | "all";

const pct = (v: number | undefined) => (v == null ? "" : `${(v * 100).toFixed(0)}%`);
const secs = (v: number | null | undefined) => (v == null ? "" : `${(v / 1000).toFixed(1)} s`);
const count = (v: number | undefined) => (v == null ? "" : String(v));

interface Metric {
  field: keyof EvalBlock;
  label: string;
  show: (v: never) => string;
  better: "higher" | "lower";
  /** Differences smaller than this share of the baseline count as no change (timings, token counts). */
  tolerance?: number;
  help?: string;
}

const METRICS: Metric[] = [
  { field: "pass_rate", label: "Passed", show: pct as Metric["show"], better: "higher" },
  { field: "false_abstention_rate", label: "Declined but should have answered", show: pct as Metric["show"], better: "lower" },
  { field: "false_answer_rate", label: "Answered but should have declined", show: pct as Metric["show"], better: "lower" },
  { field: "citation_hit_rate", label: "Cited a correct document", show: pct as Metric["show"], better: "higher" },
  { field: "leaks", label: "Restricted text in an answer", show: count as Metric["show"], better: "lower", help: "Must stay at 0." },
  { field: "ungrounded_answers", label: "Answers with no citation", show: count as Metric["show"], better: "lower" },
  { field: "latency_ms_median", label: "Median time", show: secs as Metric["show"], better: "lower", tolerance: 0.15 },
  { field: "latency_ms_p95", label: "Time for the slowest 1 in 20", show: secs as Metric["show"], better: "lower", tolerance: 0.15 },
  { field: "completion_tokens", label: "Tokens written", show: count as Metric["show"], better: "lower", tolerance: 0.1 },
];

function runName(r: EvalRun): string {
  return `${r.model ?? "unknown model"} · ${formatDate(r.summary.ran_at ?? r.created_at)}`;
}

const ranAt = (r: EvalRun) => r.summary.ran_at ?? r.created_at;
/** A label that only repeats the model name adds nothing. */
const extraLabel = (r: EvalRun) => (r.label && !r.label.startsWith(r.model ?? "\u0000") ? r.label : "");

function RunsTable({ runs }: { runs: EvalRun[] }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr><th>Ran</th><th>Model</th><th>Dataset</th><th className="r">Passed (reporting)</th><th className="r">Restricted text</th><th className="r">Median time</th></tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id}>
              <td className="nowrap small">{formatDate(r.summary.ran_at ?? r.created_at)}</td>
              <td><code>{r.model ?? "unknown"}</code>{extraLabel(r) ? <div className="muted small">{extraLabel(r)}</div> : null}</td>
              <td className="small">{r.dataset}<div className="muted small num">{r.dataset_hash ?? ""}</div></td>
              <td className="r num">{pct(r.summary.report.pass_rate)} <span className="muted small">of {r.summary.report.cases}</span></td>
              <td className="r num">{r.summary.report.leaks ?? 0}</td>
              <td className="r num">{secs(r.summary.report.latency_ms_median)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function CaseChange({ id, a, b }: { id: string; a: EvalCase | undefined; b: EvalCase | undefined }) {
  return (
    <details className="case-change">
      <summary>
        <code>{id}</code> <span className="muted small">{(a ?? b)?.kind}</span>
      </summary>
      <div className="case-sides">
        <div>
          <p className="small"><strong>Baseline</strong> {a ? <Badge tone={a.passed ? "success" : "danger"}>{a.passed ? "passed" : "failed"}</Badge> : <Badge>not in this run</Badge>}</p>
          <p className="answer-note small">{a ? a.text : ""}</p>
        </div>
        <div>
          <p className="small"><strong>Candidate</strong> {b ? <Badge tone={b.passed ? "success" : "danger"}>{b.passed ? "passed" : "failed"}</Badge> : <Badge>not in this run</Badge>}</p>
          <p className="answer-note small">{b ? b.text : ""}</p>
        </div>
      </div>
    </details>
  );
}

function Compare({ runs }: { runs: EvalRun[] }) {
  const [aId, setA] = useState(runs[1]?.id ?? runs[0]?.id ?? "");
  const [bId, setB] = useState(runs[0]?.id ?? "");
  const [split, setSplit] = useState<Split>("report");
  const a = useQuery({ queryKey: ["eval-run", aId], enabled: Boolean(aId), queryFn: () => api<EvalRunDetail>(`/admin/eval-runs/${aId}`) });
  const b = useQuery({ queryKey: ["eval-run", bId], enabled: Boolean(bId), queryFn: () => api<EvalRunDetail>(`/admin/eval-runs/${bId}`) });
  if (runs.length < 2) return <Banner>Store at least two runs to compare them.</Banner>;

  const select = (label: string, id: string, set: (v: string) => void, htmlId: string) => (
    <div className="field grow">
      <label htmlFor={htmlId}>{label}</label>
      <select id={htmlId} value={id} onChange={(e) => set(e.target.value)}>
        {runs.map((r) => <option key={r.id} value={r.id}>{runName(r)}</option>)}
      </select>
    </div>
  );

  let body = null;
  if (a.isPending || b.isPending) body = <Loading label="Loading both runs" />;
  else if (a.isError || b.isError) body = <ErrorState error={a.error ?? b.error} />;
  else if (a.data && b.data) {
    const ra = a.data;
    const rb = b.data;
    const blockA = ra.summary[split];
    const blockB = rb.summary[split];
    const inSplit = (c: EvalCase) => split === "all" || c.split === "report";
    const byA = new Map(ra.cases.filter(inSplit).map((c) => [c.id, c]));
    const byB = new Map(rb.cases.filter(inSplit).map((c) => [c.id, c]));
    const ids = [...new Set([...byA.keys(), ...byB.keys()])].sort();
    const regressed = ids.filter((i) => byA.get(i)?.passed && byB.has(i) && !byB.get(i)?.passed);
    const fixed = ids.filter((i) => byB.get(i)?.passed && byA.has(i) && !byA.get(i)?.passed);
    const failing = ids.filter((i) => byA.has(i) && byB.has(i) && !byA.get(i)?.passed && !byB.get(i)?.passed);
    const onlyOne = ids.filter((i) => !byA.has(i) || !byB.has(i));
    const sameData = ra.dataset_hash && ra.dataset_hash === rb.dataset_hash;
    const rows: [string, string, string][] = [
      ["Model", ra.model ?? "", rb.model ?? ""],
      ["Prompt version", ra.prompt_version ?? "", rb.prompt_version ?? ""],
      ["Similarity gate", ra.answer_min_similarity?.toFixed(2) ?? "", rb.answer_min_similarity?.toFixed(2) ?? ""],
      ["Dataset", `${ra.dataset} ${ra.dataset_hash ?? ""}`, `${rb.dataset} ${rb.dataset_hash ?? ""}`],
      ["Code version", ra.git_commit ?? "not recorded", rb.git_commit ?? "not recorded"],
    ];
    body = (
      <>
        {!sameData ? (
          <Banner tone="warning">These runs used different questions or documents, so the numbers do not measure the same thing.</Banner>
        ) : null}
        {blockB.cases < 50 ? (
          <Banner>
            Only {blockB.cases} cases are compared. A change of one or two cases is within what chance can produce, so treat a small difference as a tie.
          </Banner>
        ) : null}
        <h3>What changed in the setup</h3>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Setting</th><th>Baseline</th><th>Candidate</th><th /></tr></thead>
            <tbody>
              {rows.map(([k, x, y]) => (
                <tr key={k}><td>{k}</td><td className="small">{x}</td><td className="small">{y}</td><td>{x !== y ? <Badge tone="accent">differs</Badge> : null}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
        <h3>Results</h3>
        <div className="toolbar">
          <div className="field">
            <label htmlFor="split">Cases</label>
            <select id="split" value={split} onChange={(e) => setSplit(e.target.value as Split)}>
              <option value="report">Reporting cases ({blockB.cases || blockA.cases})</option>
              <option value="all">All cases</option>
            </select>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Measure</th><th className="r">Baseline</th><th className="r">Candidate</th><th>Change</th></tr></thead>
            <tbody>
              {METRICS.map((m) => {
                const x = blockA[m.field] as number | undefined | null;
                const y = blockB[m.field] as number | undefined | null;
                const v = verdict(x, y, m.better, m.tolerance);
                return (
                  <tr key={m.field}>
                    <td>{m.label}{m.help ? <div className="muted small">{m.help}</div> : null}</td>
                    <td className="r num">{m.show((x ?? undefined) as never)}</td>
                    <td className="r num">{m.show((y ?? undefined) as never)}</td>
                    <td><Badge tone={v.tone}>{v.text}</Badge></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <h3>Cases that changed</h3>
        {regressed.length + fixed.length + failing.length + onlyOne.length === 0 ? (
          <p className="muted">Every case has the same result in both runs.</p>
        ) : null}
        {([
          ["Got worse", regressed, "danger"],
          ["Got better", fixed, "success"],
          ["Failed in both", failing, "neutral"],
          ["Only in one run", onlyOne, "neutral"],
        ] as const).map(([title, list, tone]) =>
          list.length ? (
            <section key={title} className="case-group">
              <h4><Badge tone={tone}>{title}</Badge> <span className="muted small">{list.length}</span></h4>
              {list.map((i) => <CaseChange key={i} id={i} a={byA.get(i)} b={byB.get(i)} />)}
            </section>
          ) : null,
        )}
      </>
    );
  }

  return (
    <>
      <h3>Compare two runs</h3>
      <div className="toolbar">
        {select("Baseline", aId, setA, "run-a")}
        {select("Candidate", bId, setB, "run-b")}
      </div>
      {body}
    </>
  );
}

function RunsTab() {
  const q = useQuery({
    queryKey: ["eval-runs"],
    queryFn: async () => (await api<EvalRun[]>("/admin/eval-runs")).sort((x, y) => ranAt(y).localeCompare(ranAt(x))),
  });
  if (q.isPending) return <Loading label="Loading evaluation runs" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  if (q.data.length === 0) {
    return (
      <EmptyState title="No evaluation runs yet">
        Run <code>python -m atlas.evaluation.answer_run --dataset evals/datasets/v2 --upload</code> to store one. Runs are checked answer by answer against questions with known right answers.
      </EmptyState>
    );
  }
  return (
    <>
      <RunsTable runs={q.data} />
      <Compare runs={q.data} />
    </>
  );
}

const REASON_LABEL: Record<string, string> = {
  wrong: "Wrong answer",
  incomplete: "Left something out",
  wrong_source: "Wrong source",
  unclear: "Hard to follow",
  other: "Something else",
};

function FeedbackTab() {
  const q = useInfiniteQuery({
    queryKey: ["feedback"],
    initialPageParam: "",
    queryFn: ({ pageParam }) => api<FeedbackPage>(`/admin/feedback?limit=30${pageParam ? `&cursor=${pageParam}` : ""}`),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  if (q.isPending) return <Loading label="Loading feedback" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  const first = q.data.pages[0];
  if (!first) return null;
  const s = first.summary;
  const items = q.data.pages.flatMap((p) => p.items);
  if (s.up + s.down === 0) {
    return <EmptyState title="No ratings yet">People can rate an answer with the thumbs under it.</EmptyState>;
  }
  return (
    <>
      <Banner>You see the rating, the reason and the note. You do not see the question or the answer.</Banner>
      <dl className="stats">
        <div className="stat"><dt>Good</dt><dd className="num">{s.up}</dd></div>
        <div className="stat"><dt>Poor</dt><dd className="num">{s.down}</dd></div>
        <div className="stat"><dt>Share rated good</dt><dd className="num">{pct(s.up / (s.up + s.down))}</dd></div>
      </dl>
      {Object.keys(s.by_reason).length ? (
        <>
          <h3>Why answers were rated poor</h3>
          <ul className="plain-list">
            {Object.entries(s.by_reason).sort((x, y) => y[1] - x[1]).map(([k, n]) => (
              <li key={k}>{REASON_LABEL[k] ?? k}: <span className="num">{n}</span></li>
            ))}
          </ul>
        </>
      ) : null}
      <h3>By model</h3>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Model</th><th className="r">Good</th><th className="r">Poor</th></tr></thead>
          <tbody>
            {Object.entries(s.by_model).map(([m, v]) => (
              <tr key={m}><td><code>{m}</code></td><td className="r num">{v.up}</td><td className="r num">{v.down}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
      <h3>Latest ratings</h3>
      <div className="table-wrap">
        <table>
          <thead><tr><th>When</th><th>Rating</th><th>Reason</th><th>Note</th><th>Model</th></tr></thead>
          <tbody>
            {items.map((f) => (
              <tr key={f.message_id}>
                <td className="nowrap small">{formatDate(f.created_at)}</td>
                <td><Badge tone={f.rating === 1 ? "success" : "danger"}>{f.rating === 1 ? "Good" : "Poor"}</Badge></td>
                <td className="small">{f.reason ? REASON_LABEL[f.reason] : ""}</td>
                <td className="small">{f.comment}</td>
                <td className="small"><code>{f.model}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {q.hasNextPage ? <div className="more"><Button onClick={() => void q.fetchNextPage()} busy={q.isFetchingNextPage}>Load older ratings</Button></div> : null}
    </>
  );
}

export function QualityPage() {
  const { role } = useWorkspace();
  const [tab, setTab] = useState<Tab>("runs");
  const allowed = role === "admin" || role === "knowledge_manager";
  if (!allowed) return <PermissionDenied what="answer quality" />;
  return (
    <>
      <PageHeader title="Quality" description="How well answers hold up: stored test runs you can compare, and what people say about real answers." />
      <div className="tabs" role="tablist" aria-label="Quality views">
        {([["runs", "Evaluation runs"], ["feedback", "Feedback"], ["reports", "Shared reports"], ["gaps", "Unanswered"], ["cases", "Test cases"]] as const).map(([id, label]) => (
          <button key={id} role="tab" id={`tab-${id}`} aria-selected={tab === id} aria-controls={`panel-${id}`} className={`tab${tab === id ? " active" : ""}`} onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "runs" ? <RunsTab /> : tab === "feedback" ? <FeedbackTab /> : tab === "reports" ? <ReportsTab /> : tab === "gaps" ? <GapsTab /> : <CasesTab />}
      </div>
    </>
  );
}
