import { ApiError, authHeaders, problemToError } from "./client";
import { signOutLocal } from "../auth/auth";
import { parseBlock, type Block } from "./sse";
import type { ScopeRequest } from "../lib/scope";
import type { AnswerMode, AnswerSource, MessageStatus, ResearchStep } from "./types";

export interface DoneEvent {
  message_id: string;
  conversation_id: string;
  status: MessageStatus;
  text: string;
  citations: number[];
  withheld: boolean;
}

export interface StreamHandlers {
  onMeta: (conversationId: string) => void;
  onSources: (sources: AnswerSource[]) => void;
  onStatus: (state: string) => void;
  onStep: (step: ResearchStep) => void;
  onDelta: (text: string) => void;
  onDone: (done: DoneEvent) => void;
  onError: (code: string, message: string) => void;
}

/** Ask a question and read the answer as it is written. fetch is used because EventSource cannot
 * send a POST body, the bearer token or the workspace header. Aborting stops the request, and the
 * server records the answer as cancelled. */
export async function streamAnswer(
  body: { question: string; conversation_id?: string; mode?: AnswerMode; scope?: ScopeRequest; skip_certified?: boolean; gap_notice?: boolean },
  h: StreamHandlers,
  signal: AbortSignal,
): Promise<void> {
  const headers = { ...(await authHeaders()), "Content-Type": "application/json", Accept: "text/event-stream" };
  let resp: Response;
  try {
    resp = await fetch("/api/v1/answers/stream", { method: "POST", headers, body: JSON.stringify(body), signal });
  } catch (err) {
    if (signal.aborted) return;
    throw new ApiError(0, "network", "Cannot reach the server. Check your connection and try again.", null);
  }
  if (resp.status === 401) {
    await signOutLocal();
    throw new ApiError(401, "unauthorized", "Your session ended. Sign in again.", null);
  }
  if (!resp.ok || !resp.body) {
    const data: unknown = await resp.json().catch(() => null);
    throw problemToError(resp.status, data, resp.headers.get("x-request-id"));
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finished = false;
  const dispatch = (b: Block) => {
    const d = b.data as Record<string, unknown>;
    switch (b.event) {
      case "meta":
        h.onMeta(d.conversation_id as string);
        break;
      case "sources":
        h.onSources((d.sources as Omit<AnswerSource, "cited">[]).map((s) => ({ ...s, cited: false })));
        break;
      case "status":
        h.onStatus(d.state as string);
        break;
      case "step":
        h.onStep({ ...(d as unknown as ResearchStep), n: null });
        break;
      case "delta":
        h.onDelta(d.text as string);
        break;
      case "done":
        finished = true;
        h.onDone(d as unknown as DoneEvent);
        break;
      case "error":
        finished = true;
        h.onError(d.code as string, d.message as string);
        break;
    }
  };
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let idx: number;
      while ((idx = buffer.indexOf("\n\n")) >= 0) {
        const block = parseBlock(buffer.slice(0, idx));
        buffer = buffer.slice(idx + 2);
        if (block) dispatch(block);
      }
    }
  } catch {
    if (signal.aborted) return;
  } finally {
    reader.releaseLock();
  }
  if (!finished && !signal.aborted) h.onError("connection_lost", "The connection closed before the answer finished.");
}
