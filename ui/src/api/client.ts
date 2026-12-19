// Fetch wrapper for the YieldScope API.
//
// Auth: in the built app, `winad ui` opens /?token=..., the server sets an HttpOnly cookie
// and the browser sends it on every /api call; nothing to do here. In dev, the Vite proxy
// adds the header (WINAD_UI_TOKEN), or a `?token=` on the dev page is kept in
// sessionStorage and sent as X-WinAd-Token.

const TOKEN_KEY = "winad.token";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }

  get unauthorized(): boolean {
    return this.status === 401;
  }
}

function storage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export function getToken(): string | null {
  try {
    return storage()?.getItem(TOKEN_KEY) ?? null;
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    const s = storage();
    if (!s) return;
    if (token) s.setItem(TOKEN_KEY, token);
    else s.removeItem(TOKEN_KEY);
  } catch {
    // storage blocked: the cookie still works
  }
}

/** Take a `?token=` from the page URL (dev server), keep it, and drop it from the address
 * bar. Returns the token found, if any. */
export function bootstrapToken(loc: Location = window.location, hist: History = window.history): string | null {
  const params = new URLSearchParams(loc.search);
  const token = params.get("token");
  if (!token) return null;
  setToken(token);
  params.delete("token");
  const search = params.toString();
  hist.replaceState(hist.state, "", `${loc.pathname}${search ? `?${search}` : ""}${loc.hash}`);
  return token;
}

export type Params = Record<string, string | number | boolean | null | undefined>;

export function apiUrl(path: string, params?: Params): string {
  const url = path.startsWith("/api/") ? path : `/api/${path.replace(/^\/+/, "")}`;
  if (!params) return url;
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    qs.set(key, String(value));
  }
  const s = qs.toString();
  return s ? `${url}?${s}` : url;
}

export async function apiGet<T>(path: string, params?: Params, init?: { signal?: AbortSignal }): Promise<T> {
  return apiRequest<T>("GET", path, params, undefined, init);
}

export async function apiPost<T>(path: string, body?: unknown, init?: { signal?: AbortSignal }): Promise<T> {
  return apiRequest<T>("POST", path, undefined, body, init);
}

export async function apiPut<T>(path: string, body?: unknown, init?: { signal?: AbortSignal }): Promise<T> {
  return apiRequest<T>("PUT", path, undefined, body, init);
}

export async function apiDelete<T>(path: string, init?: { signal?: AbortSignal }): Promise<T> {
  return apiRequest<T>("DELETE", path, undefined, undefined, init);
}

async function apiRequest<T>(
  method: string,
  path: string,
  params: Params | undefined,
  body: unknown,
  init?: { signal?: AbortSignal },
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const token = getToken();
  if (token) headers["X-WinAd-Token"] = token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(apiUrl(path, params), {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: init?.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError(0, "network", "Cannot reach the YieldScope server. Is `winad ui` still running?");
  }
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!res.ok) {
    const err = (data ?? {}) as { error?: string; message?: string };
    throw new ApiError(res.status, err.error ?? "http_error", err.message ?? `${res.status} ${res.statusText}`);
  }
  return data as T;
}

/** URL of a stored blob. Only ever used as an <img> src for image blobs (SVG included: the
 * server serves SVG as an image only to <img> loads; a navigation or frame gets a download).
 * Never use it as an iframe, object or embed src, or fetch it to inline the markup. */
export function blobUrl(sha256: string): string {
  return `/api/blobs/${encodeURIComponent(sha256)}`;
}
