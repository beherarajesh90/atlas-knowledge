import { describe, expect, it } from "vitest";
import {
  ALL,
  describeScope,
  fromLabels,
  isBlocked,
  markDocumentGone,
  reconcile,
  removeItem,
  toLabels,
  toRequest,
  toggleCollection,
  type ScopeChoice,
} from "./scope";

const collections = (...names: (string | null)[]): ScopeChoice => ({
  kind: "collections",
  items: names.map((name, i) => ({ id: `c${i}`, name })),
});

describe("toRequest", () => {
  it("leaves the scope out only when everything is chosen", () => {
    expect(toRequest(ALL)).toBeUndefined();
    expect(toRequest(collections("HR", "India"))).toEqual({ collection_ids: ["c0", "c1"] });
    expect(toRequest({ kind: "document", id: "d1", title: "Leave" })).toEqual({ document_id: "d1" });
  });
});

describe("unavailable choices", () => {
  it("block asking until removed, and are never dropped silently", () => {
    const choice = collections("HR", null);
    expect(isBlocked(choice)).toBe(true);
    expect(toRequest(choice)).toEqual({ collection_ids: ["c0", "c1"] });
    expect(isBlocked(removeItem(choice, "c1"))).toBe(false);
    expect(isBlocked({ kind: "document", id: "d1", title: null })).toBe(true);
  });
  it("become all documents only when the person removes the last one", () => {
    expect(removeItem(collections("HR"), "c0")).toEqual(ALL);
    expect(removeItem({ kind: "document", id: "d1", title: null }, "d1")).toEqual(ALL);
  });
  it("are found by comparing with what can be seen now", () => {
    expect(reconcile(collections("HR", "India"), [{ id: "c1", name: "Bharat" }])).toEqual(collections(null, "Bharat"));
    expect(markDocumentGone({ kind: "document", id: "d1", title: "Leave" })).toEqual({ kind: "document", id: "d1", title: null });
  });
});

describe("toggleCollection", () => {
  it("adds, removes, replaces a single document and stops at ten", () => {
    const hr = { id: "a", name: "HR" };
    expect(toggleCollection(ALL, hr)).toEqual({ kind: "collections", items: [hr] });
    expect(toggleCollection({ kind: "collections", items: [hr] }, hr)).toEqual(ALL);
    expect(toggleCollection({ kind: "document", id: "d", title: "t" }, hr)).toEqual({ kind: "collections", items: [hr] });
    const full = collections(...Array.from({ length: 10 }, (_, i) => `n${i}`));
    expect(toggleCollection(full, hr)).toEqual(full);
  });
});

describe("saved scopes", () => {
  const labels = { collections: [{ id: "a", name: "HR" }, { id: "b", name: null }], document: null };
  it("come back as choices, unavailable entries included", () => {
    expect(fromLabels(null)).toEqual(ALL);
    expect(fromLabels(labels)).toEqual({ kind: "collections", items: labels.collections });
    expect(fromLabels({ collections: [], document: { id: "d", title: null } })).toEqual({ kind: "document", id: "d", title: null });
  });
  it("survive the round trip through labels", () => {
    for (const choice of [ALL, collections("HR"), { kind: "document", id: "d", title: "Leave" } as ScopeChoice]) {
      expect(fromLabels(toLabels(choice))).toEqual(choice);
    }
  });
  it("are described for the reader", () => {
    const named = (...names: (string | null)[]) => ({ collections: names.map((name, i) => ({ id: String(i), name })), document: null });
    expect(describeScope(null)).toBeNull();
    expect(describeScope(named("HR"))).toBe("Searched in HR");
    expect(describeScope(named("HR", "India"))).toBe("Searched in HR and India");
    expect(describeScope(named("HR", "India", "Legal"))).toBe("Searched in HR, India and Legal");
    expect(describeScope(named("HR", null))).toBe("Searched in HR and a collection you can no longer see");
    expect(describeScope(named(null, null))).toBe("Searched in 2 collections you can no longer see");
    expect(describeScope({ collections: [], document: { id: "d", title: "Leave policy" } })).toBe("Searched in Leave policy");
    expect(describeScope({ collections: [], document: { id: "d", title: null } })).toBe("Searched in a document you can no longer open");
  });
});
