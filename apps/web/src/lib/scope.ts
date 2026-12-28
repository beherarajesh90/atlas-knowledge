/** What a question or search is limited to: some collections, or one document. Never both. */

export const MAX_COLLECTIONS = 10;

export interface Named {
  id: string;
  name: string | null; // null: deleted, or no longer this person's to see
}

export type ScopeChoice =
  | { kind: "all" }
  | { kind: "collections"; items: Named[] }
  | { kind: "document"; id: string; title: string | null };

/** As the API takes it. */
export type ScopeRequest = { collection_ids: string[] } | { document_id: string };

/** A saved scope as the API returns it. */
export interface ScopeLabels {
  collections: Named[];
  document: { id: string; title: string | null } | null;
}

export const ALL: ScopeChoice = { kind: "all" };

/** Undefined only when everything is chosen, so a broken choice can never widen a question. */
export function toRequest(choice: ScopeChoice): ScopeRequest | undefined {
  if (choice.kind === "all") return undefined;
  if (choice.kind === "document") return { document_id: choice.id };
  return { collection_ids: choice.items.map((i) => i.id) };
}

/** True while the choice holds something that can't be used, so the person has to remove it. */
export function isBlocked(choice: ScopeChoice): boolean {
  if (choice.kind === "document") return choice.title === null;
  return choice.kind === "collections" && choice.items.some((i) => i.name === null);
}

export function removeItem(choice: ScopeChoice, id: string): ScopeChoice {
  if (choice.kind !== "collections") return ALL;
  const items = choice.items.filter((i) => i.id !== id);
  return items.length ? { kind: "collections", items } : ALL;
}

export function toggleCollection(choice: ScopeChoice, collection: Named): ScopeChoice {
  const items = choice.kind === "collections" ? choice.items : [];
  if (items.some((i) => i.id === collection.id)) return removeItem(choice, collection.id);
  if (items.length >= MAX_COLLECTIONS) return choice;
  return { kind: "collections", items: [...items, collection] };
}

/** Brings a choice up to date with the collections visible now: renamed ones take their new name,
 * missing ones are marked. */
export function reconcile(choice: ScopeChoice, visible: { id: string; name: string }[]): ScopeChoice {
  if (choice.kind !== "collections") return choice;
  const names = new Map(visible.map((c) => [c.id, c.name]));
  return { kind: "collections", items: choice.items.map((i) => ({ id: i.id, name: names.get(i.id) ?? null })) };
}

export function markDocumentGone(choice: ScopeChoice): ScopeChoice {
  return choice.kind === "document" ? { ...choice, title: null } : choice;
}

export function fromLabels(labels: ScopeLabels | null | undefined): ScopeChoice {
  if (!labels) return ALL;
  if (labels.document) return { kind: "document", ...labels.document };
  return labels.collections.length ? { kind: "collections", items: labels.collections } : ALL;
}

/** The choice as the reader would see it saved, for the question being answered right now. */
export function toLabels(choice: ScopeChoice): ScopeLabels | null {
  if (choice.kind === "all") return null;
  if (choice.kind === "document") return { collections: [], document: { id: choice.id, title: choice.title } };
  return { collections: choice.items, document: null };
}

function list(parts: string[]): string {
  if (parts.length < 2) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

export function describeScope(labels: ScopeLabels | null | undefined): string | null {
  if (!labels) return null;
  if (labels.document) return `Searched in ${labels.document.title ?? "a document you can no longer open"}`;
  const names = labels.collections.flatMap((c) => (c.name === null ? [] : [c.name]));
  const gone = labels.collections.length - names.length;
  if (gone === 1) names.push("a collection you can no longer see");
  if (gone > 1) names.push(`${gone} ${names.length ? "other " : ""}collections you can no longer see`);
  return names.length ? `Searched in ${list(names)}` : null;
}
