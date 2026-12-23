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

export async function api<T>(path: string, opts: Options = {}): Promise<T> {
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
  if (resp.status === 204) return undefined as T;
  const data: unknown = await resp.json().catch(() => null);
  if (!resp.ok) {
    const p = (data ?? {}) as { code?: string; detail?: string; title?: string; request_id?: string };
    throw new ApiError(
      resp.status,
      p.code ?? "error",
      p.detail || p.title || "The request failed.",
      p.request_id ?? resp.headers.get("x-request-id"),
    );
  }
  return data as T;
}
