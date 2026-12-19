// The SSE connection for the Live screen: an EventSource on /api/live/stream feeding the
// reducer. When the connection drops, this hook takes over from the browser's own retry: it
// waits, doubling the wait up to 30 s, and opens a new stream, which starts with a fresh hello
// and snapshot. A permanent failure (the server answers 401, 403 or 404 for this session)
// stops the retries and shows why, with a Retry button. After `end` the stream is closed for
// good: the final snapshot stays on screen.
//
// EventSource does not say why it failed, so after a drop the hook asks the API for the session
// summary: that answer carries the status code the stream would have had.

import { useCallback, useEffect, useReducer, useState } from "react";
import { ApiError, apiGet } from "../../api/client";
import type { SessionRef } from "../../api/core";
import { STREAM_EVENTS, streamUrl, type StreamMessage } from "../../api/live";
import { initialLive, liveReducer, type LiveAction, type LiveFailure, type LiveState } from "./reducer";

export const RETRY_BASE_MS = 2000;
export const RETRY_MAX_MS = 30_000;

/** Statuses that retrying cannot fix: no valid token, no access, no such session. */
const PERMANENT_STATUSES = new Set([401, 403, 404]);

/** Wait before retry number `attempt` (0 for the first): 2 s, 4 s, 8 s, 16 s, then 30 s. */
export function retryDelay(attempt: number): number {
  return Math.min(RETRY_MAX_MS, RETRY_BASE_MS * 2 ** attempt);
}

function failureMessage(error: ApiError, session: SessionRef): string {
  if (error.status === 401) {
    return "This page is not signed in to the YieldScope server. Open the link that winad ui printed in the terminal.";
  }
  if (error.status === 403) return `The YieldScope server refused this page: ${error.message}`;
  return `The YieldScope server has no session ${session}: ${error.message}`;
}

/** The failure to stop on, or null when the loss may pass (the server is down or restarting). */
async function permanentFailure(session: SessionRef, signal: AbortSignal): Promise<LiveFailure | null> {
  try {
    await apiGet(`sessions/${session}/summary`, undefined, { signal });
  } catch (error) {
    if (error instanceof ApiError && PERMANENT_STATUSES.has(error.status)) {
      return { status: error.status, message: failureMessage(error, session) };
    }
  }
  return null;
}

export function useLiveStream(
  session: SessionRef | null,
  q: string,
): [LiveState, (action: LiveAction) => void, () => void] {
  const [state, dispatch] = useReducer(liveReducer, initialLive);
  const [restarts, setRestarts] = useState(0);
  const retry = useCallback(() => setRestarts((n) => n + 1), []);

  useEffect(() => {
    dispatch({ event: "reset" });
    if (session === null || typeof EventSource === "undefined") return;
    const probes = new AbortController();
    let source: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let attempts = 0;
    let ended = false;
    let stopped = false;

    const lost = async (from: EventSource) => {
      if (source !== from) return;
      // Close it so the browser does not retry on its own schedule.
      from.close();
      source = null;
      dispatch({ event: "connection", data: "reconnecting" });
      const failure = await permanentFailure(session, probes.signal);
      if (stopped || ended) return;
      if (failure !== null) {
        dispatch({ event: "failed", data: failure });
        return;
      }
      timer = setTimeout(open, retryDelay(attempts));
      attempts += 1;
    };

    const open = () => {
      timer = null;
      if (stopped) return;
      const stream = new EventSource(streamUrl(session, q), { withCredentials: true });
      source = stream;
      stream.onopen = () => dispatch({ event: "connection", data: "open" });
      stream.onerror = () => {
        if (!ended && !stopped) void lost(stream);
      };
      for (const name of STREAM_EVENTS) {
        stream.addEventListener(name, (e) => {
          let data: unknown;
          try {
            data = JSON.parse((e as MessageEvent<string>).data);
          } catch {
            return;
          }
          if (name === "hello") attempts = 0; // this stream works: the next loss starts over at the base delay
          dispatch({ event: name, data } as StreamMessage);
          if (name === "end") {
            ended = true;
            stream.close();
          }
        });
      }
    };
    open();
    return () => {
      stopped = true;
      probes.abort();
      if (timer !== null) clearTimeout(timer);
      source?.close();
    };
  }, [session, q, restarts]);

  return [state, dispatch, retry];
}
