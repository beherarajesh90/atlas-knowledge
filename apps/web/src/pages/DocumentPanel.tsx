import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Lock, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { collectionsQuery, documentCollectionsQuery } from "../api/collections";
import { api } from "../api/client";
import type { Collection, Directory, Doc, ExtractedText, Grant, Permission, PrincipalType, Reader, RefreshResult, Version } from "../api/types";
import { ACCEPT, FORMATS_HELP, extractionBadge, extractionNote, positionLabel } from "../lib/formats";
import { Badge, Banner, Button, ErrorState, SkeletonRows, errorText, formatDate } from "../components/ui";
import { useWorkspace } from "../workspace/WorkspaceContext";
import { Viewer } from "../viewer/Viewer";
import { useViewer } from "../viewer/useViewer";

const VIA_LABEL: Record<string, string> = {
  owner: "Owner",
  direct: "Shared directly",
  group: "Through a group",
  workspace: "Everyone in workspace",
};

interface Props {
  doc: Doc;
  mode: "readable" | "metadata";
  onClose: () => void;
  onChanged: (d: Doc) => void;
  onDeleted: () => void;
}

export function DocumentPanel({ doc, mode, onClose, onChanged, onDeleted }: Props) {
  const { role, current } = useWorkspace();
  // Asked only where the person can read the document. Asking otherwise is refused and logged.
  const inCollections = useQuery({ ...documentCollectionsQuery(doc.id), enabled: mode === "readable" });
  return (
    <aside className="panel doc-panel" aria-label={`Details for ${doc.title}`}>
      <div className="panel-head">
        <h2>{doc.title}</h2>
        <button className="icon-btn" onClick={onClose} aria-label="Close details"><X size={16} aria-hidden="true" /></button>
      </div>
      <dl className="meta">
        <dt>Owner</dt><dd>{doc.owner_email}</dd>
        <dt>Added</dt><dd>{formatDate(doc.created_at)}</dd>
      </dl>
      <PersonalData counts={doc.personal_data} />
      {mode === "metadata" ? (
        <>
          <p className="locked"><Lock size={14} aria-hidden="true" /> The content is hidden from your role.</p>
          {role === "admin" ? (
            <>
              <Sharing doc={doc} onDeleted={onDeleted} onChanged={onChanged} />
              <ReassignOwner doc={doc} workspaceId={current.tenant_id} onChanged={onChanged} />
            </>
          ) : <AccessView doc={doc} />}
        </>
      ) : (
        <>
          <Files doc={doc} />
          <Freshness doc={doc} onChanged={onChanged} />
          {inCollections.data ? <Collections doc={doc} inside={inCollections.data} /> : null}
          <Sharing doc={doc} onDeleted={onDeleted} onChanged={onChanged} collectionNames={inCollections.data?.map((c) => c.name)} />
        </>
      )}
    </aside>
  );
}

const PERSONAL: Record<string, [string, string]> = {
  email: ["e-mail address", "e-mail addresses"],
  phone: ["phone number", "phone numbers"],
  card: ["card number", "card numbers"],
  iban: ["bank account number (IBAN)", "bank account numbers (IBAN)"],
};

/** Sent only to people who manage the document. Found by pattern, so it can be wrong both ways. */
function PersonalData({ counts }: { counts: Record<string, number> | null }) {
  const found = Object.entries(counts ?? {}).filter(([kind]) => kind in PERSONAL);
  if (found.length === 0) return null;
  const listed = found.map(([kind, n]) => `${n} ${PERSONAL[kind]![n === 1 ? 0 : 1]}`).join(", ");
  return (
    <p className="muted small">
      This file seems to contain personal data: {listed}. Check who it is shared with. Matched by pattern, so some may be wrong and some missed.
    </p>
  );
}

