// Which cached queries hold session data. A change to the stored rows (analysis finished, a
// capture stopped) or to the rules that name vendors marks all of them stale; settings and
// capture control stay as they are.

import type { QueryClient } from "@tanstack/react-query";

/** Query keys that hold no session data: settings and capture control. */
const NOT_SESSION_DATA = new Set(["admin", "capture-status", "capture-profiles"]);

/** Mark every query that holds session data stale; the ones on screen refetch at once, the
 * rest when they are next used. */
export function invalidateSessionData(client: QueryClient): Promise<void> {
  return client.invalidateQueries({ predicate: (query) => !NOT_SESSION_DATA.has(String(query.queryKey[0])) });
}
