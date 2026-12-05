// Sorting the bidder table (htop style): `s` moves to the next column, `S` reverses.
// Missing values (no hook data, no latency) always sort last, whichever the direction.

import type { BidderRow } from "../../api/live";

export const SORT_KEYS = [
  "obs",
  "bidder",
  "path",
  "req",
  "open",
  "bids",
  "bid_rate",
  "won",
  "timeouts",
  "errors",
  "median_ms",
  "p95_ms",
  "last_cpm",
  "max_cpm",
  "state",
] as const;

export type SortKey = (typeof SORT_KEYS)[number];

export const DEFAULT_SORT = "-obs";

const STATE_ORDER: Record<string, number> = { silent: 0, slow: 1, unknown: 2, buyer_only: 3, healthy: 4 };

function value(row: BidderRow, key: string): number | string | null {
  switch (key) {
    case "obs":
      return row.obs_value;
    case "bidder":
      return row.bidder.toLowerCase();
    case "path":
      return row.path;
    case "state":
      return STATE_ORDER[row.state] ?? 9;
    default: {
      const v = (row as unknown as Record<string, unknown>)[key];
      return typeof v === "number" || typeof v === "string" ? v : null;
    }
  }
}

export function parseSort(sort: string): { key: string; desc: boolean } {
  return { key: sort.replace(/^-/, ""), desc: sort.startsWith("-") };
}

/** Rows sorted by `sort` ("key" ascending, "-key" descending); ties by bidder name. */
export function sortRows(rows: BidderRow[], sort: string): BidderRow[] {
  const { key, desc } = parseSort(sort);
  return [...rows].sort((a, b) => {
    const va = value(a, key);
    const vb = value(b, key);
    if (va === null && vb !== null) return 1;
    if (vb === null && va !== null) return -1;
    if (va !== null && vb !== null && va !== vb) {
      const cmp = va < vb ? -1 : 1;
      return desc ? -cmp : cmp;
    }
    return a.bidder.localeCompare(b.bidder);
  });
}

/** `s`: the next column, descending for numbers (biggest first), ascending for names. */
export function nextSort(sort: string): string {
  const { key } = parseSort(sort);
  const i = SORT_KEYS.indexOf(key as SortKey);
  const next = SORT_KEYS[(i + 1) % SORT_KEYS.length] ?? "obs";
  return next === "bidder" || next === "path" ? next : `-${next}`;
}

/** `S`: same column, other direction. */
export function reverseSort(sort: string): string {
  return sort.startsWith("-") ? sort.slice(1) : `-${sort}`;
}

export function sortLabel(sort: string): string {
  const { key, desc } = parseSort(sort);
  const names: Record<string, string> = {
    obs: "obs. value",
    bid_rate: "bid rate",
    median_ms: "median ms",
    p95_ms: "p95 ms",
    last_cpm: "last CPM",
    max_cpm: "max CPM",
    timeouts: "timeouts",
    errors: "errors",
  };
  return `sorted by ${names[key] ?? key}, ${desc ? "descending" : "ascending"}`;
}
