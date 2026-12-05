// Waterfall geometry and row model: pure functions, tested in geometry.test.ts.
//
// Offsets come from the API in ms relative to auctionInit. The time axis runs from 0 to a
// domain that covers the timeout, every bar, GAM and the render; a viewable marker beyond it
// is pinned to the right edge and labelled with its real time.

import type { Auction, Bidder, Outcome, PbsCall, Seat } from "../../api/auctions";

export interface Scale {
  maxMs: number;
  width: number;
  x: (ms: number) => number;
}

/** A linear scale from [0, maxMs] to [0, width], clamped to the axis. */
export function makeScale(maxMs: number, width: number): Scale {
  const max = maxMs > 0 ? maxMs : 1;
  return {
    maxMs: max,
    width,
    x: (ms: number) => Math.max(0, Math.min(width, (ms / max) * width)),
  };
}

const MIN_BAR = 2;

/** A bar's x and width; zero or negative durations still draw a 2 px sliver. */
export function barGeom(scale: Scale, start: number | null, end: number | null): { x: number; w: number } {
  const s = scale.x(start ?? 0);
  const e = scale.x(end ?? start ?? 0);
  return { x: s, w: Math.max(MIN_BAR, e - s) };
}

/** Round step (1, 2 or 5 x 10^n) giving at most `maxTicks` ticks across [0, maxMs]. */
export function tickStep(maxMs: number, maxTicks = 6): number {
  if (maxMs <= 0) return 1;
  const raw = maxMs / maxTicks;
  const pow = 10 ** Math.floor(Math.log10(raw));
  for (const m of [1, 2, 5, 10]) {
    if (m * pow >= raw) return m * pow;
  }
  return 10 * pow;
}

export function ticks(maxMs: number, maxTicks = 6): number[] {
  const step = tickStep(maxMs, maxTicks);
  const out: number[] = [];
  for (let t = 0; t <= maxMs + 1e-9; t += step) out.push(Math.round(t));
  return out;
}

/** The time domain of an auction: everything but the viewable marker, plus 5% headroom. */
export function domainMs(a: Auction): number {
  const values: number[] = [a.timeout_ms ?? 0, a.duration_ms ?? 0];
  const add = (v: number | null | undefined) => {
    if (v !== null && v !== undefined && Number.isFinite(v)) values.push(v);
  };
  for (const b of a.bidders) {
    add(b.end_ms);
    add(b.late_bid?.t_ms);
  }
  for (const p of a.pbs) {
    add(p.end_ms);
    for (const s of p.seats) add(s.end_ms);
  }
  for (const u of a.ad_units) {
    add(u.gam?.end_ms);
    add(u.render?.t_ms);
    add(u.prebid_render?.t_ms);
  }
  const max = Math.max(...values, 100);
  return Math.ceil((max * 1.05) / 10) * 10;
}

// -- rows ------------------------------------------------------------------------------------

export type RowKind = "bidder" | "pbs" | "seat" | "gam" | "render";

export interface WaterfallRow {
  key: string;
  kind: RowKind;
  label: string;
  path: string; // client, s2s, seat, gampad, gpt
  start: number | null;
  end: number | null;
  outcome: Outcome | "pbs" | "gam" | "render" | "empty";
  /** Request row to open in the drawer, if a network row was joined. */
  row: number | null;
  /** A point marker on the axis (late bid, render, viewable). */
  marker: number | null;
  bidder?: Bidder;
  pbs?: PbsCall;
  seat?: Seat;
  unit?: string | null;
}

const OUTCOME_RANK: Record<string, number> = {
  won: 0,
  bid: 1,
  late: 2,
  rejected: 3,
  timeout: 4,
  no_bid: 5,
  error: 6,
  no_response: 7,
};

function bidderCpm(b: Bidder): number {
  return b.top?.cpm ?? b.late_bid?.cpm ?? 0;
}

/** Bidders in waterfall order: the win, bids by CPM, then late, rejected, timeouts, no bids;
 * ties by request time. (The API already sends this order; this keeps the screen honest if
 * it doesn't.) */
export function sortBidders(bidders: Bidder[]): Bidder[] {
  return [...bidders].sort(
    (a, b) =>
      (OUTCOME_RANK[a.outcome] ?? 9) - (OUTCOME_RANK[b.outcome] ?? 9) ||
      bidderCpm(b) - bidderCpm(a) ||
      (a.start_ms ?? Infinity) - (b.start_ms ?? Infinity),
  );
}

function bidderRow(b: Bidder): WaterfallRow {
  return {
    key: `b:${b.code}`,
    kind: "bidder",
    label: b.code,
    path: b.source,
    start: b.start_ms,
    end: b.end_ms,
    outcome: b.outcome,
    row: b.requests[0]?.row ?? null,
    marker: b.late_bid?.t_ms ?? null,
    bidder: b,
  };
}

/** The waterfall, top to bottom: bidders that bid (win first), Prebid Server calls with
 * their seats, the other bidders, then per ad unit the GAM request and the render. s2s
 * bidders shown as a Prebid Server seat are not repeated as their own row. */
export function buildRows(a: Auction): WaterfallRow[] {
  const bidders = sortBidders(a.bidders.filter((b) => !(b.source === "s2s" && b.pbs_seat)));
  const winners = bidders.filter((b) => b.outcome === "won" || b.outcome === "bid");
  const rest = bidders.filter((b) => b.outcome !== "won" && b.outcome !== "bid");
  const rows: WaterfallRow[] = winners.map(bidderRow);
  a.pbs.forEach((p, i) => {
    rows.push({
      key: `p:${p.row}:${i}`,
      kind: "pbs",
      label: "Prebid Server",
      path: "s2s",
      start: p.start_ms,
      end: p.end_ms,
      outcome: "pbs",
      row: p.row,
      marker: null,
      pbs: p,
    });
    for (const s of p.seats) {
      rows.push({
        key: `s:${p.row}:${s.seat}`,
        kind: "seat",
        label: s.seat,
        path: "seat",
        start: s.start_ms,
        end: s.end_ms,
        outcome: s.outcome,
        row: p.row,
        marker: null,
        seat: s,
      });
    }
  });
  rows.push(...rest.map(bidderRow));
  for (const u of a.ad_units) {
    const name = u.code ?? u.gpt_path ?? "?";
    if (u.gam) {
      rows.push({
        key: `g:${name}:${u.gam.row}`,
        kind: "gam",
        label: "Google Ad Manager",
        path: "gampad",
        start: u.gam.start_ms,
        end: u.gam.end_ms,
        outcome: "gam",
        row: u.gam.row,
        marker: null,
        unit: name,
      });
    }
    const t = u.render?.t_ms ?? u.prebid_render?.t_ms ?? null;
    if (t !== null) {
      rows.push({
        key: `r:${name}`,
        kind: "render",
        label: "Render",
        path: "gpt",
        start: t,
        end: t,
        outcome: u.render?.empty ? "empty" : "render",
        row: null,
        marker: t,
        unit: name,
      });
    }
  }
  return rows;
}

// -- table sorting -----------------------------------------------------------------------------

/** Clicking a sortable header: same key flips direction, a new key starts descending for
 * numbers (newest, highest first) and ascending for text. */
export function nextSort(current: string, key: string, textKeys: string[] = ["unit", "result"]): string {
  const desc = current.startsWith("-");
  const curKey = current.replace(/^-/, "");
  if (curKey === key) return desc ? key : `-${key}`;
  return textKeys.includes(key) ? key : `-${key}`;
}
