import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { WorkspaceSettings } from "../api/types";
import { Banner, Button, ErrorState, Loading, PageHeader, PermissionDenied, errorText } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

export function SettingsPage() {
  const { role } = useWorkspace();
  const qc = useQueryClient();
  const allowed = role === "admin";
  const q = useQuery({ queryKey: ["settings"], enabled: allowed, queryFn: () => api<WorkspaceSettings>("/admin/settings") });
  const [hour, setHour] = useState("60");
  const [day, setDay] = useState("2000");
  const [model, setModel] = useState("");
  const [describe, setDescribe] = useState(false);
  const [perDay, setPerDay] = useState("200");
  const [confirmed, setConfirmed] = useState(false);
  const [research, setResearch] = useState(false);
  const [calls, setCalls] = useState("6");
  const [seconds, setSeconds] = useState("60");
  const [tokens, setTokens] = useState("60000");
  const [collect, setCollect] = useState(false);
  const [keys, setKeys] = useState(false);
  const [retry, setRetry] = useState(false);
  const [purgeAfter, setPurgeAfter] = useState("7");
  const [retention, setRetention] = useState("0");
  const [held, setHeld] = useState(false);
  const [maxDocs, setMaxDocs] = useState("10000");
  const [maxMb, setMaxMb] = useState("10240");
  useEffect(() => {
    if (!q.data) return;
    setHour(String(q.data.answers_per_user_hour));
    setDay(String(q.data.answers_per_tenant_day));
    setModel(q.data.answer_model ?? "");
    setDescribe(q.data.describe_images);
    setPerDay(String(q.data.describe_images_per_day));
    setConfirmed(false);
    setResearch(q.data.research_enabled);
    setCalls(String(q.data.research_max_calls));
    setSeconds(String(q.data.research_max_seconds));
    setTokens(String(q.data.research_max_tokens));
    setCollect(q.data.collect_gaps);
    setKeys(q.data.allow_api_keys);
    setRetry(q.data.retry_refusals);
    setPurgeAfter(String(q.data.purge_after_days));
    setRetention(String(q.data.retention_days));
    setHeld(q.data.held);
    setMaxDocs(String(q.data.max_documents));
    setMaxMb(String(q.data.max_storage_mb));
  }, [q.data]);
  const save = useMutation({
    mutationFn: () =>
      api<WorkspaceSettings>("/admin/settings", {
        method: "PUT",
        body: {
          answers_per_user_hour: Number(hour),
          answers_per_tenant_day: Number(day),
          answer_model: model || null,
          describe_images: describe,
          describe_images_per_day: Number(perDay),
          confirm_pictures_are_sent: confirmed,
          // Switches are sent only when changed here, so saving a limit can't undo another admin.
          collect_gaps: collect === q.data?.collect_gaps ? undefined : collect,
          allow_api_keys: keys === q.data?.allow_api_keys ? undefined : keys,
          retry_refusals: retry === q.data?.retry_refusals ? undefined : retry,
          held: held === q.data?.held ? undefined : held,
          // Only when changed here: a page left open must not bring back an old retention period.
          purge_after_days: Number(purgeAfter) === q.data?.purge_after_days ? undefined : Number(purgeAfter),
          retention_days: Number(retention) === q.data?.retention_days ? undefined : Number(retention),
          max_documents: Number(maxDocs) === q.data?.max_documents ? undefined : Number(maxDocs),
          max_storage_mb: Number(maxMb) === q.data?.max_storage_mb ? undefined : Number(maxMb),
          research_enabled: research,
          // Hidden while research is off, so whatever was left in them isn't sent.
          ...(research
            ? { research_max_calls: Number(calls), research_max_seconds: Number(seconds), research_max_tokens: Number(tokens) }
            : {}),
        },
      }),
    onSuccess: (data) => qc.setQueryData(["settings"], data),
  });
  if (!allowed) return <PermissionDenied what="workspace settings" />;
  if (q.isPending) return <Loading label="Loading settings" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  const s = q.data;
  const hourN = Number(hour);
  const dayN = Number(day);
  const perDayN = Number(perDay);
  const turningOn = describe && !s.describe_images;
  const within = (value: string, low: number, high: number) => Number.isInteger(Number(value)) && Number(value) >= low && Number(value) <= high;
  const researchValid = !research || (within(calls, 1, s.research_ceiling_calls) && within(seconds, 5, s.research_ceiling_seconds) && within(tokens, 25000, s.research_ceiling_tokens));
  const valid = within(maxDocs, 1, 1_000_000) && within(maxMb, 1, 10_000_000) && within(purgeAfter, 1, 3650) && retention.trim() !== "" && within(retention, 0, 3650) && researchValid && Number.isInteger(perDayN) && perDayN >= 1 && perDayN <= 100000 && (!turningOn || confirmed) && Number.isInteger(hourN) && hourN >= 1 && hourN <= 10000 && Number.isInteger(dayN) && dayN >= 1 && dayN <= 1_000_000;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (valid) save.mutate();
  }

  return (
    <>
      <PageHeader title="Settings" description="Limits on questions and the model that writes answers. Every change is recorded in the audit log." />
      <form className="settings-form" onSubmit={submit}>
        <h2>Question limits</h2>
        <div className="field">
          <label htmlFor="per-hour">Questions per person per hour</label>
          <input id="per-hour" inputMode="numeric" value={hour} onChange={(e) => setHour(e.target.value)} aria-describedby="per-hour-help" />
          <p id="per-hour-help" className="muted small">When someone reaches this, they are asked to wait and told how long.</p>
        </div>
        <div className="field">
          <label htmlFor="per-day">Questions per day for the whole workspace</label>
          <input id="per-day" inputMode="numeric" value={day} onChange={(e) => setDay(e.target.value)} aria-describedby="per-day-help" />
          <p id="per-day-help" className="muted small">A cap on total spend. A burst of simultaneous questions can pass it by a few.</p>
        </div>
        <h2>Answer model</h2>
        <div className="field">
          <label htmlFor="model">Model</label>
          <select id="model" value={model} onChange={(e) => setModel(e.target.value)} disabled={s.available_models.length < 2}>
            <option value="">Server default ({s.default_model})</option>
            {s.available_models.filter((m) => m !== s.default_model).map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
          {s.available_models.length < 2 ? (
            <p className="muted small">The server offers one model. Whoever runs the server can allow more in its configuration.</p>
          ) : null}
        </div>
        {s.strong_model ? (
          <div className="field">
            <label className="check">
              <input type="checkbox" checked={retry} onChange={(e) => setRetry(e.target.checked)} aria-describedby="retry-help" />{" "}
              Ask {s.strong_model} when the model says it can't answer
            </label>
            <p id="retry-help" className="muted small">
              Every "I couldn't find that" from the first model then costs a second call, including the correct ones.
              How much this improves answers hasn't been measured. Research questions aren't affected.
            </p>
          </div>
        ) : null}
        <h2>Research mode</h2>
        <div className="field">
          <label className="check">
            <input
              type="checkbox"
              checked={research}
              disabled={!s.research_available}
              onChange={(e) => setResearch(e.target.checked)}
              aria-describedby="research-help"
            />{" "}
            Let people ask research questions
          </label>
          <p id="research-help" className="muted small">
            {s.research_available
              ? "The model searches several times before answering. That takes longer, costs more and sends more document text to the model provider. Each person chooses it per question."
              : "Research mode is turned off on this server, so it cannot be turned on here."}
          </p>
        </div>
        {s.research_available && research ? (
          <>
            <div className="field">
              <label htmlFor="research-calls">Steps per question (up to {s.research_ceiling_calls})</label>
              <input id="research-calls" inputMode="numeric" value={calls} onChange={(e) => setCalls(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="research-seconds">Seconds of searching per question (5 to {s.research_ceiling_seconds})</label>
              <input id="research-seconds" inputMode="numeric" value={seconds} onChange={(e) => setSeconds(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="research-tokens">Tokens per question (25000 to {s.research_ceiling_tokens})</label>
              <input id="research-tokens" inputMode="numeric" value={tokens} onChange={(e) => setTokens(e.target.value)} aria-describedby="research-tokens-help" />
              <p id="research-tokens-help" className="muted small">This is the spending limit. It includes writing the answer.</p>
            </div>
          </>
        ) : null}
        <h2>Unanswered questions</h2>
        <div className="field">
          <label className="check">
            <input type="checkbox" checked={collect} onChange={(e) => setCollect(e.target.checked)} aria-describedby="collect-help" />{" "}
            Collect questions Atlas couldn't answer
          </label>
          <p id="collect-help" className="muted small">
            Admins and knowledge managers see them under Quality, without names, for 90 days. The Ask page tells people
            before they send. Turning this off stops new ones; the ones already kept stay until they expire.
          </p>
        </div>
        <h2>API keys</h2>
        <div className="field">
          <label className="check">
            <input type="checkbox" checked={keys} onChange={(e) => setKeys(e.target.checked)} aria-describedby="keys-help" />{" "}
            Allow API keys
          </label>
          <p id="keys-help" className="muted small">
            Members can then make keys for tools that read documents over MCP. A key reads what its owner can read, and
            that text leaves Atlas for the tool. Turning this off stops every key at once. Disabling someone at your
            identity provider doesn't stop their keys: remove the member or revoke the keys.
          </p>
        </div>
        <h2>Storage limits</h2>
        <div className="field">
          <label htmlFor="max-docs">Documents this workspace may hold</label>
          <input id="max-docs" inputMode="numeric" value={maxDocs} onChange={(e) => setMaxDocs(e.target.value)} aria-describedby="max-docs-help" />
          <p id="max-docs-help" className="muted small">Now: {s.documents_used}. Deleted documents count until they are purged.</p>
        </div>
        <div className="field">
          <label htmlFor="max-mb">Uploaded files, in MB</label>
          <input id="max-mb" inputMode="numeric" value={maxMb} onChange={(e) => setMaxMb(e.target.value)} aria-describedby="max-mb-help" />
          <p id="max-mb-help" className="muted small">Now: {s.storage_used_mb} MB. Every version of every file counts.</p>
        </div>
        <h2>Deletion and retention</h2>
        <div className="field">
          <label htmlFor="purge-after">Remove a deleted document for good after (days)</label>
          <input id="purge-after" inputMode="numeric" value={purgeAfter} onChange={(e) => setPurgeAfter(e.target.value)} aria-describedby="purge-help" />
          <p id="purge-help" className="muted small">From 1 to 3650. The owner or an admin can also purge one at once.</p>
        </div>
        <div className="field">
          <label htmlFor="retention">Delete conversations not used for (days)</label>
          <input id="retention" inputMode="numeric" value={retention} onChange={(e) => setRetention(e.target.value)} aria-describedby="retention-help" />
          <p id="retention-help" className="muted small">
            0 keeps them. Anything else deletes everyone's older conversations within the hour, and that can't be undone.
          </p>
        </div>
        <div className="field">
          <label className="check">
            <input type="checkbox" checked={held} onChange={(e) => setHeld(e.target.checked)} aria-describedby="hold-help" />{" "}
            Legal hold on the whole workspace
          </label>
          <p id="hold-help" className="muted small">
            While it is on, no document can be deleted, changed or purged, no conversation is removed by age, and people can't delete their own.
          </p>
        </div>
        <h2>Pictures</h2>
        <div className="field">
          <label className="check">
            <input
              type="checkbox"
              checked={describe}
              disabled={s.vision_model === null}
              onChange={(e) => { setDescribe(e.target.checked); setConfirmed(false); }}
              aria-describedby="describe-help"
            />{" "}
            Describe charts and diagrams in uploaded files
          </label>
          <p id="describe-help" className="muted small">
            {s.vision_model === null
              ? "No vision model is set up on this server, so this cannot be turned on. Whoever runs the server can add one in its configuration."
              : "A vision model writes a few sentences about each chart or diagram, so questions about what a picture shows can be answered. The sentences are labelled as written by a model, and can be wrong. It applies to files processed after you turn it on; use Process again on a file to include its pictures."}
          </p>
        </div>
        {s.describe_images_needs_confirmation ? (
          <Banner tone="warning">
            This was turned on, but the vision model or its address has changed since. It is off until you confirm the new destination below.
          </Banner>
        ) : null}
        {s.vision_model !== null && describe ? (
          <>
            <div className="field">
              <label htmlFor="per-day-descriptions">Descriptions per day for the whole workspace</label>
              <input id="per-day-descriptions" inputMode="numeric" value={perDay} onChange={(e) => setPerDay(e.target.value)} />
            </div>
            <Banner tone="warning">
              Pictures from uploaded files will be sent to <strong>{s.vision_model}</strong>,{" "}
              {s.vision_where === "local" ? `which runs on this server's network (${s.vision_host})` : `a hosted service at ${s.vision_host}, outside your organisation`}.
            </Banner>
            {!s.describe_images ? (
              <div className="field">
                <label className="check">
                  <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{" "}
                  I understand where the pictures go and I am allowed to turn this on
                </label>
              </div>
            ) : null}
          </>
        ) : null}
        <dl className="facts">
          <div><dt>Provider</dt><dd>{s.provider}</dd></div>
          <div><dt>Address</dt><dd>{s.provider_host || "none"}</dd></div>
          <div><dt>API key</dt><dd>{s.provider === "ollama" ? "Not needed for a local model" : s.key_configured ? "Configured on the server" : "Not configured"}</dd></div>
        </dl>
        <p className="muted small">The provider address and key are set on the server and cannot be changed here, so no workspace can send questions or the key somewhere else.</p>
        {save.isError ? <Banner tone="danger">{errorText(save.error)}</Banner> : null}
        {save.isSuccess ? <Banner tone="success">Saved.</Banner> : null}
        <div className="form-actions">
          <Button variant="primary" type="submit" busy={save.isPending} disabled={!valid}>Save settings</Button>
        </div>
      </form>
    </>
  );
}
