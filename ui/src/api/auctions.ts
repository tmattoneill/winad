// Types and hooks for the auctions area (U4). Mirrors src/winad/api/routes/auctions.py and
// src/winad/analysis/auctions.py. Offsets (`*_ms`) are milliseconds from auctionInit (hook
// auctions) or from the first request of the burst (inferred auctions).

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { apiGet } from "./client";
import type { BidderBid, PriceStep } from "../components/prices";
import { useSessionLive, type QueryEcho, type SessionRef } from "./core";
import { LIVE_AUCTIONS_POLL_MS, dedupePages, liveListInterval } from "./pages";

/** Where a value came from (spec section 3). Hook values win over network values. */
export type Source = "hook" | "network" | "inferred";
export type Confidence = "hook" | "inferred";
export type Outcome = "won" | "bid" | "late" | "rejected" | "timeout" | "no_bid" | "error" | "no_response";
export type AuctionResult =
  | "viewable"
  | "rendered"
  | "lost_to_gam"
  | "unpriced"
  | "empty"
  | "open"
  | "no_bids"
  | "won_no_render"
  | "no_render"
  | "no_gam"
  | "inferred";

export interface UnitRef {
  code: string | null;
  gpt_path: string | null;
  refresh_index: number | null;
  refresh_count: string | null;
}

export interface Price {
  cpm: number | null;
  currency: string | null;
  bidder?: string | null;
  source: Source;
}

export interface AuctionRow {
  id: string;
  n: number;
  confidence: Confidence;
  run_id: number;
  time: number;
  duration_ms: number | null;
  timeout_ms: number | null;
  ad_units: UnitRef[];
  asked: number;
  responded: number;
  bids: number;
  timed_out: number | null;
  late: number | null;
  top_bid: Price | null;
  winner: Price | null;
  wins: number;
  gam: boolean;
  rendered: boolean | null;
  viewable: boolean | null;
  result: AuctionResult;
  bidders: string[];
  vendors: string[];
}

export interface AuctionPage {
  session_id: number;
  items: AuctionRow[];
  total: number;
  next_cursor: string | null;
  counts: { auctions: number; hook: number; inferred: number; wins: number };
  query: QueryEcho;
}

export interface Bid {
  cpm: number | null;
  currency: string | null;
  size: string | null;
  media: string | null;
  unit?: string | null;
  seat?: string | null;
  t_ms?: number | null;
  ttr_ms?: number | null;
  ad_id?: string | null;
  adomain: string[];
  buyers?: string[];
  dsp: string | null;
  deal_id: string | null;
  creative_id: string | null;
  late?: boolean;
  bidder?: string | null;
  source: Source;
  /** Hook bids only: the bidder's own bid, paired from its response (null when nothing
   * paired safely), and how the Prebid CPM relates to it (spec section 3). */
  bidder_bid?: BidderBid | null;
  price_step?: PriceStep | null;
  original_cpm?: number | null;
  original_currency?: string | null;
}

/** A network row placed on the auction's time axis; `row` opens it in the drawer. */
export interface ReqRef {
  row: number;
  host: string | null;
  method: string | null;
  status: number | null;
  failed: boolean;
  start_ms: number | null;
  end_ms: number | null;
  ms: number | null;
  source: Source;
  network_bids?: Bid[];
  network_no_bid?: boolean;
}

export interface Bidder {
  code: string;
  vendor: string | null;
  source: "client" | "s2s";
  units: string[];
  start_ms: number | null;
  end_ms: number | null;
  ms: number | null;
  outcome: Outcome;
  bids: Bid[];
  top: Bid | null;
  late_bid: Bid | null;
  won: boolean;
  no_bid_units: string[];
  timeout_units: string[];
  rejected: { reason: string | null; cpm: number | null; currency: string | null; unit: string | null }[];
  requests: ReqRef[];
  /** How the bid request(s) in `requests` were joined: the bidder's bidId in the body, the
   * auction id (Prebid TIDs) with the vendor, or vendor + time; "inferred" for the
   * network-only bidders of an inferred auction. Null when none was joined. */
  join: "bid_id" | "tid" | "transaction_id" | "vendor+time" | "inferred" | null;
  pbs_seat: boolean;
  source_of_values: Source;
}

