import { describe, expect, it } from "vitest";
import { STALE_AFTER_S, isFollowable, lastWriteAt, pickFollowable } from "./followable";

const NOW = 100_000;
const session = (id: number, over: Partial<{ live: boolean; ended_at: number | null; started_at: number; minutes: number | null }> = {}) => ({
  id,
  live: true,
  ended_at: null as number | null,
  started_at: NOW - 600,
  minutes: 10 as number | null, // last request at the moment of `NOW`
  ...over,
});

describe("followable sessions", () => {
  it("dates the last write from the start and the span in minutes", () => {
    expect(lastWriteAt({ started_at: 1000, minutes: 2.5 })).toBe(1150);
    expect(lastWriteAt({ started_at: 1000, minutes: null })).toBe(1000);
  });

  it("accepts a live session that wrote recently", () => {
    expect(isFollowable(session(5), NOW)).toBe(true);
    expect(isFollowable(session(5, { minutes: 10 - (STALE_AFTER_S - 6) / 60 }), NOW)).toBe(true);
  });

  it("refuses a session with an end time, or one that stopped writing", () => {
    expect(isFollowable(session(5, { live: false, ended_at: NOW - 5 }), NOW)).toBe(false);
    expect(isFollowable(session(5, { minutes: 5 }), NOW)).toBe(false); // last write five minutes ago
    expect(isFollowable(session(5, { started_at: NOW - 86_400 * 3, minutes: 12 }), NOW)).toBe(false); // abandoned days ago
  });

  it("judges a session that has no request yet by its start", () => {
    expect(isFollowable(session(5, { started_at: NOW - 30, minutes: null }), NOW)).toBe(true);
    expect(isFollowable(session(5, { started_at: NOW - 3600, minutes: null }), NOW)).toBe(false);
  });

  it("picks the newest followable session other than the current one", () => {
    const list = [session(9, { minutes: 3 }), session(8), session(7), session(6, { live: false, ended_at: 1 })];
    expect(pickFollowable(list, 8, NOW)?.id).toBe(7); // 9 is stale, 8 is on screen
    expect(pickFollowable(list, 14, NOW)?.id).toBe(8);
    expect(pickFollowable([session(9, { minutes: 3 })], 14, NOW)).toBeUndefined();
    expect(pickFollowable([], 14, NOW)).toBeUndefined();
  });
});
