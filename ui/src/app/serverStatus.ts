// Is the YieldScope server still answering? The shell polls it all the time (capture status every few
// seconds, the summary of a live session every 3 s, the session list every 15 s), so those
// polls double as a heartbeat. Without this, a `winad ui` that died mid-capture leaves the old
// numbers and a LIVE pill on screen for good.

import { ApiError } from "../api/client";
import { useSessions, useSummary } from "../api/core";
import { useCaptureStatus } from "../api/live";
import { useScope } from "./store";

/** What one poll tells us: its last error and when each outcome happened (ms since epoch; 0 for
 * "never"). TanStack Query sets the error only once the retries are used up. */
export interface PollState {
  error: unknown;
  errorUpdatedAt: number;
  dataUpdatedAt: number;
}

/** A request that never got an answer (status 0). An HTTP error, even a 500 or a 401, means the
 * server is there. */
function noAnswer(error: unknown): boolean {
  return error instanceof ApiError && error.status === 0;
}

/** An HTTP error: the server answered, even if only to refuse. */
function answered(error: unknown): boolean {
  return error instanceof ApiError && error.status !== 0;
}

/** True when some poll gave up with no answer and no poll has heard from the server since. The
 * latest word wins, so one slow or failed request next to a working one does not raise the alarm,
 * and the alarm clears by itself as soon as any poll gets through again. An HTTP error counts as
 * getting through: a restarted `winad ui` has a new token and answers every poll with 401, and
 * the screens say "not signed in", which is the real problem. */
export function serverUnreachable(polls: readonly PollState[]): boolean {
  const lastFailure = Math.max(0, ...polls.filter((p) => noAnswer(p.error)).map((p) => p.errorUpdatedAt));
  if (lastFailure === 0) return false;
  const lastAnswer = Math.max(
    0,
    ...polls.map((p) => p.dataUpdatedAt),
    ...polls.filter((p) => answered(p.error)).map((p) => p.errorUpdatedAt),
  );
  return lastFailure >= lastAnswer;
}

/** False while the server has stopped answering. Cheap to call from several components: it reads
 * queries the shell already runs. */
export function useServerReachable(): boolean {
  const session = useScope((s) => s.session);
  const status = useCaptureStatus();
  const summary = useSummary(session);
  const sessions = useSessions();
  return !serverUnreachable([status, summary, sessions]);
}

/** What the header and footer tell the user. */
export const SERVER_DOWN_TITLE =
  "The YieldScope server is not reachable. Is `winad ui` still running? This page keeps trying and recovers by itself.";
