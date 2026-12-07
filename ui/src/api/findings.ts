// Types and the TanStack Query hook for the findings endpoint (the Brief screen). Mirrors
// src/winad/api/routes/findings.py and analysis/findings.py.

import { useQuery } from "@tanstack/react-query";
import { apiGet } from "./client";
import type { SessionRef } from "./core";

export type FindingSeverity = "critical" | "warn" | "info" | "insight";
export type Confidence = "hook" | "network" | "inferred";

export interface Evidence {
  /** The number the finding states (its unit is in `label`). */
  count: number;
  label: string;
  /** Where the count came from: network, hook, console, capture, or "network + console". */
  source: string;
  /** A query in the filter language that lists the request rows behind it (null: none). */
  query: string | null;
  /** How many request rows the query returns in this session. */
  rows: number | null;
  /** The request row id when the query returns exactly one row. */
  row: number | null;
  /** True when `rows` are exactly the `count` stated (hook counts never are). */
  exact: boolean;
  /** What the rows are, when they are not the count itself. */
  note: string | null;
  query_errors: { term: string; reason: string }[];
  console?: { errors: number; cors?: number; messages?: { text: string; count: number }[] };
}

export interface MoneyAmount {
  currency: string;
  value: number;
  upper_bound: boolean;
}

export interface Impact {
  wasted_requests?: number;
  auctions_affected?: number;
  auctions_share?: number | null; // 0..1
  latency_ms?: number | null;
  value_at_risk?: MoneyAmount[];
  bidders?: number;
  bidders_share?: number | null;
}

export interface Finding {
  id: string; // rule:subject, the mute key
  rule: string;
  severity: FindingSeverity;
  subject: string;
  title: string;
  detail: string;
  evidence: Evidence;
  impact: Impact;
  confidence: Confidence;
  next_action: string;
  flags: string[];
  items: Record<string, unknown>[];
  /** The auction the finding points at (e.g. the top late bid's), for the Auctions screen. */
  auction?: string | null;
}

export interface Kpi {
  label: string;
  value: number | null;
  unit: string; // "%", "obs." or ""
  of: number | null;
  currency: string | null;
  source: "hook" | "network" | null;
  note: string;
  /** A filter to apply when the tile is clicked, and the screen to open. */
  query: string | null;
  screen: string | null;
  baseline: number | null;
  delta: number | null;
  delta_unit?: string; // "pt" for rates
}

export type KpiKey =
  | "auctions"
  | "bid_rate"
  | "win_rate"
  | "timeout_rate"
  | "rendered"
  | "viewable"
  | "observed_ecpm"
  | "observed_value_per_hour";

export interface Baseline {
  session_id: number;
  label: string | null;
  profile: string;
  started_at: number;
  prebid_versions: string[];
  auto: boolean;
}

export interface TopBidders {
  basis: "observed_value" | "wins" | "bids" | null;
  currency: string | null;
  total: number;
  rendered_wins: number;
  items: { vendor: string; value: number; share: number | null; count: number; others?: boolean }[];
}

export interface TopAdvertisers {
  basis: "wins" | "bids" | null;
  items: { domain: string; wins: number; bids: number; via: string[]; buyers: string[] }[];
}

export interface Change {
  kind: string; // bidder, ad unit, host, ID, Prebid
  added: string[];
  removed: string[];
  added_total: number;
  removed_total: number;
}

export interface CaptureHealth {
  late_attaches: number;
  partial_rows: number;
  dropped_writes: number;
  pause_median_ms: number | null;
  pause_p95_ms: number | null;
  hooks: boolean;
  bid_pages: number;
  bid_pages_without_hooks: number;
}

export interface Verdict {
  headline: string;
  lead: string;
  tone: "crit" | "warn" | "ok";
  detail: string;
  trust: { level: string; reasons: string[] };
}

export interface FindingsResponse {
  session_id: number;
  verdict: Verdict;
  counts: Record<FindingSeverity, number>;
  findings: Finding[];
  kpis: Record<KpiKey, Kpi>;
  baseline: Baseline | null;
  top_bidders: TopBidders;
  top_advertisers: TopAdvertisers;
  changes: Change[];
  health: CaptureHealth;
}

/** How often the Brief refreshes its findings while the session is live, in ms. */
export const FINDINGS_POLL_MS = 10_000;

/** Findings for a session. `baseline`: a session id, "none", or null for the default
 * (the previous session with the same profile). While `live` they are recomputed every
 * `pollMs` (default 10 s). The server rebuilds them from the whole session on each change, so
 * a caller that only shows badge counts should pass a long `pollMs`. */
export function useFindings(
  session: SessionRef | null,
  opts?: { baseline?: number | "none" | null; live?: boolean; pollMs?: number },
) {
  const baseline = opts?.baseline ?? null;
  return useQuery({
    queryKey: ["findings", session, baseline],
    queryFn: ({ signal }) =>
      apiGet<FindingsResponse>(`/api/sessions/${session}/findings`, { baseline: baseline ?? undefined }, { signal }),
    enabled: session !== null,
    staleTime: 30_000,
    refetchInterval: opts?.live ? (opts.pollMs ?? FINDINGS_POLL_MS) : false,
  });
}
