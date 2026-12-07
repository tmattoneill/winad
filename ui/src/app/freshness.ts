// Analysis rewrites a session's stored rows after the capture ends: it adds the parser output,
// fills in vendors and builds the auctions. Anything the UI fetched while the capture ran (an
// opened request, findings, auction lists) is then out of date, and a stored request would
// otherwise keep saying "No parser output". This hook marks it stale when the capture ends.

import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useSummary } from "../api/core";
import { useCaptureStatus, type CaptureStatus } from "../api/live";
import { useScope } from "./store";

/** Query keys that hold no session data: settings and capture control. */
const NOT_SESSION_DATA = new Set(["admin", "capture-status", "capture-profiles"]);

/** Mark every query that holds session data stale; the ones on screen refetch at once, the
 * rest when they are next used. */
export function invalidateSessionData(client: QueryClient): Promise<void> {
  return client.invalidateQueries({ predicate: (query) => !NOT_SESSION_DATA.has(String(query.queryKey[0])) });
}

/** A live session just got an end (the capture stopped, though analysis may still run). */
export function captureStopped(wasLive: boolean | undefined, isLive: boolean | undefined): boolean {
  return wasLive === true && isLive === false;
}

/** A capture this server ran left its running or analysing state: the analysis is done. */
export function analysisFinished(
  before: CaptureStatus["state"] | undefined,
  now: CaptureStatus["state"] | undefined,
): boolean {
  return (before === "running" || before === "analysing") && (now === "ended" || now === "error");
}

/** Refresh the session data when the shown session's capture stops, and again when the analysis
 * of a capture started from the UI finishes. A capture started on the command line is analysed
 * by that process, which the UI cannot see, so for those only the first refresh happens; the
 * short stale time of an opened request covers the rest. Mount it once, in the app shell. */
export function useRefreshAfterCapture(): void {
  const client = useQueryClient();
  const session = useScope((s) => s.session);
  const summary = useSummary(session);
  const status = useCaptureStatus();

  const sessionId = summary.data?.session.id;
  const live = summary.data?.session.live;
  const lastSummary = useRef<{ id: number | undefined; live: boolean | undefined }>({ id: sessionId, live });
  useEffect(() => {
    const last = lastSummary.current;
    lastSummary.current = { id: sessionId, live };
    if (sessionId !== undefined && last.id === sessionId && captureStopped(last.live, live)) {
      void invalidateSessionData(client);
    }
  }, [client, sessionId, live]);

  const state = status.data?.state;
  const lastState = useRef(state);
  useEffect(() => {
    const before = lastState.current;
    lastState.current = state;
    if (analysisFinished(before, state)) void invalidateSessionData(client);
  }, [client, state]);
}
