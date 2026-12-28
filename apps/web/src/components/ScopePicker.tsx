import { useQuery, type QueryClient } from "@tanstack/react-query";
import { ChevronDown, Plus, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { collectionsQuery } from "../api/collections";
import { api, ApiError } from "../api/client";
import type { Doc, Page } from "../api/types";
import { ALL, MAX_COLLECTIONS, markDocumentGone, reconcile, removeItem, toggleCollection, type ScopeChoice } from "../lib/scope";
import { useWorkspace } from "../workspace/WorkspaceContext";

/** After the server refuses a scope, marks what can no longer be used so the person sees which. */
export async function refusedChoice(qc: QueryClient, tenant: string, choice: ScopeChoice, error: unknown): Promise<ScopeChoice> {
  if (!(error instanceof ApiError) || error.status !== 404) return choice;
  if (choice.kind === "document") return error.message.includes("document") ? markDocumentGone(choice) : choice;
  if (choice.kind !== "collections" || !error.message.includes("collection")) return choice;
  try {
    return reconcile(choice, await qc.fetchQuery({ ...collectionsQuery(tenant), staleTime: 0 }));
  } catch {
    return choice; // the error already on screen is enough
  }
}

interface Props {
  value: ScopeChoice;
  onChange: (choice: ScopeChoice) => void;
  disabled?: boolean;
}

/** Where the list goes: below the button unless there is more room above, and no taller than
 * that room, so its search box is never off the screen. */
function placeList(button: HTMLElement): { up: boolean; room: number } {
  const { top, bottom } = button.getBoundingClientRect();
  const below = window.innerHeight - bottom - 12;
  const above = top - 12;
  const up = below < 352 && above > below;
  return { up, room: Math.max(160, Math.min(352, up ? above : below)) };
}

export function ScopePicker({ value, onChange, disabled }: Props) {
  const { current } = useWorkspace();
  const [open, setOpen] = useState(false);
  const [find, setFind] = useState("");
  const [place, setPlace] = useState({ up: false, room: 352 });
  const root = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const collections = useQuery(collectionsQuery(current.tenant_id));
  const documents = useQuery({
    queryKey: ["scope-documents", current.tenant_id, find.trim()],
    queryFn: () => api<Page<Doc>>(`/documents?limit=50&q=${encodeURIComponent(find.trim())}`),
    enabled: open,
  });

  useEffect(() => {
    if (!open) return;
    const outside = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  const close = () => {
    setOpen(false);
    toggle.current?.focus();
  };
  const onKey = (e: KeyboardEvent) => {
    // The control can sit inside a form, where Enter would send the question.
    if (e.key === "Enter" && e.target instanceof HTMLInputElement) e.preventDefault();
    if (e.key === "Escape" && open) {
      e.stopPropagation();
      close();
    }
  };
  const remove = (id: string) => {
    onChange(removeItem(value, id));
    toggle.current?.focus();
  };

  const chips =
    value.kind === "collections" ? value.items.map((i) => ({ id: i.id, name: i.name }))
    : value.kind === "document" ? [{ id: value.id, name: value.title }]
    : [];
  const chosen = new Set(value.kind === "collections" ? value.items.map((i) => i.id) : []);
  const wanted = find.trim().toLowerCase();
  const matching = (collections.data ?? []).filter((c) => c.name.toLowerCase().includes(wanted));
  const readable = (documents.data?.items ?? []).filter((d) => d.searchable).slice(0, 8);

  return (
    <div className={`scope${place.up ? " scope-up" : ""}`} ref={root} onKeyDown={onKey}>
      <div className="scope-line" role="group" aria-label="Searching in">
        {chips.map((c) => (
          <span key={c.id} className={`chip${c.name === null ? " chip-gone" : ""}`}>
            <span>{c.name ?? "No longer available"}</span>
            <button type="button" disabled={disabled} onClick={() => remove(c.id)} aria-label={`Remove ${c.name ?? "the unavailable choice"}`}>
              <X size={13} aria-hidden="true" />
            </button>
          </span>
        ))}
        <button
          ref={toggle}
          type="button"
          className="pill"
          aria-expanded={open}
          aria-controls={panelId}
          aria-label={value.kind === "collections" ? "Add another collection" : undefined}
          disabled={disabled}
          onClick={(e) => { setFind(""); setPlace(placeList(e.currentTarget)); setOpen(!open); }}
        >
          {value.kind === "all" ? <>All documents <ChevronDown size={13} aria-hidden="true" /></>
            : value.kind === "collections" ? <><Plus size={13} aria-hidden="true" /> Add</>
            : "Change"}
        </button>
      </div>
      {open ? (
        <div id={panelId} className="scope-panel" role="group" aria-label="Choose what to search" style={{ maxHeight: place.room }}>
          <input value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find a collection or document" aria-label="Find a collection or document" maxLength={200} autoFocus />
          {value.kind !== "all" ? (
            <button type="button" className="scope-option" onClick={() => { onChange(ALL); close(); }}>All documents</button>
          ) : null}
          <p className="scope-heading">Collections</p>
          {collections.isError ? <p className="muted small">Collections couldn't be loaded.</p>
            : matching.length === 0 ? <p className="muted small">{collections.isPending ? "Loading…" : wanted ? "No collection matches." : "No collections yet."}</p>
            : matching.map((c) => (
              <label key={c.id} className="scope-option">
                <input
                  type="checkbox"
                  checked={chosen.has(c.id)}
                  disabled={!chosen.has(c.id) && chosen.size >= MAX_COLLECTIONS}
                  onChange={() => onChange(toggleCollection(value, { id: c.id, name: c.name }))}
                />
                <span className="scope-option-name">{c.name}</span>
                <span className="muted small">{c.documents} you can read</span>
              </label>
            ))}
          {chosen.size >= MAX_COLLECTIONS ? <p className="muted small">Ten collections at most.</p> : null}
          <p className="scope-heading">Only one document</p>
          {documents.isError ? <p className="muted small">Documents couldn't be loaded.</p>
            : readable.length === 0 ? <p className="muted small">{documents.isPending ? "Loading…" : "No document matches."}</p>
            : readable.map((d) => (
              <button type="button" key={d.id} className="scope-option" onClick={() => { onChange({ kind: "document", id: d.id, title: d.title }); close(); }}>
                <span className="scope-option-name">{d.title}</span>
              </button>
            ))}
        </div>
      ) : null}
    </div>
  );
}
