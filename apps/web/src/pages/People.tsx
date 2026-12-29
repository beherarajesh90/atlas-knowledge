import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Invite, Member, NewApiKey, Role, ServiceAccount } from "../api/types";
import { Badge, Banner, Button, EmptyState, ErrorState, PageHeader, PermissionDenied, ROLE_HELP, ROLE_LABEL, SkeletonRows, errorText } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

const ROLES: Role[] = ["admin", "knowledge_manager", "employee", "auditor"];

function ServiceAccounts() {
  const qc = useQueryClient();
  const accounts = useQuery({ queryKey: ["service-accounts"], queryFn: () => api<ServiceAccount[]>("/admin/service-accounts") });
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => api<ServiceAccount>("/admin/service-accounts", { method: "POST", body: { name } }),
    onSuccess: () => {
      setName("");
      void qc.invalidateQueries({ queryKey: ["service-accounts"] });
      void qc.invalidateQueries({ queryKey: ["members"] });
      void qc.invalidateQueries({ queryKey: ["directory"] });
    },
  });
  const makeKey = useMutation({
    mutationFn: (a: ServiceAccount) => api<NewApiKey>(`/admin/service-accounts/${a.user_id}/keys`, { method: "POST", body: { name: a.name, days: 90 } }),
  });

  return (
    <section aria-labelledby="service-h" className="panel">
      <h2 id="service-h">Service accounts</h2>
      <p className="muted small">
        A login for a program. It reads what is shared with it and what is shared with the whole workspace, through the MCP endpoint only. It can't sign in, own documents or be in a group. Remove it from the members list above, and revoke its keys on the API keys page.
      </p>
      <form className="inline-form" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
        <div className="field grow">
          <label htmlFor="svc-name">New service account</label>
          <input id="svc-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} />
        </div>
        <Button variant="primary" type="submit" busy={create.isPending} disabled={!name.trim()}>Add</Button>
      </form>
      {create.isError ? <Banner tone="danger">{errorText(create.error)}</Banner> : null}
      {makeKey.isError ? <Banner tone="danger">{errorText(makeKey.error)}</Banner> : null}
      {makeKey.data ? (
        <Banner tone="success">
          <p>Key for {makeKey.data.name}. Copy it now; it isn't shown again. It works for 90 days.</p>
          <label className="sr-only" htmlFor="svc-key">New key</label>
          <input id="svc-key" readOnly value={makeKey.data.key} onFocus={(e) => e.target.select()} />
        </Banner>
      ) : null}
      {accounts.isError ? <ErrorState error={accounts.error} retry={() => void accounts.refetch()} /> : (
        <ul className="plain-list">
          {accounts.data?.map((a) => (
            <li key={a.user_id} className="row">
              <span>{a.name} <span className="muted small">{a.email}</span></span>
              <Button variant="ghost" onClick={() => makeKey.mutate(a)} aria-label={`Make a key for ${a.name}`}>Make a key</Button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function PeoplePage() {
  const { role, me } = useWorkspace();
  const qc = useQueryClient();
  const members = useQuery({ queryKey: ["members"], queryFn: () => api<Member[]>("/members"), enabled: role === "admin" });
  const invites = useQuery({ queryKey: ["invites"], queryFn: () => api<Invite[]>("/invitations"), enabled: role === "admin" });
  const [email, setEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<Role>("employee");
  const [notice, setNotice] = useState<string | null>(null);

  const invite = useMutation({
    mutationFn: () => api<Invite>("/invitations", { method: "POST", body: { email, role: inviteRole } }),
    onSuccess: (i) => {
      setEmail("");
      setNotice(`Invitation recorded for ${i.email}. They join the first time they sign in with that verified email.`);
      void qc.invalidateQueries({ queryKey: ["invites"] });
    },
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api<void>(`/invitations/${id}`, { method: "DELETE" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["invites"] }),
  });
  const changeRole = useMutation({
    mutationFn: (v: { id: string; role: Role }) => api<Member>(`/members/${v.id}`, { method: "PATCH", body: { role: v.role } }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["members"] }),
  });
  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/members/${id}`, { method: "DELETE" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["members"] }),
  });
  const [confirmRemove, setConfirmRemove] = useState<string | null>(null);

  if (role !== "admin") return <PermissionDenied what="people management" />;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setNotice(null);
    invite.mutate();
  };

  return (
    <>
      <PageHeader title="People" description="Who is in this workspace and what role they hold. Roles decide what someone can manage; document access is set per document." />

      <section aria-labelledby="invite-h" className="panel">
        <h2 id="invite-h">Invite someone</h2>
        <form className="inline-form" onSubmit={submit}>
          <div className="field grow">
            <label htmlFor="inv-email">Email</label>
            <input id="inv-email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="off" />
          </div>
          <div className="field">
            <label htmlFor="inv-role">Role</label>
            <select id="inv-role" value={inviteRole} onChange={(e) => setInviteRole(e.target.value as Role)}>
              {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
            </select>
          </div>
          <Button variant="primary" type="submit" busy={invite.isPending} disabled={!email}>Invite</Button>
        </form>
        <p className="muted small">{ROLE_HELP[inviteRole]}</p>
        {invite.isError ? <Banner tone="danger">{errorText(invite.error)}</Banner> : null}
        {notice ? <Banner tone="success">{notice}</Banner> : null}
        {invites.data && invites.data.length > 0 ? (
          <>
            <h3>Pending invitations</h3>
            <ul className="plain-list">
              {invites.data.map((i) => (
                <li key={i.id} className="row">
                  <span>{i.email} <Badge>{ROLE_LABEL[i.role]}</Badge></span>
                  <Button variant="ghost" onClick={() => revoke.mutate(i.id)} aria-label={`Revoke invitation for ${i.email}`}>Revoke</Button>
                </li>
              ))}
            </ul>
          </>
        ) : null}
      </section>

      <section aria-labelledby="members-h" className="panel">
        <h2 id="members-h">Members</h2>
        {changeRole.isError ? <Banner tone="danger">{errorText(changeRole.error)}</Banner> : null}
        {remove.isError ? <Banner tone="danger">{errorText(remove.error)}</Banner> : null}
        {members.isPending ? <SkeletonRows cols={3} /> : members.isError ? (
          <ErrorState error={members.error} retry={() => void members.refetch()} />
        ) : members.data.length === 0 ? (
          <EmptyState title="No members yet" />
        ) : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Person</th><th>Role</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {members.data.map((m) => (
                  <tr key={m.user_id}>
                    <td>
                      <div>{m.display_name || m.email}</div>
                      {m.display_name ? <div className="muted small">{m.email}</div> : null}
                    </td>
                    <td>
                      {m.kind === "service" ? <Badge>Service account</Badge> : (
                        <>
                          <label className="sr-only" htmlFor={`role-${m.user_id}`}>Role for {m.email}</label>
                          <select id={`role-${m.user_id}`} value={m.role} onChange={(e) => changeRole.mutate({ id: m.user_id, role: e.target.value as Role })}>
                            {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
                          </select>
                        </>
                      )}
                    </td>
                    <td className="cell-actions">
                      {m.user_id === me.user_id ? <span className="muted small">You</span> : confirmRemove === m.user_id ? (
                        <span className="confirm">
                          Remove {m.email}?
                          <Button variant="danger" onClick={() => { remove.mutate(m.user_id); setConfirmRemove(null); }}>Remove</Button>
                          <Button variant="ghost" onClick={() => setConfirmRemove(null)}>Cancel</Button>
                        </span>
                      ) : (
                        <Button variant="ghost" onClick={() => setConfirmRemove(m.user_id)} aria-label={`Remove ${m.email}`}>
                          <Trash2 size={14} aria-hidden="true" />
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <ServiceAccounts />
    </>
  );
}
