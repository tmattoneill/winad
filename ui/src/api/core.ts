// Types and TanStack Query hooks for the U0 core endpoints: sessions, summary, requests and
// request detail. Mirrors src/winad/api/routes/sessions.py and requests.py.

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { apiGet } from "./client";
import { dedupePages, liveListInterval } from "./pages";

/** How long an opened request counts as fresh, in ms. */
const REQUEST_DETAIL_STALE_MS = 30_000;

/** How often the session list refreshes while the tab is visible, in ms. A capture that ends or
 * starts in another process (`winad capture` in a terminal) shows up in the picker without a
 * reload. The server keeps the numbers of ended sessions in a cache, so a poll is cheap. */
export const SESSIONS_POLL_MS = 15_000;

export type SessionRef = number | "latest";

export interface Session {
  id: number;
  label: string | null;
  profile: string;
  /** The app captured, as its profile names it ("Medal", "Chrome"). */
  app: string;
  started_at: number;
  ended_at: number | null;
  end_reason: string | null;
  live: boolean;
  minutes: number | null;
  runs: number;
  requests: number;
  ad_requests: number;
  ad_context_requests: number;
  prebid_versions: string[];
  /** Browser version of the newest run, e.g. "Chrome/152.0.7977.167". */
  browser: string | null;
  /** Hosts of the pages loaded in a top-level tab or window, in the order first visited. */
  sites: string[];
}

/** A site visited: top-level page loads on one host (redirect hops not counted). */
export interface SiteVisit {
  host: string;
  visits: number;
  first_seen: number;
  first_url: string;
}

export interface RunInfo {
  id: number;
  started_at: number;
  ended_at: number | null;
  end_reason: string | null;
  app_version: string | null;
  browser: string | null;
}

export interface MoneyValue {
  currency: string;
  value: number; // observed Prebid value in currency units (sum of CPM / 1000)
  wins: number; // rendered wins with a price
  ecpm: number | null; // per rendered win, CPM
  per_hour: number | null;
}

export interface Summary {
  session: Omit<Session, "minutes" | "runs" | "requests" | "ad_requests" | "ad_context_requests" | "prebid_versions" | "browser" | "sites"> & {
    runs: RunInfo[];
  };
  duration_s: number;
  requests: number;
  ad_requests: number;
  ad_share: number | null; // percent
  ad_context_requests: number;
  failed_requests: number;
  console_errors: number;
  prebid_versions: string[];
  sites: SiteVisit[];
  hook_events: number;
  /** As the Auctions screen counts them: hook auctions plus ones inferred from traffic in runs
   * without Prebid hooks. */
  auctions: number;
  auctions_hook: number;
  auctions_inferred: number;
  bids: number;
  bids_source: "hook" | "network" | null;
  network_bids: number;
  wins: number;
  rendered: number;
  observed_value: {
    label: string;
    note: string;
    rendered_wins: number;
    values: MoneyValue[];
  };
}

export interface RequestRow {
  id: number;
  run_id: number;
  request_id: string;
  hop: number;
  kind: string;
  wall_time: number | null;
  method: string | null;
  url: string;
  host: string | null;
  path: string;
  resource_type: string | null;
  vendor: string | null;
  category: string | null;
  status: number | null;
  status_text: string | null;
  mime_type: string | null;
  duration_ms: number | null;
  encoded_data_length: number | null;
  outcome: string | null;
  canceled: boolean;
  error_text: string | null;
  ad_context: boolean;
  partial: boolean;
  from_disk_cache: boolean;
  from_memory_cache: boolean;
  failed: boolean;
}

export interface QueryError {
  term: string;
  reason: string;
}

export interface QueryEcho {
  q: string;
  terms: string[];
  errors: QueryError[];
}

export interface RequestPage {
  session_id: number;
  items: RequestRow[];
  total: number;
  next_cursor: string | null;
  query: QueryEcho;
}

export interface Body {
  mime_type: string | null;
  size: number | null;
  sha256: string | null;
  blob_sha256: string | null;
  truncated: boolean;
  error: string | null;
  is_image: boolean;
  encoding: "text" | "base64" | "none";
  text: string | null;
  base64: string | null;
  clipped: boolean;
}

export interface HeaderSet {
  headers: Record<string, string> | null;
  extra: Record<string, unknown> | null;
}

export interface ConsoleLine {
  id: number;
  kind: string;
  level: string | null;
  source: string | null;
  text: string | null;
  url: string | null;
  line: number | null;
  col: number | null;
  stack: unknown;
  wall_time: number | null;
  truncated: boolean;
}

