// Which live session an ended Live screen may offer to follow. The server calls a session live
// while it has no end time, but a capture that died leaves that open for good. So a session
// counts only if something was written to it recently.

import type { Session } from "../../api/core";

/** A live session with no new request for this long is taken as abandoned. */
export const STALE_AFTER_S = 120;

/** When the session last wrote a request, in epoch seconds. The session list gives the span from
 * the start to the last request in `minutes` (null while it holds no request yet). */
export function lastWriteAt(s: Pick<Session, "started_at" | "minutes">): number {
  return s.minutes === null ? s.started_at : s.started_at + s.minutes * 60;
}

/** True for a session with no end time that wrote something within STALE_AFTER_S of `nowS`. */
export function isFollowable(s: Pick<Session, "live" | "ended_at" | "started_at" | "minutes">, nowS: number): boolean {
  return s.live && s.ended_at === null && nowS - lastWriteAt(s) <= STALE_AFTER_S;
}

/** The newest followable session other than the one on screen. `sessions` is newest first. */
export function pickFollowable<T extends Pick<Session, "id" | "live" | "ended_at" | "started_at" | "minutes">>(
  sessions: readonly T[],
  currentId: number | null | undefined,
  nowS: number,
): T | undefined {
  return sessions.find((s) => s.id !== currentId && isFollowable(s, nowS));
}