/** When to look at a document again, and which newer one replaced it. */
function Freshness({ doc, onChanged }: { doc: Doc; onChanged: (d: Doc) => void }) {
  const qc = useQueryClient();
  const [date, setDate] = useState(doc.review_by ?? "");
  const [pick, setPick] = useState("");
  const [find, setFind] = useState("");
  useEffect(() => { setDate(doc.review_by ?? ""); setPick(""); setFind(""); }, [doc.id, doc.review_by]);
  const newer = useQuery({
    queryKey: ["documents", "newer-than", doc.id, find.trim()],
    queryFn: () => api<{ items: Doc[] }>(`/documents?limit=100${find.trim() ? `&q=${encodeURIComponent(find.trim())}` : ""}`),
    enabled: doc.can_manage && !doc.replaced_by,
    select: (page) => page.items.filter((d) => d.id !== doc.id && d.created_at > doc.created_at),
  });
  const save = useMutation({
    mutationFn: (body: { review_by?: string | null; replaced_by?: string | null }) =>
      api<Doc>(`/documents/${doc.id}/freshness`, { method: "PATCH", body }),
    onSuccess: (now) => {
      onChanged(now);
      void qc.invalidateQueries({ queryKey: ["documents"] });
    },
  });
  if (!doc.can_manage && !doc.review_by && !doc.replaced_by) return null;
  return (
    <section aria-labelledby="freshness-h">
      <h3 id="freshness-h">Freshness</h3>
      {doc.review_overdue ? <p><Badge tone="warning">Review overdue</Badge></p> : null}
      {doc.replaced_by ? (
        <p>
          Replaced by <strong>{doc.replaced_by.title}</strong>.{" "}
          <span className="muted small">People who can read that one get it in search and answers instead of this.</span>
        </p>
      ) : null}
      {doc.can_manage ? (
        <>
          <form className="inline-form" onSubmit={(e) => { e.preventDefault(); save.mutate({ review_by: date || null }); }}>
            <div className="field grow">
              <label htmlFor="review-by">Review by</label>
              <input id="review-by" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
            </div>
            <Button type="submit" disabled={date === (doc.review_by ?? "")} busy={save.isPending}>Save date</Button>
          </form>
          {doc.replaced_by ? (
            <div><Button variant="ghost" busy={save.isPending} onClick={() => save.mutate({ replaced_by: null })}>Remove the replacement</Button></div>
          ) : (
            <div className="inline-form">
              <div className="field grow">
                <label htmlFor="find-newer">Find the newer document by title</label>
                <input id="find-newer" value={find} onChange={(e) => { setFind(e.target.value); setPick(""); }} maxLength={200} />
              </div>
              <div className="field grow">
                <label htmlFor="replaced-by">Replaced by</label>
                <select id="replaced-by" value={pick} onChange={(e) => setPick(e.target.value)}>
                  <option value="">{newer.data?.length ? "Choose a newer document" : "No newer document"}</option>
                  {newer.data?.map((d) => <option key={d.id} value={d.id}>{d.title}</option>)}
                </select>
              </div>
              <Button disabled={!pick} busy={save.isPending} onClick={() => save.mutate({ replaced_by: pick })}>Mark as replaced</Button>
            </div>
          )}
        </>
      ) : doc.review_by ? (
        <p className="muted">Review by {new Date(`${doc.review_by}T00:00:00`).toLocaleDateString(undefined, { dateStyle: "medium" })}.</p>
      ) : null}
      {save.isError ? <Banner tone="danger">{errorText(save.error)}</Banner> : null}
    </section>
  );
}

