// Types and hooks for the live area (U2). Mirrors src/winad/api/routes/live.py (SSE stream
// and bidder snapshot), src/winad/capture/bus.py (event payloads, bidder rows, meters) and
// src/winad/api/routes/capture.py (capture control).

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiGet, apiPost, apiUrl } from "./client";
import type { QueryEcho, RequestPage, Session, SessionRef } from "./core";

export type BidderState = "healthy" | "slow" | "silent" | "buyer_only" | "unknown";

export interface MoneyAmount {
  currency: string;
  value: number;
}

/** One row of the Live bidder table (BidderBoard.row in capture/bus.py). */
export interface BidderRow {
  bidder: string;
  category: string | null;
  path: "client" | "s2s" | "both" | null;
  req: number;
  net_req: number;
  slots: number;
  open: number;
  bids: number | null; // null: no hook events for this bidder (network only)
  no_bids: number | null;
  bid_rate: number | null; // percent of bid slots
  won: number | null;
  timeouts: number | null;
  errors: number;
  median_ms: number | null;
  p95_ms: number | null;
  latency_source: "network" | "hook" | null;
  last_cpm: number | null;
  max_cpm: number | null;
  currency: string | null;
  obs: MoneyAmount[];
  obs_value: number | null;
  obs_currency: string | null;
  rendered: number;
  bought: number;
  spark: number[]; // bids per bucket, 60 buckets over meters.spark_span_s
  state: BidderState;
  last_row: number | null;
  last_t: number | null;
  /** Named by a raw bidder code no rule maps to a vendor (map it in Admin). */
  unmapped?: boolean;
}

export interface Meters {
  duration_s: number;
  auctions: number;
  auctions_per_min: number | null;
  refresh_gap_median_s: number | null;
  bids: number;
  slots: number;
  requests: number;
  bid_rate: number | null;
  in_flight: number;
  in_flight_source: "network" | "hooks";
  timeouts: number;
  timeout_rate: number | null;
  top_timeout: { bidder: string; timeouts: number } | null;
  observed: (MoneyAmount & { per_hour: number | null })[];
  rendered_wins: number;
  gam_renders: number;
  running_auction: {
    auction_id: string;
    asked: number;
    answered: number;
    elapsed_ms: number | null;
    timeout_ms: number | null;
  } | null;
  spark_span_s: number;
  hooks: boolean;
}

export interface LiveSessionInfo {
  id: number;
  label: string | null;
  profile: string;
  started_at: number;
  ended_at: number | null;
  end_reason: string | null;
  live: boolean;
}

export interface RequestEvent {
  kind: "request";
  t: number | null;
  row: number | null;
  run_id: number;
  request_id: string;
  seq: number;
  vendor: string | null;
  category: string | null;
  host: string | null;
  method: string | null;
  url: string;
  type: string | null;
  status: number | null;
  outcome: string | null;
  failed: boolean;
  canceled: boolean;
  ms: number | null;
  size: number | null;
  ad_context: boolean;
  error: string | null;
}

export interface RequestStartEvent {
  kind: "request_start";
  t: number | null;
  run_id: number;
  request_id: string;
  vendor: string | null;
  category: string | null;
  host: string | null;
  method: string | null;
  url: string;
  type: string | null;
  ad_context: boolean;
}

export interface AdEvent {
  kind: "ad_event";
  t: number | null;
  row: number | null;
  run_id: number;
  library: string;
  type: string;
  auction_id: string | null;
  ad_unit: string | null;
  bidder: string | null;
  vendor: string | null;
  cpm: number | null;
  currency: string | null;
  size: string | null;
  media_type: string | null;
  source: string | null;
  ttr: number | null;
  status: string | null;
  ad_id: string | null;
  slots: number | null;
  timeout: number | null;
  backfill: boolean;
  /** A `winad` `hookDropped` stub: why capture could not keep the event, and what it was. */
  dropped?: { reason?: string; bytes?: number; lib?: string; type?: string };
  /** What capture cut from an oversized hook event. */
  truncated?: { original_bytes?: number; limit_bytes?: number; fields?: string[] };
}

export interface ConsoleEvent {
  kind: "console";
  t: number | null;
  row: number | null;
  run_id: number;
  level: string | null;
  source: string | null;
  text: string;
  url: string | null;
}

/** An event shown in the tail (request completions, hook events, console errors). */
export type TailEvent = RequestEvent | AdEvent | ConsoleEvent;

export interface Hello {
  source: "bus" | "poll" | "store";
  session: LiveSessionInfo;
  live: boolean;
  query: QueryEcho;
  interval: number;
}

export interface BoardView {
  now: number;
  rows: BidderRow[];
  meters: Meters;
}

export interface Snapshot extends BoardView {
  session_id: number;
  live: boolean;
  final: boolean;
  events: TailEvent[];
}

