// Analysis rewrites a session's stored rows after the capture ends: it adds the parser output,
// fills in vendors and builds the auctions. Anything the UI fetched while the capture ran (an
// opened request, findings, auction lists) is then out of date, and a stored request would
// otherwise keep saying "No parser output". This hook marks it stale when the capture ends,
// and when the server comes back after a gap.

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useSummary } from "../api/core";
import { useCaptureStatus, type CaptureStatus } from "../api/live";
import { invalidateSessionData } from "../api/sessionData";
import { useServerReachable } from "./serverStatus";
import { useScope } from "./store";

export { invalidateSessionData };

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

  // After a gap in which the server did not answer, whatever is on screen may be out of date.
  const reachable = useServerReachable();
  const wasReachable = useRef(reachable);
  useEffect(() => {
    const was = wasReachable.current;
    wasReachable.current = reachable;
    if (!was && reachable) void invalidateSessionData(client);
  }, [client, reachable]);

  const state = status.data?.state;
  const lastState = useRef(state);
  useEffect(() => {
    const before = lastState.current;
    lastState.current = state;
    if (analysisFinished(before, state)) void invalidateSessionData(client);
  }, [client, state]);
}
