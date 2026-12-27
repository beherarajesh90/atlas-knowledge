import { getAccessToken, signOutLocal } from "../auth/auth";

export class ApiError extends Error {
  status: number;
  code: string;
  requestId: string | null;
  constructor(status: number, code: string, message: string, requestId: string | null) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

let activeTenant: string | null = null;
export function setActiveTenant(id: string | null): void {
  activeTenant = id;
}

interface Options {
  method?: string;
  body?: unknown;
  /** Skip the X-Tenant-ID header, for calls that happen before a workspace is chosen. */
  noTenant?: boolean;
}

/** The server said no: not there, or not for this person. Anything else may pass if tried again. */
export const isRefused = (error: unknown) => error instanceof ApiError && (error.status === 403 || error.status === 404);

/** Headers every API call needs. Streaming calls build their own request, so they share this. */
export async function authHeaders(): Promise<Record<string, string>> {
  const token = await getAccessToken();
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (activeTenant) headers["X-Tenant-ID"] = activeTenant;
  return headers;
}

/** Turn a problem+json error body into an ApiError. */
export function problemToError(status: number, data: unknown, requestId: string | null): ApiError {
  const p = (data ?? {}) as { code?: string; detail?: string; title?: string; request_id?: string };
  return new ApiError(status, p.code ?? "error", p.detail || p.title || "The request failed.", p.request_id ?? requestId);
}

/** Send one request. Ends the session on 401 and turns a failed connection into an ApiError. */
async function send(path: string, opts: Options): Promise<Response> {
  const token = await getAccessToken();
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (activeTenant && !opts.noTenant) headers["X-Tenant-ID"] = activeTenant;
  const isForm = opts.body instanceof FormData;
  // For form uploads the browser sets the multipart boundary itself.
  if (opts.body !== undefined && !isForm) headers["Content-Type"] = "application/json";

  let resp: Response;
  try {
    resp = await fetch(`/api/v1${path}`, {
      method: opts.method ?? "GET",
      headers,
      body: opts.body === undefined ? undefined : isForm ? (opts.body as FormData) : JSON.stringify(opts.body),
    });
  } catch {
    throw new ApiError(0, "network", "Cannot reach the server. Check your connection and try again.", null);
  }
  if (resp.status === 401) {
    await signOutLocal();
    throw new ApiError(401, "unauthorized", "Your session ended. Sign in again.", null);
  }
  return resp;
}

/** The bytes of a file. The viewer draws them; they are never given to the browser as a page. */
export async function apiBytes(path: string): Promise<ArrayBuffer> {
  const resp = await send(path, {});
  if (!resp.ok) throw problemToError(resp.status, await resp.json().catch(() => null), resp.headers.get("x-request-id"));
  return resp.arrayBuffer();
}

export async function api<T>(path: string, opts: Options = {}): Promise<T> {
  const resp = await send(path, opts);
  if (resp.status === 204) return undefined as T;
  const data: unknown = await resp.json().catch(() => null);
  if (!resp.ok) throw problemToError(resp.status, data, resp.headers.get("x-request-id"));
  return data as T;
}
