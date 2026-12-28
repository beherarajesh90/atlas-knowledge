import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { Usage } from "../api/types";
import { Banner, EmptyState, ErrorState, Loading, PageHeader, PermissionDenied } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

function money(v: number): string {
  if (v === 0) return "$0";
  return v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;
}

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="stat">
      <dt>{label}</dt>
      <dd className="num">{value}</dd>
      {note ? <p className="muted small">{note}</p> : null}
    </div>
  );
}

function DayBars({ days }: { days: Usage["by_day"] }) {
  const max = Math.max(1, ...days.map((d) => d.questions));
  return (
    <figure className="bars">
      <figcaption className="sr-only">Questions per day</figcaption>
      <ol>
        {days.map((d) => (
          <li key={d.day}>
            <span className="bar-day num">{d.day.slice(5)}</span>
            <span className="bar-track" aria-hidden="true">
              <span className="bar-fill" style={{ width: `${(d.questions / max) * 100}%` }} />
            </span>
            <span className="bar-value num">{d.questions}</span>
            <span className="bar-cost num muted small">{money(d.cost_usd)}</span>
          </li>
        ))}
      </ol>
    </figure>
  );
}

export function UsagePage() {
  const { role } = useWorkspace();
  const [days, setDays] = useState(30);
  const allowed = role === "admin" || role === "auditor";
  const q = useQuery({
    queryKey: ["usage", days],
    enabled: allowed,
    queryFn: () => api<Usage>(`/admin/usage?days=${days}`),
  });
  if (!allowed) return <PermissionDenied what="usage and cost" />;
  const t = q.data?.totals;
  return (
    <>
      <PageHeader
        title="Usage and cost"
        description="Questions asked, tokens used and what they cost. This records counts only; it never holds a question or an answer."
        actions={
          <div className="field">
            <label htmlFor="usage-days">Period</label>
            <select id="usage-days" value={days} onChange={(e) => setDays(Number(e.target.value))}>
              <option value={7}>Last 7 days</option>
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
            </select>
          </div>
        }
      />
      {q.isPending ? <Loading label="Loading usage" /> : q.isError ? (
        <ErrorState error={q.error} retry={() => void q.refetch()} />
      ) : !t || t.questions === 0 ? (
        <EmptyState title="No questions in this period">Usage appears here once people start asking.</EmptyState>
      ) : (
        <>
          <dl className="stats">
            <Stat label="Questions" value={String(t.questions)} note={`${t.answered} answered, ${t.abstained} declined`} />
            <Stat label="Estimated cost" value={money(t.cost_usd)} note={t.unpriced > 0 ? `Lower bound: ${t.unpriced} calls have no known price.` : "Local models cost nothing per call."} />
            <Stat label="Tokens in" value={t.prompt_tokens.toLocaleString()} />
            <Stat label="Tokens out" value={t.completion_tokens.toLocaleString()} />
            <Stat label="Failed or stopped" value={String(t.failed + t.cancelled)} note={`${t.failed} failed, ${t.cancelled} stopped`} />
          </dl>
          {t.estimated > 0 ? (
            <Banner tone="info">
              {t.estimated} calls ended before the model reported its token counts, so those counts are estimates from text length.
            </Banner>
          ) : null}
          <h3>Questions per day</h3>
          <DayBars days={q.data.by_day} />
          {q.data.by_kind.some((k) => k.kind !== "answer") ? (
            <>
              <h3>Normal and research questions</h3>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Mode</th><th className="r">Questions</th><th className="r">Tokens in</th><th className="r">Tokens out</th><th className="r">Cost</th></tr></thead>
                  <tbody>
                    {q.data.by_kind.map((k) => (
                      <tr key={k.kind}>
                        <td>{k.kind === "research" ? "Research" : k.kind === "certified" ? "Certified" : "Normal"}</td>
                        <td className="r num">{k.questions}</td>
                        <td className="r num">{k.prompt_tokens.toLocaleString()}</td>
                        <td className="r num">{k.completion_tokens.toLocaleString()}</td>
                        <td className="r num">{money(k.cost_usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : null}
          <h3>By model</h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Model</th><th className="r">Questions</th><th className="r">Median time</th><th className="r">Cost</th></tr></thead>
              <tbody>
                {q.data.by_model.map((m) => (
                  <tr key={m.model}>
                    <td><code>{m.model}</code></td>
                    <td className="r num">{m.questions}</td>
                    <td className="r num">{m.median_latency_ms == null ? "" : `${(m.median_latency_ms / 1000).toFixed(1)} s`}</td>
                    <td className="r num">{money(m.cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <h3>Most active people</h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Person</th><th className="r">Questions</th><th className="r">Cost</th></tr></thead>
              <tbody>
                {q.data.by_user.map((u) => (
                  <tr key={u.email}>
                    <td>{u.email}</td>
                    <td className="r num">{u.questions}</td>
                    <td className="r num">{money(u.cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}
