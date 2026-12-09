// Thin fetch wrapper over the Flask API. The browser holds only the user's own access token;
// authorization is always enforced server-side.

export class ApiError extends Error {
  status: number;
  code: string;
  requestId: string | null;
  details: unknown;

  constructor(status: number, code: string, message: string, requestId: string | null, details?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ?? "";

type TokenProvider = () => Promise<string | null>;
let tokenProvider: TokenProvider = async () => null;
let orgId: string | null = null;
let onUnauthorized: () => void = () => {};

export function configureClient(opts: { getToken: TokenProvider; onUnauthorized: () => void }) {
  tokenProvider = opts.getToken;
  onUnauthorized = opts.onUnauthorized;
}
export function setActiveOrg(id: string | null) {
  orgId = id;
}

export function newRequestId(): string {
  return (globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`).replace(/[^A-Za-z0-9-]/g, "");
}

export async function parseError(res: Response): Promise<ApiError> {
  let body: { error?: { code?: string; message?: string; request_id?: string; details?: unknown } } = {};
  try {
    body = await res.json();
  } catch {
    /* non-JSON error (proxy, network appliance) */
  }
  const e = body.error ?? {};
  const fallback = res.status === 0 ? "Network error" : `Request failed (${res.status})`;
  return new ApiError(res.status, e.code ?? "http_error", e.message ?? fallback, e.request_id ?? res.headers.get("X-Request-ID"), e.details);
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  form?: FormData;
  idempotencyKey?: string;
  auth?: boolean;
  signal?: AbortSignal;
}

export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { "X-Request-ID": newRequestId(), Accept: "application/json" };
  if (opts.auth !== false) {
    const token = await tokenProvider();
    if (token) headers.Authorization = `Bearer ${token}`;
    if (orgId) headers["X-Org-Id"] = orgId;
  }
  if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, { method: opts.method ?? (body ? "POST" : "GET"), headers, body, signal: opts.signal, credentials: "omit" });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError(0, "network_error", "The server could not be reached. Check your connection and retry.", null);
  }
  if (!res.ok) {
    const error = await parseError(res);
    if (res.status === 401) onUnauthorized();
    throw error;
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** An error whose message was written for the person using the app and is safe to show as is. */
export class UserError extends Error {
  constructor(
    message: string,
    readonly code?: string,
  ) {
    super(message);
    this.name = "UserError";
  }
}

export function friendlyMessage(err: unknown): string {
  if (err instanceof UserError) return err.message;
  if (err instanceof ApiError) {
    switch (err.code) {
      case "version_conflict":
        return "Someone else changed this record. The latest version has been loaded; please review and retry.";
      case "rate_limited":
        return "Too many requests. Wait a moment and try again.";
      case "account_pending":
        return "Your account is awaiting approval by an administrator.";
      case "account_disabled":
        return "Your account is disabled. Contact your administrator.";
      case "forbidden":
        return "You do not have permission to do that.";
      default:
        return err.message;
    }
  }
  return "Something went wrong. Please retry.";
}

export const fmtHa = (m2: number) => `${(m2 / 10_000).toLocaleString(undefined, { maximumFractionDigits: 2 })} ha`;
export const fmtDate = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString() : "—");
