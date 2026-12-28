/** Why a certified answer isn't being served, in the words a curator sees. */
export const REVIEW_REASON: Record<"changed" | "replaced" | "overdue", string> = {
  changed: "A passage it cites has changed.",
  replaced: "A source document has been replaced.",
  overdue: "A review date has passed.",
};