function Collections({ doc, inside }: { doc: Doc; inside: Collection[] }) {
  const { current, role } = useWorkspace();
  const canTag = doc.can_manage && (role === "admin" || role === "knowledge_manager");
  const qc = useQueryClient();
  const [pick, setPick] = useState("");
  const all = useQuery({ ...collectionsQuery(current.tenant_id), enabled: canTag });
  const set = useMutation({
    // The route replaces the whole set, so it is built from what the server has now: a tag added
    // by someone else since this panel opened survives.
    mutationFn: async ({ add, remove }: { add?: string; remove?: string }) => {
      const path = `/documents/${doc.id}/collections`;
      const ids = (await api<Collection[]>(path)).map((c) => c.id).filter((i) => i !== add && i !== remove);
      return api<Collection[]>(path, { method: "PUT", body: { collection_ids: add ? [...ids, add] : ids } });
    },
    onError: () => {
      void qc.invalidateQueries({ queryKey: ["collections"] });
      void qc.invalidateQueries({ queryKey: ["document-collections", doc.id] });
    },
    onSuccess: (now) => {
      setPick("");
      qc.setQueryData(documentCollectionsQuery(doc.id).queryKey, now);
      void qc.invalidateQueries({ queryKey: ["collections"] });
      void qc.invalidateQueries({ queryKey: ["documents"] });
    },
  });
  const ids = inside.map((c) => c.id);
  const others = all.data?.filter((c) => !ids.includes(c.id)) ?? [];
  return (
    <section aria-labelledby="collections-h">
      <h3 id="collections-h">Collections</h3>
      {inside.length === 0 ? <p className="muted">Not in any collection.</p> : (
        <div className="in-collections">
          {inside.map((c) => (
            <span key={c.id} className="chip">
              <span>{c.name}</span>
              {canTag ? (
                <button type="button" disabled={set.isPending} onClick={() => set.mutate({ remove: c.id })} aria-label={`Remove from ${c.name}`}>
                  <X size={13} aria-hidden="true" />
                </button>
              ) : null}
            </span>
          ))}
        </div>
      )}
      {canTag ? (
        <>
          <div className="inline-form">
            <div className="field grow">
              <label htmlFor="add-collection">Add to a collection</label>
              <select id="add-collection" value={pick} onChange={(e) => setPick(e.target.value)}>
                <option value="">{others.length ? "Choose a collection" : "No other collections"}</option>
                {others.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </div>
            <Button disabled={!pick} busy={set.isPending} onClick={() => set.mutate({ add: pick })}>Add to collection</Button>
          </div>
          <p className="muted small">Everyone who can read this document will see the collection's name.</p>
        </>
      ) : null}
      {set.isError ? <Banner tone="danger">{errorText(set.error)}</Banner> : null}
    </section>
  );
}

const KB = 1024;
const size = (n: number) => (n < KB * KB ? `${Math.max(1, Math.round(n / KB))} KB` : `${(n / KB / KB).toFixed(1)} MB`);

function Files({ doc }: { doc: Doc }) {
  const canChange = doc.can_manage;
  const qc = useQueryClient();
  const versions = useQuery({
    queryKey: ["versions", doc.id],
    queryFn: () => api<Version[]>(`/documents/${doc.id}/versions`),
    refetchInterval: (q) => (q.state.data?.some((v) => v.status === "pending") ? 3000 : false),
  });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["versions", doc.id] });
    void qc.invalidateQueries({ queryKey: ["documents"] });
  };
  const upload = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return api(`/documents/${doc.id}/versions`, { method: "POST", body: form });
    },
    onSuccess: refresh,
  });
  const again = useMutation({
    mutationFn: () => api(`/documents/${doc.id}/reprocess`, { method: "POST" }),
    onSuccess: refresh,
  });
  const list = versions.data ?? [];
  const newest = list[0];
  const source = list.find((v) => v.source_url);
  const check = useMutation({
    mutationFn: () => api<RefreshResult>(`/documents/${doc.id}/refresh-source`, { method: "POST" }),
    onSuccess: refresh,
  });
  return (
    <section aria-labelledby="files-h">
      <h3 id="files-h">File</h3>
      {versions.isPending ? <SkeletonRows rows={2} cols={2} /> : versions.isError ? (
        <ErrorState error={versions.error} retry={() => void versions.refetch()} />
      ) : list.length === 0 ? (
        <p className="muted">No file uploaded yet.</p>
      ) : (
        <ul className="plain-list">
          {list.map((v) => (
            <li key={v.id} className="row">
              <span>
                v{v.version_number} {v.filename}
                <span className="muted small"> {size(v.size_bytes)}</span>
                {v.status === "failed" ? <span className="muted small"> {v.error_message ?? "Processing failed."}</span> : null}
                {v.notes.map((n) => <span key={n} className="muted small note"> {n}</span>)}
                {v.description_model ? <span className="muted small note"> Pictures described by {v.description_model}.</span> : null}
                {v.parser_outdated && v.is_current ? <span className="muted small note"> Read by an older version of the reader. Process again to use the current handling of headers, tables and scanned pages.</span> : null}
              </span>
              <span>
                {v.is_current ? <Badge tone="success">Current</Badge>
                  : v.status === "pending" ? <Badge tone="warning">Processing</Badge>
                  : v.status === "failed" ? <Badge tone="danger">Failed</Badge> : <Badge>Replaced</Badge>}
              </span>
            </li>
          ))}
        </ul>
      )}
      {source?.source_url ? (
        <div className="source">
          <p className="muted small">
            From <a href={source.source_url} target="_blank" rel="noreferrer noopener">{source.source_url}</a>
            {source.fetched_at ? `, fetched ${formatDate(source.fetched_at)}` : ""}
          </p>
          {canChange ? <Button busy={check.isPending} onClick={() => check.mutate()}>Refresh from web address</Button> : null}
          {check.isSuccess ? <Banner tone="success">{refreshMessage(check.data)}</Banner> : null}
          {check.isError ? <Banner tone="danger">{errorText(check.error)}</Banner> : null}
        </div>
      ) : null}
      {canChange ? (
      <div className="inline-form">
        <div className="field grow">
          <label htmlFor="new-version">Upload a new version</label>
          <input id="new-version" type="file" accept={ACCEPT} aria-describedby="new-version-help" onChange={(e) => { const f = e.target.files?.[0]; if (f) upload.mutate(f); e.target.value = ""; }} />
          <span id="new-version-help" className="muted small">{FORMATS_HELP}</span>
        </div>
        {newest && (newest.status !== "ready" || newest.parser_outdated || WORTH_READING_AGAIN.test(newest.filename)) ? (
          // Pictures can gain descriptions, and older spreadsheets the rows the viewer draws.
          <div>
            <Button busy={again.isPending} onClick={() => again.mutate()}>Process again</Button>
            {newest.status === "ready" ? (
              <p className="muted small">Reads the file again with the current settings, for example to add or remove descriptions of its pictures, or to give an older spreadsheet its table view.</p>
            ) : null}
          </div>
        ) : null}
      </div>
      ) : null}
      {upload.isError ? <Banner tone="danger">{errorText(upload.error)}</Banner> : null}
      {again.isError ? <Banner tone="danger">{errorText(again.error)}</Banner> : null}
      {list.some((v) => v.is_current) ? <ExtractedTextView doc={doc} /> : null}
    </section>
  );
}

