import { QueryClientProvider, focusManager } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SESSIONS_POLL_MS, useSessions } from "./core";
import { createQueryClient } from "./queryClient";

let calls: number;
let ids: number[];

beforeEach(() => {
  vi.useFakeTimers();
  calls = 0;
  ids = [1];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      calls += 1;
      return new Response(JSON.stringify({ items: ids.map((id) => ({ id })) }), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function mount() {
  // The app's own client: staleTime 10 s and no refetch on focus by default.
  const client = createQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  return renderHook(() => useSessions().data?.map((s) => s.id), { wrapper });
}

const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

describe("useSessions", () => {
  it("picks up a capture that ended in another process, without a reload", async () => {
    const view = mount();
    await advance(10);
    expect(view.result.current).toEqual([1]);
    ids = [2, 1];
    await advance(SESSIONS_POLL_MS + 10);
    expect(view.result.current).toEqual([2, 1]);
  });

  it("checks again when the window gets focus back", async () => {
    mount();
    await advance(10);
    expect(calls).toBe(1);
    await advance(11_000); // past the 10 s stale time, before the next poll
    const before = calls;
    focusManager.setFocused(false);
    await advance(10);
    focusManager.setFocused(true);
    await advance(10);
    expect(calls).toBeGreaterThan(before);
  });

  it("does not poll while the tab is in the background", async () => {
    mount();
    await advance(10);
    focusManager.setFocused(false);
    const before = calls;
    await advance(SESSIONS_POLL_MS * 3);
    expect(calls).toBe(before);
  });
});