export interface Tick extends BoardView {
  live: boolean;
  counters: Record<string, number>;
  dropped: number;
  idle_s: number | null;
}

export interface EndEvent {
  session_id: number;
  reason: string | null;
}

/** Events of the SSE stream, by `event:` name. */
export type StreamMessage =
  | { event: "hello"; data: Hello }
  | { event: "snapshot"; data: Snapshot }
  | { event: "tick"; data: Tick }
  | { event: "end"; data: EndEvent }
  | { event: "request"; data: RequestEvent }
  | { event: "request_start"; data: RequestStartEvent }
  | { event: "ad_event"; data: AdEvent }
  | { event: "console"; data: ConsoleEvent }
  | { event: "run" | "session" | "target"; data: Record<string, unknown> };

export const STREAM_EVENTS = [
  "hello",
  "snapshot",
  "tick",
  "end",
  "request",
  "request_start",
  "ad_event",
  "console",
  "run",
  "session",
  "target",
] as const;

export function streamUrl(session: SessionRef | null, q: string): string {
  return apiUrl("live/stream", { session: session ?? undefined, q });
}

export interface CaptureStatus {
  state: "idle" | "running" | "analysing" | "ended" | "error";
  running: boolean;
  session_id: number | null;
  profile?: string | null;
  label?: string | null;
  started_at?: number | null;
  elapsed_s?: number | null;
  result?: { session_id: number; reason: string; runs: number } | null;
  error?: string | null;
  messages?: { t: number; text: string }[];
}

export const liveKeys = {
  capture: ["capture-status"] as const,
  bidders: (s: SessionRef, q: string) => ["live-bidders", s, q] as const,
  liveSessions: ["live-sessions"] as const,
};

export function useCaptureStatus() {
  return useQuery({
    queryKey: liveKeys.capture,
    queryFn: ({ signal }) => apiGet<CaptureStatus>("capture/status", undefined, { signal }),
    refetchInterval: (query) => {
      const state = query.state.data?.state;
      if (state === "running" || state === "analysing") return 2000;
      // After a failed poll, look again soon: this is the shell's heartbeat (app/serverStatus.ts).
      return query.state.status === "error" ? 3000 : 10000;
    },
  });
}

export function useCaptureControl() {
  const client = useQueryClient();
  const refresh = () => {
    void client.invalidateQueries({ queryKey: liveKeys.capture });
    void client.invalidateQueries({ queryKey: ["sessions"] });
  };
  return {
    start: async (profile: string, label: string | null): Promise<CaptureStatus> => {
      try {
        return await apiPost<CaptureStatus>("capture/start", { profile, label });
      } finally {
        refresh();
      }
    },
    stop: async (): Promise<CaptureStatus> => {
      try {
        return await apiPost<CaptureStatus>("capture/stop");
      } finally {
        refresh();
      }
    },
  };
}

export interface AppProfile {
  name: string;
  display_name: string;
}

/** The apps a capture can start (built-in profiles plus the user's own). */
export function useProfiles() {
  return useQuery({
    queryKey: ["capture-profiles"],
    queryFn: ({ signal }) => apiGet<{ items: AppProfile[] }>("capture/profiles", undefined, { signal }),
    select: (d) => d.items,
    staleTime: 60_000,
  });
}

/** Sessions, refreshed every 5 s: lets an ended Live screen offer a newer live session. */
export function useLiveSessions(enabled: boolean) {
  return useQuery({
    queryKey: liveKeys.liveSessions,
    queryFn: ({ signal }) => apiGet<{ items: Session[] }>("sessions", undefined, { signal }),
    select: (d) => d.items.filter((s) => s.live),
    refetchInterval: 5000,
    enabled,
  });
}

/** The snapshot without the stream (after the fact, or when EventSource is unavailable). */
export function useLiveBidders(session: SessionRef | null, q: string, enabled = true) {
  return useQuery({
    queryKey: liveKeys.bidders(session ?? "latest", q),
    queryFn: ({ signal }) =>
      apiGet<BoardView & { session_id: number; live: boolean; source: string; query: QueryEcho }>(
        `sessions/${session}/live/bidders`,
        { q },
        { signal },
      ),
    enabled: enabled && session !== null,
  });
}

/** The stored row of the newest bid request for a bidder (for Enter on a bidder row). */
export async function latestBidRequestRow(session: SessionRef, bidder: string): Promise<number | null> {
  const name = bidder.includes(" ") || bidder.includes(",") ? `"${bidder.replace(/"/g, "")}"` : bidder;
  const page = await apiGet<RequestPage>(`sessions/${session}/requests`, {
    q: `vendor:${name} cat:ssp,prebid_server`,
    sort: "-time",
    limit: 1,
  });
  return page.items[0]?.id ?? null;
}