export interface RedirectHop {
  id: number;
  hop: number;
  seq: number;
  method: string | null;
  url: string;
  status: number | null;
  redirect_url: string | null;
  duration_ms: number | null;
}

/** CDP Network.ResourceTiming: times in ms relative to requestTime; -1 when not applicable. */
export interface ResourceTiming {
  requestTime?: number;
  dnsStart?: number;
  dnsEnd?: number;
  connectStart?: number;
  connectEnd?: number;
  sslStart?: number;
  sslEnd?: number;
  sendStart?: number;
  sendEnd?: number;
  receiveHeadersStart?: number;
  receiveHeadersEnd?: number;
  [key: string]: number | undefined;
}

export interface RequestDetail {
  request: RequestRow & {
    session_id: number;
    seq: number;
    cdp_session_id: string | null;
    frame_id: string | null;
    document_url: string | null;
    timing: ResourceTiming | null;
    initiator: unknown;
    security: unknown;
    cors_error: unknown;
    protocol: string | null;
    remote_ip: string | null;
    remote_port: number | null;
    data_length: number | null;
    blocked_reason: string | null;
    redirect_url: string | null;
    has_post_data: boolean;
    request_body_size: number | null;
    start_ts: number | null;
    response_ts: number | null;
    end_ts: number | null;
    [key: string]: unknown;
  };
  target: { type: string | null; url: string | null; title: string | null } | null;
  headers: {
    request: { main?: HeaderSet; raw?: HeaderSet };
    response: { main?: HeaderSet; raw?: HeaderSet };
  };
  bodies: { request: Body | null; response: Body | null };
  parsed: { parser: string; version: number; data: unknown }[];
  console: ConsoleLine[];
  redirects: RedirectHop[];
  websocket_frames: number | null;
}

export const keys = {
  sessions: ["sessions"] as const,
  summary: (s: SessionRef) => ["summary", s] as const,
  requests: (s: SessionRef, q: string, sort: string, run: number | null) => ["requests", s, q, sort, run] as const,
  request: (row: number) => ["request", row] as const,
};

export function useSessions() {
  return useQuery({
    queryKey: keys.sessions,
    queryFn: ({ signal }) => apiGet<{ items: Session[] }>("sessions", undefined, { signal }),
    select: (d) => d.items,
    refetchInterval: SESSIONS_POLL_MS,
    refetchOnWindowFocus: true,
  });
}

/** Session summary. Every caller shares one cached query; it refreshes every 3 s while the
 * session has no end (live). */
export function useSummary(session: SessionRef | null) {
  return useQuery({
    queryKey: keys.summary(session ?? "latest"),
    queryFn: ({ signal }) => apiGet<Summary>(`sessions/${session}/summary`, undefined, { signal }),
    enabled: session !== null,
    refetchInterval: (query) => (query.state.data?.session.live ? 3000 : false),
  });
}

/** True while the session has no end. Reads the summary every screen shares, so it costs no
 * request of its own. */
export function useSessionLive(session: SessionRef | null): boolean {
  return useSummary(session).data?.session.live ?? false;
}

/** Requests, paged. While the session is live the loaded pages refetch every few seconds, and a
 * row that a later page repeats (new rows pushed it down) shows once. */
export function useRequests(
  session: SessionRef | null,
  q: string,
  opts?: { sort?: string; run?: number | null; limit?: number },
) {
  const sort = opts?.sort ?? "time";
  const run = opts?.run ?? null;
  const live = useSessionLive(session);
  return useInfiniteQuery({
    queryKey: keys.requests(session ?? "latest", q, sort, run),
    queryFn: ({ pageParam, signal }) =>
      apiGet<RequestPage>(
        `sessions/${session}/requests`,
        { q, sort, run, cursor: pageParam, limit: opts?.limit ?? 200 },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    select: dedupePages,
    refetchInterval: (query) => liveListInterval(live, query.state.data?.pages.length ?? 0),
    enabled: session !== null,
    placeholderData: (data, previous) => previous?.queryKey[1] === session ? data : undefined,
  });
}

/** One request with its headers, bodies and parser output. The request itself never changes,
 * but analysis adds the parser output and rewrites the vendor after the capture ends, so an
 * opened request goes stale after a short while. The shell also invalidates it when a capture
 * or its analysis finishes (app/freshness.ts). */
export function useRequestDetail(row: number | null) {
  return useQuery({
    queryKey: keys.request(row ?? -1),
    queryFn: ({ signal }) => apiGet<RequestDetail>(`requests/${row}`, undefined, { signal }),
    enabled: row !== null,
    staleTime: REQUEST_DETAIL_STALE_MS,
  });
}
