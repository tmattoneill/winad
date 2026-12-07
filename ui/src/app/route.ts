// The URL is `#/s/<session>/<screen>?q=<query>&run=<run>&a=<auction>` (hash routing, so the
// static build needs no server routes). `a` is the selected auction on the Auctions screen, so
// a copied link opens that auction. These pure functions convert between that path and the scope.
//
// `#/admin/<tab>` is the Admin panel: it needs no session (it edits config files), so it is not
// under /s/. The scope keeps its session, query and run meanwhile; the tab's own parameters
// (`?code=` on the bidder codes tab) are read from the location by the panel itself.

import type { SessionRef } from "../api/core";

export interface Route {
  session: SessionRef | null;
  screen: string;
  q: string;
  run: number | null;
  /** Selected auction id (Auctions screen). */
  auction: string | null;
  /** Admin panel tab when the URL is `#/admin/<tab>`; absent or null otherwise. */
  admin?: string | null;
}

export const DEFAULT_ADMIN_TAB = "keys";

export const DEFAULT_SCREEN = "brief";

export function parseSession(value: string | undefined): SessionRef | null {
  if (!value) return null;
  if (value === "latest") return "latest";
  return /^\d+$/.test(value) ? Number(value) : null;
}

/** `decodeURIComponent` that never throws: a stray `%` in a pasted link must not blank the page.
 * Each run of valid escapes decodes on its own; anything else stays as typed. */
export function safeDecode(text: string): string {
  return text.replace(/(?:%[0-9a-fA-F]{2})+/g, (run) => {
    try {
      return decodeURIComponent(run);
    } catch {
      return run;
    }
  });
}

/** Parse a router location (pathname and search of the hash part). */
export function parseLocation(pathname: string, search: string): Route {
  const parts = pathname.split("/").filter(Boolean);
  if (parts[0] === "admin") {
    const tab = parts[1] ? safeDecode(parts[1]) : DEFAULT_ADMIN_TAB;
    return { session: null, screen: DEFAULT_SCREEN, q: "", run: null, auction: null, admin: tab };
  }
  let session: SessionRef | null = null;
  let screen = DEFAULT_SCREEN;
  if (parts[0] === "s") {
    session = parseSession(parts[1]);
    if (parts[2]) screen = safeDecode(parts[2]);
  }
  const params = new URLSearchParams(search);
  const runText = params.get("run");
  const run = runText && /^\d+$/.test(runText) ? Number(runText) : null;
  return { session, screen, q: params.get("q") ?? "", run, auction: params.get("a") || null };
}

/** Build the router path (without the leading #) for a scope. */
export function buildLocation(r: Route): string {
  if (r.admin) return `/admin/${encodeURIComponent(r.admin)}`;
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
