// Helpers for the paged lists (requests, auctions, console entries). They page by offset and
// sort newest first, so while a capture runs the rows move down between one page fetch and the
// next, and the next page starts with rows the screen already shows.

import type { InfiniteData } from "@tanstack/react-query";

/** How often a live session's lists refetch, in ms. */
export const LIVE_POLL_MS = 5000;

/** The auctions list refetches more slowly: the server stitches every auction again whenever
 * new rows arrive, which is costly in a long session and competes with the capture. */
export const LIVE_AUCTIONS_POLL_MS = 15_000;

/** Past this many loaded pages a poll would refetch too much (every loaded page, in order), so
 * the list stops refreshing until the user reloads it. */
export const LIVE_POLL_MAX_PAGES = 3;

/** The `refetchInterval` of a paged list: poll while the session is live, and only while the
 * user has not paged far down. A refetch reloads every loaded page from the first, so the
 * offsets stay consistent with the rows that arrived meanwhile. */
export function liveListInterval(live: boolean, loadedPages: number, everyMs = LIVE_POLL_MS): number | false {
  return live && loadedPages <= LIVE_POLL_MAX_PAGES ? everyMs : false;
}

/** Remove from each page the rows an earlier page already holds (matched by `id`). Use it as the
 * `select` of an infinite query: the pages keep their shape, so `pages[0].total` and the
 * cursors still work. Returns the same object when there is nothing to remove. */
export function dedupePages<P extends { items?: { id: string | number }[] }>(
  data: InfiniteData<P, string | null>,
): InfiniteData<P, string | null> {
  const seen = new Set<string | number>();
  let changed = false;
  const pages = data.pages.map((page) => {
    if (!page.items) return page;
    const items = page.items.filter((item) => {
      if (seen.has(item.id)) return false;
      seen.add(item.id);
      return true;
    });
    if (items.length === page.items.length) return page;
    changed = true;
    return { ...page, items };
  });
  return changed ? { ...data, pages } : data;
}
