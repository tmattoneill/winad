// The SSE connection for the Live screen: an EventSource on /api/live/stream feeding the
// reducer. EventSource reconnects by itself after a dropped connection (the server sends
// `retry: 3000` and a fresh hello + snapshot); if the browser gives up (the server answered
// with an error, or was restarted), we retry every few seconds. After `end` the stream is
// closed for good: the final snapshot stays on screen.

import { useEffect, useReducer } from "react";
import type { SessionRef } from "../../api/core";
import { STREAM_EVENTS, streamUrl, type StreamMessage } from "../../api/live";
import { initialLive, liveReducer, type LiveAction, type LiveState } from "./reducer";

const RETRY_MS = 4000;

export function useLiveStream(
  session: SessionRef | null,
  q: string,
): [LiveState, (action: LiveAction) => void] {
  const [state, dispatch] = useReducer(liveReducer, initialLive);

  useEffect(() => {
    dispatch({ event: "reset" });
    if (session === null || typeof EventSource === "undefined") return;
    let source: EventSource | null = null;
    let retry: ReturnType<typeof setTimeout> | null = null;
    let ended = false;
    let stopped = false;

    const open = () => {
      if (stopped) return;
      source = new EventSource(streamUrl(session, q), { withCredentials: true });
      source.onopen = () => dispatch({ event: "connection", data: "open" });
      source.onerror = () => {
        if (ended || stopped) return;
        if (source?.readyState === EventSource.CLOSED) {
          dispatch({ event: "connection", data: "reconnecting" });
          retry = setTimeout(open, RETRY_MS);
        } else {
          dispatch({ event: "connection", data: "reconnecting" });
        }
      };
      for (const name of STREAM_EVENTS) {
        source.addEventListener(name, (e) => {
          let data: unknown;
          try {
            data = JSON.parse((e as MessageEvent<string>).data);
          } catch {
            return;
          }
          dispatch({ event: name, data } as StreamMessage);
          if (name === "end") {
            ended = true;
            source?.close();
          }
        });
      }
    };
    open();
    return () => {
      stopped = true;
      if (retry !== null) clearTimeout(retry);
      source?.close();
    };
  }, [session, q]);

  return [state, dispatch];
}
