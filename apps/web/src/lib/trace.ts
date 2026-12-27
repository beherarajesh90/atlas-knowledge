import type { ResearchStep } from "../api/types";

const LIMITS: Record<string, string> = {
  calls: "Reached the limit on steps, so it answered from what it had.",
  time: "Reached the time limit, so it answered from what it had.",
  tokens: "Reached the limit on text sent to the model, so it answered from what it had.",
};

function passages(found: number | null): string {
  if (found === null) return "";
  if (found === 0) return ", nothing new";
  return `, ${found} new ${found === 1 ? "passage" : "passages"}`;
}

/** One step of a researched answer in words. Queries and titles come from the model and from
 * documents, so the result is only ever shown as plain text. */
export function describeStep(step: ResearchStep): string {
  switch (step.tool) {
    case "search":
      return `Searched for “${step.detail}”${passages(step.found)}`;
    case "read_more":
      return `Read on around ${step.n ? `source ${step.n}` : `“${step.detail}”`}${passages(step.found)}`;
    case "list_documents":
      return `Listed documents matching “${step.detail}”, ${step.found ?? 0} found`;
    case "calculate":
      return `Calculated ${step.detail}`;
    case "limit":
      return LIMITS[step.detail] ?? "Reached a limit, so it answered from what it had.";
    case "failed":
      return "Research didn’t work, so this was answered from one search.";
    default:
      return step.tool;
  }
}
