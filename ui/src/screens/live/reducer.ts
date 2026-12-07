// Live screen state from the SSE stream. Pure: (state, action) -> state, so it is tested by
// feeding it a stream of events (reducer.test.ts).
//
// The server owns the numbers: `snapshot` and every `tick` carry the full bidder rows and
// meters (a few dozen rows), so the table is replaced, never re-derived here. The reducer
// keeps the event tail (bounded), the pause queue, the connection and session-end state.

import type {
  BidderRow,
  EndEvent,
  Hello,
  Meters,
  Snapshot,
  StreamMessage,
  TailEvent,
  Tick,
} from "../../api/live";
import { lineFor, type TailLine } from "./tags";

export const TAIL_MAX = 500;
export const QUEUE_MAX = 5000;

export type Connection = "connecting" | "open" | "reconnecting" | "closed";

/** Why the stream stopped for good: the server's answer (401, 403, 404) and a line for the user. */
export interface LiveFailure {
  status: number;
  message: string;
}

export interface LiveState {
  connection: Connection;
  failure: LiveFailure | null;
  hello: Hello | null;
  rows: BidderRow[];
  meters: Meters | null;
  now: number | null;
  live: boolean;
  ended: EndEvent | null;
  final: boolean; // the rows are the session's final snapshot
  tail: TailLine[]; // newest last
  queued: TailLine[]; // arrived while paused
  paused: boolean;
  inFlight: number; // request_start minus completions seen on this stream (bus only)
  counters: Record<string, number>;
  dropped: number;
  idleS: number | null;
  seq: number; // events seen (keys for lines without a stored row)
  lastEventAt: number | null; // wall time of the newest event, for the REC clock
}

export const initialLive: LiveState = {
  connection: "connecting",
  failure: null,
  hello: null,
  rows: [],
  meters: null,
  now: null,
  live: false,
  ended: null,
  final: false,
  tail: [],
  queued: [],
  paused: false,
  inFlight: 0,
  counters: {},
  dropped: 0,
  idleS: null,
  seq: 0,
  lastEventAt: null,
};

export type LiveAction =
  | StreamMessage
  | { event: "connection"; data: Connection }
  | { event: "failed"; data: LiveFailure }
  | { event: "pause"; data?: boolean }
  | { event: "reset" };

function bounded<T>(items: T[], max: number): T[] {
  return items.length > max ? items.slice(items.length - max) : items;
}

function addLines(state: LiveState, events: TailEvent[]): LiveState {
  if (!events.length) return state;
  let seq = state.seq;
  const lines = events.map((e) => lineFor(e, ++seq));
  const newest = events.reduce<number | null>((m, e) => (e.t !== null && (m === null || e.t > m) ? e.t : m), state.lastEventAt);
  if (state.paused) {
    return { ...state, seq, lastEventAt: newest, queued: bounded([...state.queued, ...lines], QUEUE_MAX) };
  }
  return { ...state, seq, lastEventAt: newest, tail: bounded([...state.tail, ...lines], TAIL_MAX) };
}

function board(state: LiveState, view: Snapshot | Tick): LiveState {
  return { ...state, rows: view.rows, meters: view.meters, now: view.now, live: view.live };
}

export function liveReducer(state: LiveState, action: LiveAction): LiveState {
  switch (action.event) {
    case "reset":
      return initialLive;
    case "connection":
      if (state.ended && action.data !== "closed") return state;
      return { ...state, connection: action.data };
    case "pause": {
      const paused = action.data ?? !state.paused;
      if (paused === state.paused) return state;
      if (paused) return { ...state, paused };
      return { ...state, paused, tail: bounded([...state.tail, ...state.queued], TAIL_MAX), queued: [] };
    }
    case "failed":
      return { ...state, connection: "closed", failure: action.data, live: false };
    case "hello":
      return { ...state, connection: "open", failure: null, hello: action.data, live: action.data.live, ended: null };
    case "snapshot": {
      // A (re)connect starts from the server's view: replace the tail with its recent events.
      const next = board({ ...state, tail: [], queued: [], final: action.data.final }, action.data);
      return addLines({ ...next, paused: false }, action.data.events);
    }
    case "tick":
      return {
        ...board(state, action.data),
        counters: action.data.counters,
        dropped: action.data.dropped,
        idleS: action.data.idle_s,
      };
    case "end":
      return { ...state, ended: action.data, live: false, connection: "closed" };
    case "request":
      return addLines({ ...state, inFlight: Math.max(0, state.inFlight - 1) }, [action.data]);
    case "request_start":
      return { ...state, inFlight: state.inFlight + 1 };
    case "ad_event":
    case "console":
      return addLines(state, [action.data]);
    default:
      return state;
  }
}

/** Lines to show: errors only (`e`) and, when following a bidder (`f`), its lines first
 * highlighted (the caller styles them). */
export function visibleLines(tail: TailLine[], errorsOnly: boolean): TailLine[] {
  return errorsOnly ? tail.filter((l) => l.error) : tail;
}

export function followsBidder(line: TailLine, bidder: string | null): boolean {
  if (!bidder) return false;
  const b = bidder.toLowerCase();
  return (line.vendor ?? "").toLowerCase() === b || (line.who ?? "").toLowerCase() === b;
}