export interface Seat {
  seat: string;
  vendor: string | null;
  ms: number | null;
  start_ms: number | null;
  end_ms: number | null;
  outcome: Outcome;
  bids: Bid[];
  hook_bid: Bid | null;
  hook_bidder: string | null;
  errors: string[];
  source: Source;
  /** How a hook bidder was placed on this call: by seat name, or by time when the
   * response names no seats. Null for seats only the network shows. */
  join?: "seat" | "time" | null;
}

export interface PbsCall extends ReqRef {
  seats: Seat[];
  seats_called: number;
  seats_bid: number;
  parsed: boolean;
  /** "tid": the call carries the auction id; "time": inside the auction's window. */
  join?: "tid" | "time";
}

export interface GamRef extends ReqRef {
  join: "hb_adid" | "unit+time" | "inferred";
  ad_unit: string | null;
  hb: Record<string, string>;
  refresh_count: string | null;
}

export interface AdUnit {
  code: string | null;
  media_types: string[];
  sizes: string[];
  gpt_path: string | null;
  targeting: Record<string, string> | null;
  slot_requested_ms: number | null;
  gam: GamRef | null;
  render: {
    t_ms: number | null;
    empty: boolean;
    size: string | null;
    advertiser_id: number | null;
    line_item_id: number | null;
    creative_id: number | null;
    backfill: boolean;
    source: Source;
  } | null;
  viewable: { t_ms: number | null; source: Source } | null;
  winner: Bid | null;
  prebid_render: { t_ms: number | null; ok: boolean; reason: string | null; source: Source } | null;
  refresh_index: number | null;
}

export interface Note {
  level: "crit" | "warn" | "info";
  text: string;
}

export interface Auction {
  id: string;
  n: number;
  confidence: Confidence;
  run_id: number;
  target: string;
  trigger?: string;
  time: number;
  end_time: number | null;
  ended: boolean;
  duration_ms: number | null;
  timeout_ms: number | null;
  prebid: { instance: string | null; version: string | null } | null;
  ad_units: AdUnit[];
  bidders: Bidder[];
  pbs: PbsCall[];
  not_requested: string[];
  summary: {
    asked: number;
    responded: number;
    bid: number;
    timed_out: number | null;
    late: number | null;
    rejected: number | null;
    top_bid: Bid | null;
    winners: Bid[];
    targeted?: { bidder: string | null; hb_pb: string | null; source: Source }[];
    gam: boolean;
    rendered: boolean | null;
    viewable: boolean | null;
    result: AuctionResult;
  };
  notes: Note[];
}

export interface AuctionDetail {
  session_id: number;
  auction: Auction;
  previous: { id: string; time: number } | null;
}

export const auctionKeys = {
  list: (s: SessionRef, q: string, sort: string, run: number | null) => ["auctions", s, q, sort, run] as const,
  detail: (s: SessionRef, id: string) => ["auction", s, id] as const,
};

/** Auctions, paged. While the session is live the loaded pages refetch every few seconds, and an
 * auction that a later page repeats (newer ones pushed it down) shows once. */
export function useAuctions(session: SessionRef | null, q: string, sort: string, run: number | null) {
  const live = useSessionLive(session);
  return useInfiniteQuery({
    queryKey: auctionKeys.list(session ?? "latest", q, sort, run),
    queryFn: ({ pageParam, signal }) =>
      apiGet<AuctionPage>(`sessions/${session}/auctions`, { q, sort, run, cursor: pageParam, limit: 200 }, { signal }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    select: dedupePages,
    refetchInterval: (query) => liveListInterval(live, query.state.data?.pages.length ?? 0, LIVE_AUCTIONS_POLL_MS),
    enabled: session !== null,
    // A row from the previous session would open its ID against the new session.
    placeholderData: (data, previous) => previous?.queryKey[1] === session ? data : undefined,
  });
}

export function useAuction(session: SessionRef | null, id: string | null) {
  return useQuery({
    queryKey: auctionKeys.detail(session ?? "latest", id ?? ""),
    queryFn: ({ signal }) =>
      apiGet<AuctionDetail>(`sessions/${session}/auctions/${encodeURIComponent(id ?? "")}`, undefined, { signal }),
    enabled: session !== null && id !== null,
  });
}
