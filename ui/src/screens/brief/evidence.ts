// "Every number is a door": jump from a finding or a tile to the rows behind it.

import type { Finding } from "../../api/findings";
import { routeOf, useScope } from "../../app/store";

/** The screen that lists requests with the query bar applied. The Network screen is UI
 * Phase II; until then the hidden request list (debug) is the place. */
export const REQUESTS_SCREEN = "_requests";

/** Open the rows behind a finding: the single request in the drawer when the evidence query
 * returns one row, otherwise the request list with the finding's query in the query bar.
 * Returns false when there are no rows to show (capture findings, advertiser insights). */
export function openEvidence(f: Finding): boolean {
  const s = useScope.getState();
  if (f.evidence.row !== null) {
    s.openRequest(f.evidence.row);
    return true;
  }
  if (!f.evidence.query) return false;
  s.setRoute({ ...routeOf(s), screen: REQUESTS_SCREEN, q: f.evidence.query, auction: null });
  return true;
}

/** Switch screen with a query in the query bar (KPI tiles, top bidders). */
export function go(screen: string, q: string): void {
  const s = useScope.getState();
  s.setRoute({ ...routeOf(s), screen, q, auction: null });
}

/** Open one auction on the Auctions screen (findings that point at an auction). The query is
 * cleared so the auction is not filtered out of the list. */
export function openAuction(id: string): void {
  const s = useScope.getState();
  s.setRoute({ ...routeOf(s), screen: "auctions", q: "", auction: id });
}
