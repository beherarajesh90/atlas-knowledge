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
  useEffect(() => {
    if (!q.data) return;
    setHour(String(q.data.answers_per_user_hour));
    setDay(String(q.data.answers_per_tenant_day));
    setModel(q.data.answer_model ?? "");
  }, [q.data]);
  const save = useMutation({
    mutationFn: () =>
      api<WorkspaceSettings>("/admin/settings", {
        method: "PUT",
        body: { answers_per_user_hour: Number(hour), answers_per_tenant_day: Number(day), answer_model: model || null },
      }),
    onSuccess: (data) => qc.setQueryData(["settings"], data),
  });
  if (!allowed) return <PermissionDenied what="workspace settings" />;
  if (q.isPending) return <Loading label="Loading settings" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  const s = q.data;
  const hourN = Number(hour);
  const dayN = Number(day);
  const valid = Number.isInteger(hourN) && hourN >= 1 && hourN <= 10000 && Number.isInteger(dayN) && dayN >= 1 && dayN <= 1_000_000;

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
