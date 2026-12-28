import { api } from "./client";
import type { Collection } from "./types";

export const collectionsQuery = (tenant: string) => ({
  queryKey: ["collections", tenant],
  queryFn: () => api<Collection[]>("/collections"),
});

/** The collections one document is in. Only ask for a document the person can read. */
export const documentCollectionsQuery = (documentId: string) => ({
  queryKey: ["document-collections", documentId],
  queryFn: () => api<Collection[]>(`/documents/${documentId}/collections`),
});
