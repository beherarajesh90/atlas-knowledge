import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Directory, Group, GroupMember } from "../api/types";
import { Banner, Button, EmptyState, ErrorState, PageHeader, SkeletonRows, errorText } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";

export function GroupsPage() {
  const { role } = useWorkspace();
  const isAdmin = role === "admin";
  const qc = useQueryClient();
  const groups = useQuery({ queryKey: ["groups"], queryFn: () => api<Group[]>("/groups") });
  const [selected, setSelected] = useState<string | null>(null);
  const [name, setName] = useState("");

  const create = useMutation({
    mutationFn: () => api<Group>("/groups", { method: "POST", body: { name } }),
    onSuccess: (g) => {
      setName("");
      setSelected(g.id);
      void qc.invalidateQueries({ queryKey: ["groups"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) create.mutate();
  };
  const active = groups.data?.find((g) => g.id === selected) ?? null;

  return (
    <>
      <PageHeader
        title="Groups"
        description={isAdmin ? "Group people once, then share documents with the group. Removing someone from a group removes their access right away." : "Groups you can share documents with."}
      />
      <div className="two-col">
        <section aria-labelledby="groups-h" className="panel">
          <h2 id="groups-h">All groups</h2>
          {isAdmin ? (
            <form className="inline-form" onSubmit={submit}>
              <div className="field grow">
                <label htmlFor="g-name">New group</label>
                <input id="g-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} />
              </div>
              <Button variant="primary" type="submit" busy={create.isPending} disabled={!name.trim()}>Create</Button>
            </form>
          ) : null}
          {create.isError ? <Banner tone="danger">{errorText(create.error)}</Banner> : null}
          {groups.isPending ? <SkeletonRows rows={3} cols={2} /> : groups.isError ? (
            <ErrorState error={groups.error} retry={() => void groups.refetch()} />
          ) : groups.data.length === 0 ? (
            <EmptyState title="No groups yet">{isAdmin ? "Create one above, for example Finance or Engineering." : "An admin hasn't created any groups yet."}</EmptyState>
          ) : (
            <ul className="select-list">
              {groups.data.map((g) => (
                <li key={g.id}>
                  <button className={`select-item${g.id === selected ? " active" : ""}`} aria-pressed={g.id === selected} onClick={() => setSelected(g.id)}>
                    <span>{g.name}</span>
                    <span className="muted small">{g.member_count} {g.member_count === 1 ? "person" : "people"}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section aria-labelledby="gm-h" className="panel">
          {active ? <GroupDetail group={active} isAdmin={isAdmin} onDeleted={() => setSelected(null)} /> : (
            <>
              <h2 id="gm-h">Members</h2>
              <p className="muted">Select a group to see who is in it.</p>
            </>
          )}
        </section>
      </div>
    </>
  );
}

function GroupDetail({ group, isAdmin, onDeleted }: { group: Group; isAdmin: boolean; onDeleted: () => void }) {
  const qc = useQueryClient();
  const members = useQuery({ queryKey: ["group-members", group.id], queryFn: () => api<GroupMember[]>(`/groups/${group.id}/members`) });
  const directory = useQuery({ queryKey: ["directory"], queryFn: () => api<Directory>("/directory"), enabled: isAdmin });
  const [pick, setPick] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["group-members", group.id] });
    void qc.invalidateQueries({ queryKey: ["groups"] });
  };
  const add = useMutation({
    mutationFn: (userId: string) => api<void>(`/groups/${group.id}/members/${userId}`, { method: "PUT" }),
    onSuccess: () => { setPick(""); refresh(); },
  });
  const remove = useMutation({
    mutationFn: (userId: string) => api<void>(`/groups/${group.id}/members/${userId}`, { method: "DELETE" }),
    onSuccess: refresh,
  });
  const del = useMutation({
    mutationFn: () => api<void>(`/groups/${group.id}`, { method: "DELETE" }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["groups"] }); onDeleted(); },
  });

  const inGroup = new Set(members.data?.map((m) => m.user_id));
  const candidates = directory.data?.people.filter((p) => !inGroup.has(p.user_id)) ?? [];

  return (
    <>
      <h2 id="gm-h">{group.name}</h2>
      {isAdmin ? (
        <div className="inline-form">
          <div className="field grow">
            <label htmlFor="g-add">Add a person</label>
            <select id="g-add" value={pick} onChange={(e) => setPick(e.target.value)}>
              <option value="">Choose someone</option>
              {candidates.map((p) => <option key={p.user_id} value={p.user_id}>{p.display_name || p.email} ({p.email})</option>)}
            </select>
          </div>
          <Button variant="primary" disabled={!pick} busy={add.isPending} onClick={() => add.mutate(pick)}>Add</Button>
        </div>
      ) : null}
      {add.isError ? <Banner tone="danger">{errorText(add.error)}</Banner> : null}
      {remove.isError ? <Banner tone="danger">{errorText(remove.error)}</Banner> : null}
      {members.isPending ? <SkeletonRows rows={3} cols={2} /> : members.isError ? (
        <ErrorState error={members.error} retry={() => void members.refetch()} />
      ) : members.data.length === 0 ? (
        <EmptyState title="Nobody in this group yet">Documents shared with this group reach no one until you add people.</EmptyState>
      ) : (
        <ul className="plain-list">
          {members.data.map((m) => (
            <li key={m.user_id} className="row">
              <span>{m.display_name || m.email}<span className="muted small"> {m.display_name ? m.email : ""}</span></span>
              {isAdmin ? <Button variant="ghost" onClick={() => remove.mutate(m.user_id)} aria-label={`Remove ${m.email} from ${group.name}`}>Remove</Button> : null}
            </li>
          ))}
        </ul>
      )}
      {isAdmin ? (
        <div className="danger-zone">
          {confirmDelete ? (
            <span className="confirm">
              Delete {group.name}? Document access granted to it is removed.
              <Button variant="danger" busy={del.isPending} onClick={() => del.mutate()}>Delete group</Button>
              <Button variant="ghost" onClick={() => setConfirmDelete(false)}>Cancel</Button>
            </span>
          ) : <Button variant="ghost" onClick={() => setConfirmDelete(true)}>Delete group</Button>}
          {del.isError ? <Banner tone="danger">{errorText(del.error)}</Banner> : null}
        </div>
      ) : null}
    </>
  );
}
