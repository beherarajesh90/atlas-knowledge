import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { collectionsQuery } from "../api/collections";
import { api } from "../api/client";
import type { Collection } from "../api/types";
import { useWorkspace } from "../workspace/WorkspaceContext";
import { Banner, Button, ErrorState, SkeletonRows, errorText } from "./ui";

/** Create, rename and delete collections. A native dialog keeps the focus inside and closes on Escape. */
export function ManageCollections({ onClose }: { onClose: () => void }) {
  const { current } = useWorkspace();
  const qc = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState("");
  const list = useQuery(collectionsQuery(current.tenant_id));

  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);

  const create = useMutation({
    mutationFn: () => api<Collection>("/collections", { method: "POST", body: { name: name.trim() } }),
    onSuccess: () => {
      setName("");
      void qc.invalidateQueries({ queryKey: ["collections"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) create.mutate();
  };

  return (
    <dialog ref={dialog} className="dialog" aria-labelledby="manage-h" onClose={onClose}>
      <div className="panel-head">
        <h2 id="manage-h">Collections</h2>
        <button type="button" className="icon-btn" onClick={() => dialog.current?.close()} aria-label="Close"><X size={16} aria-hidden="true" /></button>
      </div>
      <p className="muted small">
        A collection is a label for narrowing a search or a question. It never changes who can read a document.
        Add documents to it from each document's details.
      </p>
      <form className="inline-form" onSubmit={submit}>
        <div className="field grow">
          <label htmlFor="new-collection">New collection</label>
          <input id="new-collection" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} />
        </div>
        <Button variant="primary" type="submit" busy={create.isPending} disabled={!name.trim()}>Create</Button>
      </form>
      {create.isError ? <Banner tone="danger">{errorText(create.error)}</Banner> : null}
      {list.isPending ? <SkeletonRows rows={3} cols={2} /> : list.isError ? (
        <ErrorState error={list.error} retry={() => void list.refetch()} />
      ) : list.data.length === 0 ? (
        <p className="muted">No collections yet.</p>
      ) : (
        <ul className="plain-list">
          {list.data.map((c) => <CollectionRow key={c.id} collection={c} />)}
        </ul>
      )}
    </dialog>
  );
}

function CollectionRow({ collection }: { collection: Collection }) {
  const qc = useQueryClient();
  const [mode, setMode] = useState<"show" | "rename" | "delete">("show");
  const [name, setName] = useState(collection.name);
  const done = () => {
    setMode("show");
    for (const queryKey of [["collections"], ["document-collections"], ["documents"]]) void qc.invalidateQueries({ queryKey });
  };
  const rename = useMutation({
    mutationFn: () => api<Collection>(`/collections/${collection.id}`, { method: "PATCH", body: { name: name.trim() } }),
    onSuccess: done,
  });
  const remove = useMutation({
    mutationFn: () => api<void>(`/collections/${collection.id}`, { method: "DELETE" }),
    onSuccess: done,
  });

  if (mode === "rename") {
    return (
      <li className="row">
        <form className="inline-form row-form" onSubmit={(e) => { e.preventDefault(); if (name.trim()) rename.mutate(); }}>
          <div className="field grow">
            <label className="sr-only" htmlFor={`rename-${collection.id}`}>New name for {collection.name}</label>
            <input id={`rename-${collection.id}`} value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoFocus />
          </div>
          <Button variant="primary" type="submit" busy={rename.isPending} disabled={!name.trim()}>Save</Button>
          <Button variant="ghost" onClick={() => { rename.reset(); setMode("show"); }}>Cancel</Button>
        </form>
        {rename.isError ? <Banner tone="danger">{errorText(rename.error)}</Banner> : null}
      </li>
    );
  }
  if (mode === "delete") {
    return (
      <li className="row">
        <span className="confirm">
          Delete {collection.name}? It may hold documents you can't read. Documents stay.
          <Button variant="danger" busy={remove.isPending} onClick={() => remove.mutate()}>Delete</Button>
          <Button variant="ghost" onClick={() => setMode("show")}>Cancel</Button>
        </span>
        {remove.isError ? <Banner tone="danger">{errorText(remove.error)}</Banner> : null}
      </li>
    );
  }
  return (
    <li className="row">
      <span>{collection.name}<span className="muted small"> {collection.documents} you can read</span></span>
      <span className="row-tools">
        <Button variant="ghost" onClick={() => { setName(collection.name); setMode("rename"); }} aria-label={`Rename ${collection.name}`}>Rename</Button>
        <Button variant="ghost" onClick={() => setMode("delete")} aria-label={`Delete ${collection.name}`}>Delete</Button>
      </span>
    </li>
  );
}
