// The URL is `#/s/<session>/<screen>?q=<query>&run=<run>&a=<auction>` (hash routing, so the
// static build needs no server routes). `a` is the selected auction on the Auctions screen, so
// a copied link opens that auction. These pure functions convert between that path and the scope.

import type { SessionRef } from "../api/core";

export interface Route {
  session: SessionRef | null;
  screen: string;
  q: string;
  run: number | null;
  /** Selected auction id (Auctions screen). */
  auction: string | null;
}

export const DEFAULT_SCREEN = "brief";

export function parseSession(value: string | undefined): SessionRef | null {
  if (!value) return null;
  if (value === "latest") return "latest";
  return /^\d+$/.test(value) ? Number(value) : null;
}

/** Parse a router location (pathname and search of the hash part). */
export function parseLocation(pathname: string, search: string): Route {
  const parts = pathname.split("/").filter(Boolean);
  let session: SessionRef | null = null;
  let screen = DEFAULT_SCREEN;
  if (parts[0] === "s") {
    session = parseSession(parts[1]);
    if (parts[2]) screen = decodeURIComponent(parts[2]);
  }
  const params = new URLSearchParams(search);
  const runText = params.get("run");
  const run = runText && /^\d+$/.test(runText) ? Number(runText) : null;
  return { session, screen, q: params.get("q") ?? "", run, auction: params.get("a") || null };
}

/** Build the router path (without the leading #) for a scope. */
export function buildLocation(r: Route): string {
  const path = `/s/${r.session ?? "latest"}/${encodeURIComponent(r.screen || DEFAULT_SCREEN)}`;
  const params = new URLSearchParams();
  if (r.q.trim()) params.set("q", r.q.trim());
  if (r.run !== null) params.set("run", String(r.run));
  if (r.auction) params.set("a", r.auction);
  const search = params.toString();
  return search ? `${path}?${search}` : path;
}

export function sameRoute(a: Route, b: Route): boolean {
  return buildLocation(a) === buildLocation(b);
}