const WORTH_READING_AGAIN = /\.(pdf|png|jpe?g|webp|tiff?|xlsx|csv)$/i;

function refreshMessage(r: RefreshResult): string {
  if (r.changed) return "The page has changed. A new version is being processed.";
  if (r.is_current) return "The page hasn't changed since the current version.";
  if (r.version_status === "pending") return `The page matches version ${r.version_number}, which is still being processed.`;
  if (r.version_status === "failed") return `The page matches version ${r.version_number}, which failed processing. Use "Process again" on it.`;
  return `The page matches version ${r.version_number}, which has since been replaced. Nothing new was added.`;
}

const PAGE = 50;

/** What was read from the current version, so a missing or garbled passage can be seen. */
function ExtractedTextView({ doc }: { doc: Doc }) {
  const viewer = useViewer();
  const nav = useNavigate();
  const { current } = useWorkspace();
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(PAGE);
  const text = useQuery({
    queryKey: ["text", doc.id, shown],
    queryFn: () => api<ExtractedText>(`/documents/${doc.id}/text?limit=${shown}`),
    enabled: open,
    retry: false,
  });
  return (
    <div className="extracted">
      <Button onClick={() => viewer.open({ documentId: doc.id, title: doc.title })}>Open document</Button>
      <Button onClick={() => nav("/ask", { state: { workspace: current.tenant_id, scope: { kind: "document", id: doc.id, title: doc.title } } })}>Ask about this document</Button>
      {viewer.target?.documentId === doc.id ? (
        <Viewer sheet target={viewer.target} onOpen={viewer.open} onClose={viewer.close} />
      ) : null}
      <Button variant="ghost" aria-expanded={open} aria-controls="extracted-body" onClick={() => setOpen(!open)}>
        {open ? "Hide extracted text" : "Show extracted text"}
      </Button>
      {open ? (
        <div id="extracted-body">
          {text.isPending ? <SkeletonRows rows={3} cols={1} /> : text.isError ? (
            <ErrorState error={text.error} retry={() => void text.refetch()} />
          ) : (
            <>
              <p className="muted small">
                {text.data.total} {text.data.total === 1 ? "passage" : "passages"} from version {text.data.version_number}. This is what search and answers are built from.
              </p>
              {text.data.notes.map((n) => <Banner key={n} tone="warning">{n}</Banner>)}
              <ol className="passages">
                {text.data.passages.map((p) => {
                  const where = [p.section, positionLabel(text.data.locator, p.page)].filter(Boolean).join(", ");
                  return (
                    <li key={p.ordinal}>
                      {where ? <span className="muted small">{where}</span> : null}
                      {extractionBadge(p.extraction) ? <Badge tone="warning" title={extractionNote(p.extraction) ?? undefined}>{extractionBadge(p.extraction)}</Badge> : null}
                      <p>{p.text}</p>
                    </li>
                  );
                })}
              </ol>
              {text.data.passages.length < text.data.total ? (
                <Button onClick={() => setShown(shown + PAGE)}>Show more</Button>
              ) : null}
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}

/** Read-only list of who can read a document, for auditors. */
function AccessView({ doc }: { doc: Doc }) {
  const readers = useQuery({ queryKey: ["readers", doc.id], queryFn: () => api<Reader[]>(`/documents/${doc.id}/effective-access`) });
  return (
    <section aria-labelledby="who-ro-h">
      <h3 id="who-ro-h">Who can read this now</h3>
      {readers.isPending ? <SkeletonRows rows={3} cols={2} /> : readers.isError ? (
        <ErrorState error={readers.error} retry={() => void readers.refetch()} />
      ) : (
        <ul className="plain-list">
          {readers.data.map((r) => (
            <li key={r.user_id} className="row">
              <span>{r.display_name || r.email}</span>
              <span>{r.via.map((v) => <Badge key={v} tone={v === "owner" ? "accent" : "neutral"}>{VIA_LABEL[v] ?? v}</Badge>)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function ReassignOwner({ doc, onChanged }: { doc: Doc; workspaceId: string; onChanged: (d: Doc) => void }) {
  const [pick, setPick] = useState("");
  const [confirm, setConfirm] = useState(false);
  const members = useQuery({ queryKey: ["members"], queryFn: () => api<{ user_id: string; email: string; role: string }[]>("/members") });
  const owners = members.data?.filter((m) => (m.role === "admin" || m.role === "knowledge_manager") && m.user_id !== doc.owner_id) ?? [];
  const reassign = useMutation({
    mutationFn: () => api<Doc>(`/documents/${doc.id}/owner`, { method: "POST", body: { user_id: pick } }),
    onSuccess: (d) => { setConfirm(false); setPick(""); onChanged(d); },
  });
  return (
    <section aria-labelledby="reassign-h">
      <h3 id="reassign-h">Reassign owner</h3>
      <p className="muted small">Moves responsibility, for example when the owner leaves. It isn't a way to read the content: you can't make yourself the owner, and the change is recorded in the audit log.</p>
      <div className="inline-form">
        <div className="field grow">
          <label htmlFor="new-owner">New owner</label>
          <select id="new-owner" value={pick} onChange={(e) => { setPick(e.target.value); setConfirm(false); }}>
            <option value="">Choose a person</option>
            {owners.map((m) => <option key={m.user_id} value={m.user_id}>{m.email}</option>)}
          </select>
        </div>
        {confirm ? (
          <Button variant="primary" busy={reassign.isPending} onClick={() => reassign.mutate()}>Confirm reassign</Button>
        ) : (
          <Button disabled={!pick} onClick={() => setConfirm(true)}>Reassign</Button>
        )}
      </div>
      {reassign.isError ? <Banner tone="danger">{errorText(reassign.error)}</Banner> : null}
    </section>
  );
}

const key = (g: Pick<Grant, "principal_type" | "principal_id" | "permission">) => `${g.principal_type}:${g.principal_id}:${g.permission}`;

function Sharing({ doc, onDeleted, onChanged, collectionNames }: { doc: Doc; onDeleted: () => void; onChanged: (d: Doc) => void; collectionNames?: string[] }) {
  const { current, role, me } = useWorkspace();
  const qc = useQueryClient();
  // Only people who can change sharing ask for it. Asking anyway would be refused and logged as
  // a denied access attempt.
  const canManage = doc.can_manage || role === "admin";
  const synced = doc.source_type === "connector";
  const acl = useQuery({
    queryKey: ["acl", doc.id],
    queryFn: () => api<Grant[]>(`/documents/${doc.id}/acl`),
    retry: false,
    enabled: canManage,
  });
  const directory = useQuery({ queryKey: ["directory"], queryFn: () => api<Directory>("/directory"), retry: false, enabled: acl.isSuccess });
  const readers = useQuery({
    queryKey: ["readers", doc.id],
    queryFn: () => api<Reader[]>(`/documents/${doc.id}/effective-access`),
    enabled: acl.isSuccess,
  });

  const [draft, setDraft] = useState<Grant[] | null>(null);
  useEffect(() => { if (acl.data) setDraft(acl.data); }, [acl.data]);

  const label = useMemo(() => {
    const people = new Map(directory.data?.people.map((p) => [p.user_id, p.display_name || p.email]));
    const groups = new Map(directory.data?.groups.map((g) => [g.id, g.name]));
    return (g: Pick<Grant, "principal_type" | "principal_id">) =>
      g.principal_type === "workspace" ? `Everyone in ${current.name}`
        : g.principal_type === "group" ? `Group: ${groups.get(g.principal_id) ?? "removed group"}`
        : (people.get(g.principal_id) ?? "Unknown person");
  }, [directory.data, current.name]);

  const save = useMutation({
    mutationFn: () => api<Grant[]>(`/documents/${doc.id}/acl`, { method: "PUT", body: { grants: draft } }),
    onSuccess: (g) => {
      qc.setQueryData(["acl", doc.id], g);
      void qc.invalidateQueries({ queryKey: ["readers", doc.id] });
    },
  });
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [purgeNow, setPurgeNow] = useState(false);
  const canPurge = role === "admin" || doc.owner_id === me.user_id;
  const del = useMutation({
    mutationFn: () => api<void>(`/documents/${doc.id}${purgeNow ? "?purge=true" : ""}`, { method: "DELETE" }),
    onSuccess: onDeleted,
  });
  const hold = useMutation({
    mutationFn: () => api<void>(`/documents/${doc.id}/hold`, { method: "PUT", body: { held: !doc.held } }),
    onSuccess: () => {
      onChanged({ ...doc, held: !doc.held });
      void qc.invalidateQueries({ queryKey: ["documents"] });
    },
  });

  if (!canManage) {
    return (
      <p className="locked"><Lock size={14} aria-hidden="true" /> You can read this document. {synced ? "It's synced from a source, which decides who else can." : "Only its owner and people with manage access can see or change who else can."}</p>
    );
  }
  if (acl.isPending) return <SkeletonRows rows={3} cols={2} />;
  if (acl.isError) return <ErrorState error={acl.error} retry={() => void acl.refetch()} />;
  if (!draft) return null;

  const saved = new Set(acl.data.map(key));
  const now = new Set(draft.map(key));
  const added = draft.filter((g) => !saved.has(key(g)));
  const removed = acl.data.filter((g) => !now.has(key(g)));
  const dirty = added.length + removed.length > 0;

  const readerList = readers.data ?? [];
  const removedHint = removed.length > 0 ? "Removing access takes effect for everyone the moment you save." : null;

  return (
    <>
      {synced ? (
        <section aria-labelledby="share-h">
          <h3 id="share-h">Sharing</h3>
          <p className="muted small">This document is synced from a source, which decides who can read it. Change it there.</p>
        </section>
      ) : (
        <section aria-labelledby="share-h">
          <h3 id="share-h">Sharing</h3>
          <p className="muted small">
            {role === "admin"
              ? "Only the owner and the people below can read this. You can change who that is, but you can't read it unless you add yourself here, which is recorded in the audit log."
              : "Only the owner and the people below can read this. Admins don't get access through their role."}
          </p>
          {draft.length === 0 ? <p className="muted">Not shared with anyone else yet.</p> : (
            <ul className="plain-list">
              {draft.map((g) => (
                <li key={key(g)} className="row">
                  <span>{label(g)}</span>
                  <span className="row-tools">
                    <label className="sr-only" htmlFor={`perm-${key(g)}`}>Permission for {label(g)}</label>
                    <select
                      id={`perm-${key(g)}`}
                      value={g.permission}
                      onChange={(e) => setDraft(draft.map((x) => (x === g ? { ...x, permission: e.target.value as Permission } : x)))}
                      disabled={g.principal_type === "workspace"}
                    >
                      <option value="read">Can read</option>
                      {g.principal_type !== "workspace" ? <option value="manage">Can manage</option> : null}
                    </select>
                    <Button variant="ghost" onClick={() => setDraft(draft.filter((x) => x !== g))} aria-label={`Stop sharing with ${label(g)}`}>Remove</Button>
                  </span>
                </li>
              ))}
            </ul>
          )}
          <AddGrant directory={directory.data} taken={now} onAdd={(g) => setDraft([...draft, g])} directoryError={directory.isError} />
          {dirty ? (
            <div className="review" role="status">
              <strong>Review changes</strong>
              {added.length > 0 ? <p>Adds: {added.map((g) => label(g)).join(", ")}</p> : null}
              {removed.length > 0 ? <p>Removes: {removed.map((g) => label(g)).join(", ")}</p> : null}
              {removedHint ? <p className="muted small">{removedHint}</p> : null}
              {added.length > 0 && collectionNames?.length !== 0 ? (
                <p className="muted small">
                  {collectionNames
                    ? `People you add will see that this is in ${collectionNames.join(", ")}.`
                    : "People you add will also see the names of any collections this is in."}
                </p>
              ) : null}
              <div className="review-actions">
                <Button variant="primary" busy={save.isPending} onClick={() => save.mutate()}>Save sharing</Button>
                <Button variant="ghost" onClick={() => setDraft(acl.data)}>Discard</Button>
              </div>
            </div>
          ) : null}
          {save.isError ? <Banner tone="danger">{errorText(save.error)}</Banner> : null}
          {save.isSuccess && !dirty ? <Banner tone="success">Sharing saved.</Banner> : null}
        </section>
      )}

      <section aria-labelledby="who-h">
        <h3 id="who-h">Who can read this now</h3>
        {readers.isPending ? <SkeletonRows rows={3} cols={2} /> : readers.isError ? (
          <ErrorState error={readers.error} retry={() => void readers.refetch()} />
        ) : (
          <ul className="plain-list">
            {readerList.map((r) => (
              <li key={r.user_id} className="row">
                <span>{r.display_name || r.email}<span className="muted small"> {r.display_name ? r.email : ""}</span></span>
                <span>{r.via.map((v) => <Badge key={v} tone={v === "owner" ? "accent" : "neutral"}>{VIA_LABEL[v] ?? v}</Badge>)}</span>
              </li>
            ))}
          </ul>
        )}
        <p className="muted small">Auditors are never listed: their role can't read content.</p>
      </section>

      <div className="danger-zone">
        {doc.held ? <Banner tone="warning">A legal hold covers this document. It can't be deleted or changed until an admin lifts it.</Banner> : null}
        {confirmDelete && !doc.held ? (
          <>
            {canPurge ? (
              <label className="check">
                <input type="checkbox" checked={purgeNow} onChange={(e) => setPurgeNow(e.target.checked)} />{" "}
                Also remove its files and text now, without waiting. This can't be undone.
              </label>
            ) : null}
            <span className="confirm">
              Delete this document for everyone?
              <Button variant="danger" busy={del.isPending} onClick={() => del.mutate()}>Delete</Button>
              <Button variant="ghost" onClick={() => { setConfirmDelete(false); setPurgeNow(false); }}>Cancel</Button>
            </span>
          </>
        ) : doc.held ? null : <Button variant="ghost" onClick={() => setConfirmDelete(true)}>Delete document</Button>}
        {role === "admin" ? (
          <Button variant="ghost" busy={hold.isPending} onClick={() => hold.mutate()}>{doc.held ? "Lift the legal hold" : "Put on legal hold"}</Button>
        ) : null}
        {del.isError ? <Banner tone="danger">{errorText(del.error)}</Banner> : null}
        {hold.isError ? <Banner tone="danger">{errorText(hold.error)}</Banner> : null}
      </div>
    </>
  );
}

function AddGrant({ directory, taken, onAdd, directoryError }: { directory: Directory | undefined; taken: Set<string>; onAdd: (g: Grant) => void; directoryError: boolean }) {
  const { current } = useWorkspace();
  const [target, setTarget] = useState("");
  const [permission, setPermission] = useState<Permission>("read");
  if (directoryError) {
    return <p className="muted small">You can't browse people in this workspace, so you can change or remove existing sharing but not add new people. Ask a knowledge manager.</p>;
  }
  const options: { value: string; label: string; type: PrincipalType; id: string }[] = [
    { value: `workspace:${current.tenant_id}`, label: `Everyone in ${current.name}`, type: "workspace", id: current.tenant_id },
    ...(directory?.groups.map((g) => ({ value: `group:${g.id}`, label: `Group: ${g.name}`, type: "group" as const, id: g.id })) ?? []),
    ...(directory?.people.map((p) => ({ value: `user:${p.user_id}`, label: p.kind === "service" ? `${p.display_name} (service account)` : p.display_name ? `${p.display_name} (${p.email})` : p.email, type: "user" as const, id: p.user_id })) ?? []),
  ];
  const picked = options.find((o) => o.value === target);
  const isWorkspace = picked?.type === "workspace";
  const effective: Permission = isWorkspace ? "read" : permission;
  const duplicate = picked ? taken.has(`${picked.type}:${picked.id}:${effective}`) : false;
  return (
    <div className="inline-form add-grant">
      <div className="field grow">
        <label htmlFor="grant-target">Share with</label>
        <select id="grant-target" value={target} onChange={(e) => setTarget(e.target.value)}>
          <option value="">Choose a person, group or everyone</option>
          {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="grant-perm">Access</label>
        <select id="grant-perm" value={effective} disabled={isWorkspace} onChange={(e) => setPermission(e.target.value as Permission)}>
          <option value="read">Can read</option>
          <option value="manage">Can manage</option>
        </select>
      </div>
      <Button disabled={!picked || duplicate} onClick={() => { if (picked) { onAdd({ principal_type: picked.type, principal_id: picked.id, permission: effective }); setTarget(""); } }}>Add</Button>
    </div>
  );
}
