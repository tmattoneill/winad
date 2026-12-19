// Types and TanStack Query hooks for the console area. Mirrors
// src/winad/api/routes/console.py (GET /api/sessions/{id}/console).

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { apiGet } from "./client";
import { useSessionLive, type QueryEcho, type SessionRef } from "./core";
import { LIVE_POLL_MS, dedupePages, liveListInterval } from "./pages";

export type Bucket = "error" | "warning" | "info" | "verbose";
export const BUCKETS: Bucket[] = ["error", "warning", "info", "verbose"];

export interface StackFrame {
  functionName?: string;
  url?: string;
  lineNumber?: number;
  columnNumber?: number;
}

export interface ConsoleTarget {
  type: string | null;
  url: string | null;
  title: string | null;
  ad_context: boolean;
}

export interface LinkedRequest {
  row: number;
  method: string | null;
  url: string;
  host: string | null;
  path: string;
  status: number | null;
  failed: boolean;
  canceled: boolean;
  error_text: string | null;
  cors_error: string | null;
  vendor: string | null;
  category: string | null;
  resource_type: string | null;
}

export interface ConsoleEntry {
  id: number;
  run_id: number;
  kind: string;
  level: string | null;
  bucket: Bucket;
  source: string | null;
  text: string | null;
  url: string | null;
  line: number | null;
  col: number | null;
  stack: StackFrame[] | null;
  wall_time: number | null;
  truncated: boolean;
  network_request_id: string | null;
  target: ConsoleTarget | null;
  vendor: string | null;
  category: string | null;
  ad_context: boolean;
  request: LinkedRequest | null;
  link: "network_request_id" | "url" | null;
  group: string;
}

export interface GroupRequest {
  method: string | null;
  host: string | null;
  path: string;
  state: string;
  failed: boolean;
  count: number;
  row: number;
}

export interface ConsoleGroup {
  key: string;
  level: Bucket;
  levels: Partial<Record<Bucket, number>>;
  count: number;
  message: string;
  text: string | null;
  normalised: string;
  vendor: string | null;
  category: string | null;
  ad_context: boolean;
  sources: string[];
  kinds: string[];
  target: string | null;
  url: string | null;
  stack: StackFrame[] | null;
  first_seen: number | null;
  last_seen: number | null;
  linked: number;
  /** Failed requests among all `linked`; older servers leave it out. */
  failed_linked?: number;
  requests: GroupRequest[];
  histogram: number[];
  first_entry: number;
}

export interface ConsoleResponse {
  session_id: number;
  group: "message" | "none";
  total: number;
  groups?: ConsoleGroup[];
  items?: ConsoleEntry[];
  next_cursor: string | null;
  counts: Record<Bucket, number>;
  hidden: { level: number; app: number };
  timeline: { start: number; end: number; bin_s: number; errors: number[] };
  query: QueryEcho;
}

export interface ConsoleOptions {
  levels: Bucket[];
  app: boolean; // show app messages (not ad context)
  order: "vendor" | "count";
  run: number | null;
}

function levelParam(levels: Bucket[]): string | undefined {
  return levels.length === BUCKETS.length ? undefined : levels.join(",");
}

/** Both console keys share a session index. Only entries have a group key. */
const SESSION_INDEX = 2;
const ENTRIES_GROUP_INDEX = 5;

export const consoleKeys = {
  groups: (s: SessionRef, q: string, o: ConsoleOptions) => ["console", "groups", s, q, o] as const,
  entries: (s: SessionRef, q: string, o: ConsoleOptions, key: string | null) =>
    ["console", "entries", s, q, o, key] as const,
};

/** Grouped console messages (one row per normalised message). Refreshes while the session is live. */
export function useConsoleGroups(session: SessionRef | null, q: string, opts: ConsoleOptions) {
  const live = useSessionLive(session);
  return useQuery({
    queryKey: consoleKeys.groups(session ?? "latest", q, opts),
    queryFn: ({ signal }) =>
      apiGet<ConsoleResponse>(
        `sessions/${session}/console`,
        {
          q,
          group: "message",
          level: levelParam(opts.levels),
          app: opts.app ? undefined : 0,
          order: opts.order,
          run: opts.run,
        },
        { signal },
      ),
    enabled: session !== null && opts.levels.length > 0,
    placeholderData: (data, previous) => previous?.queryKey[SESSION_INDEX] === session ? data : undefined,
    refetchInterval: live ? LIVE_POLL_MS : false,
  });
}

/** Console entries in time order, optionally only those of one group, paged. While the session is
 * live the loaded pages refetch every few seconds, and an entry that a later page repeats shows
 * once. */
export function useConsoleEntries(
  session: SessionRef | null,
  q: string,
  opts: ConsoleOptions,
  key: string | null,
  enabled = true,
) {
  const live = useSessionLive(session);
  return useInfiniteQuery({
    queryKey: consoleKeys.entries(session ?? "latest", q, opts, key),
    queryFn: ({ pageParam, signal }) =>
      apiGet<ConsoleResponse>(
        `sessions/${session}/console`,
        {
          q,
          group: "none",
          key,
          level: levelParam(opts.levels),
          app: opts.app ? undefined : 0,
          run: opts.run,
          cursor: pageParam,
          limit: 200,
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    select: dedupePages,
    refetchInterval: (query) => liveListInterval(live, query.state.data?.pages.length ?? 0),
    enabled: enabled && session !== null && opts.levels.length > 0,
    // Keep the rows while a filter or level change reloads the same list, but not across
    // groups or sessions: the old rows would pass for the new ones until they load.
    placeholderData: (previous, previousQuery) =>
      previousQuery !== undefined &&
      previousQuery.queryKey[SESSION_INDEX] === (session ?? "latest") &&
      previousQuery.queryKey[ENTRIES_GROUP_INDEX] === key
        ? previous
        : undefined,
  });
}
