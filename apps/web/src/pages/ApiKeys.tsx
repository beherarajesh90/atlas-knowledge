import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { ApiKey, ApiKeys, NewApiKey } from "../api/types";
import { Badge, Banner, Button, EmptyState, ErrorState, PageHeader, PermissionDenied, SkeletonRows, errorText, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

function KeyTable({ keys, owners }: { keys: ApiKey[]; owners: boolean }) {
  const qc = useQueryClient();
  const [confirming, setConfirming] = useState<string | null>(null);
  const revoke = useMutation({
    mutationFn: (id: string) => api<void>(`/api-keys/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setConfirming(null);
      void qc.invalidateQueries({ queryKey: ["api-keys"] });
    },
  });
  return (
    <>
      {revoke.isError ? <Banner tone="danger">{errorText(revoke.error)}</Banner> : null}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th scope="col">Name</th>
              {owners ? <th scope="col">Owner</th> : null}
              <th scope="col">Ends in</th>
              <th scope="col">Expires</th>
              <th scope="col">Last used</th>
              <th scope="col"><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id}>
                <td>{k.name}</td>
                {owners ? <td>{k.owner}</td> : null}
                <td><code>{k.ending}</code></td>
                <td>{formatDate(k.expires_at)}</td>
                <td>{k.last_used_on ? new Date(`${k.last_used_on}T00:00:00`).toLocaleDateString(undefined, { dateStyle: "medium" }) : "Never"}</td>
                <td>
                  {k.revoked ? <Badge>Revoked</Badge> : k.expired ? <Badge>Expired</Badge> : confirming === k.id ? (
                    <span className="form-actions">
                      <Button variant="danger" busy={revoke.isPending} onClick={() => revoke.mutate(k.id)}>Revoke it</Button>
                      <Button variant="ghost" onClick={() => setConfirming(null)}>Keep</Button>
                    </span>
                  ) : (
                    <Button variant="ghost" aria-label={`Revoke ${k.name}`} onClick={() => setConfirming(k.id)}>Revoke</Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function NewKey() {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [days, setDays] = useState("30");
  const [copied, setCopied] = useState(false);
  const create = useMutation({
    // The key is kept only in this component's state, never in the query cache.
    mutationFn: () => api<NewApiKey>("/api-keys", { method: "POST", body: { name: name.trim(), days: Number(days) } }),
    onSuccess: () => {
      setName("");
      setCopied(false);
      void qc.invalidateQueries({ queryKey: ["api-keys"] });
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    if (name.trim()) create.mutate();
  }
  return (
    <>
      <form className="inline-form" onSubmit={submit}>
        <div className="field grow">
          <label htmlFor="key-name">Name</label>
          <input id="key-name" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} placeholder="The tool that will use it" />
        </div>
        <div className="field">
          <label htmlFor="key-days">Lasts</label>
          <select id="key-days" value={days} onChange={(e) => setDays(e.target.value)}>
            <option value="7">7 days</option>
            <option value="30">30 days</option>
            <option value="90">90 days</option>
          </select>
        </div>
        <Button variant="primary" type="submit" busy={create.isPending} disabled={!name.trim()}>Make a key</Button>
      </form>
      {create.isError ? <Banner tone="danger">{errorText(create.error)}</Banner> : null}
      {create.data ? (
        <Banner tone="success">
          <p>Copy this key now. It isn't shown again.</p>
          <div className="inline-form">
            <div className="field grow">
              <label htmlFor="new-key">Key for {create.data.name}</label>
              <input id="new-key" readOnly value={create.data.key} onFocus={(e) => e.target.select()} />
            </div>
            <Button onClick={() => void navigator.clipboard.writeText(create.data.key).then(() => setCopied(true))}>{copied ? "Copied" : "Copy"}</Button>
            <Button variant="ghost" onClick={() => create.reset()}>Done</Button>
          </div>
        </Banner>
      ) : null}
    </>
  );
}

export function ApiKeysPage() {
  const { role, current } = useWorkspace();
  const reads = role !== "auditor";
  const admin = role === "admin";
  const own = useQuery({ queryKey: ["api-keys", current.tenant_id, "own"], enabled: reads, queryFn: () => api<ApiKeys>("/api-keys") });
  const every = useQuery({ queryKey: ["api-keys", current.tenant_id, "all"], enabled: admin, queryFn: () => api<ApiKey[]>("/admin/api-keys") });
  if (!reads) return <PermissionDenied what="API keys" />;
  return (
    <>
      <PageHeader
        title="API keys"
        description="For tools that read documents over MCP. A key reads what you can read, and what the tool reads leaves Atlas."
      />
      {own.isPending ? <SkeletonRows rows={2} cols={4} /> : own.isError ? (
        <ErrorState error={own.error} retry={() => void own.refetch()} />
      ) : (
        <>
          {own.data.allowed ? <NewKey /> : (
            <Banner tone="warning">This workspace doesn't allow API keys, so none of them work. An admin can allow them in Settings.</Banner>
          )}
          <h2>Your keys</h2>
          {own.data.keys.length === 0 ? (
            <EmptyState title="No keys yet">A key is sent as a bearer token to the API server's /mcp address.</EmptyState>
          ) : <KeyTable keys={own.data.keys} owners={false} />}
        </>
      )}
      {admin && every.data && every.data.length > 0 ? (
        <>
          <h2>Everyone's keys</h2>
          <KeyTable keys={every.data} owners />
        </>
      ) : null}
      {every.isError ? <ErrorState error={every.error} retry={() => void every.refetch()} /> : null}
    </>
  );
}
