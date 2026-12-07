// The auctions and console lists page like the requests list: a repeated row shows once, and
// a live session's lists refresh by themselves.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAuctions } from "./auctions";
import { useConsoleEntries, useConsoleGroups, type ConsoleOptions } from "./console";
import { LIVE_AUCTIONS_POLL_MS, LIVE_POLL_MS } from "./pages";

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });

let live: boolean;
let bodies: Record<string, unknown>;
let calls: string[];

beforeEach(() => {
  live = true;
  bodies = {};
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (url.includes("/summary")) return new Response(JSON.stringify({ session: { live } }), { status: 200 });
      const cursor = new URL(url, "http://x").searchParams.get("cursor") ?? "";
      return new Response(JSON.stringify(bodies[cursor] ?? { items: [], next_cursor: null }), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function useAuctionIds() {
  const list = useAuctions(1, "", "-time", null);
  return {
    ids: list.data?.pages.flatMap((p) => p.items.map((a) => a.id)),
    pageCount: list.data?.pages.length ?? 0,
    fetchNextPage: list.fetchNextPage,
  };
}

const auctions = (ids: string[], next: string | null) => ({ items: ids.map((id) => ({ id })), total: 9, next_cursor: next });

describe("useAuctions", () => {
  it("shows an auction once when page 2 repeats it", async () => {
    live = false;
    bodies = { "": auctions(["a5", "a4", "a3"], "c1"), c1: auctions(["a3", "a2", "a1"], null) };
    const { result } = renderHook(useAuctionIds, { wrapper: wrapper(newClient()) });
    await waitFor(() => expect(result.current.pageCount).toBe(1));
    await act(() => result.current.fetchNextPage());
    await waitFor(() => expect(result.current.pageCount).toBe(2));
    expect(result.current.ids).toEqual(["a5", "a4", "a3", "a2", "a1"]);
  });

  it("refreshes while the session is live", async () => {
    vi.useFakeTimers();
    bodies = { "": auctions(["a2", "a1"], null) };
    const { result } = renderHook(useAuctionIds, { wrapper: wrapper(newClient()) });
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(result.current.ids).toEqual(["a2", "a1"]);
    bodies = { "": auctions(["a3", "a2", "a1"], null) };
    await act(() => vi.advanceTimersByTimeAsync(LIVE_POLL_MS + 50));
    expect(result.current.ids).toEqual(["a2", "a1"]); // stitching is costly: not at the fast rate
    await act(() => vi.advanceTimersByTimeAsync(LIVE_AUCTIONS_POLL_MS));
    expect(result.current.ids).toEqual(["a3", "a2", "a1"]);
  });
});

const opts: ConsoleOptions = { levels: ["error", "warning"], app: true, order: "vendor", run: null };

function useEntryIds() {
  const list = useConsoleEntries(1, "", opts, null);
  return {
    ids: list.data?.pages.flatMap((p) => (p.items ?? []).map((e) => e.id)),
    pageCount: list.data?.pages.length ?? 0,
    fetchNextPage: list.fetchNextPage,
  };
}

const entries = (ids: number[], next: string | null) => ({ items: ids.map((id) => ({ id })), total: 9, next_cursor: next });

describe("useConsoleEntries", () => {
  it("shows an entry once when page 2 repeats it", async () => {
    live = false;
    bodies = { "": entries([5, 4, 3], "c1"), c1: entries([3, 2, 1], null) };
    const { result } = renderHook(useEntryIds, { wrapper: wrapper(newClient()) });
    await waitFor(() => expect(result.current.pageCount).toBe(1));
    await act(() => result.current.fetchNextPage());
    await waitFor(() => expect(result.current.pageCount).toBe(2));
    expect(result.current.ids).toEqual([5, 4, 3, 2, 1]);
  });

  it("refreshes while the session is live", async () => {
    vi.useFakeTimers();
    bodies = { "": entries([2, 1], null) };
    const { result } = renderHook(useEntryIds, { wrapper: wrapper(newClient()) });
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(result.current.ids).toEqual([2, 1]);
    bodies = { "": entries([3, 2, 1], null) };
    await act(() => vi.advanceTimersByTimeAsync(LIVE_POLL_MS + 50));
    expect(result.current.ids).toEqual([3, 2, 1]);
  });
});

describe("useConsoleGroups", () => {
  const groups = (keys: string[]) => ({ groups: keys.map((key) => ({ key })), total: keys.length, next_cursor: null });

  function useGroupKeys() {
    return useConsoleGroups(1, "", opts).data?.groups?.map((g) => g.key);
  }

  it("refreshes while the session is live, and stops when it ends", async () => {
    vi.useFakeTimers();
    bodies = { "": groups(["g1"]) };
    const { result } = renderHook(useGroupKeys, { wrapper: wrapper(newClient()) });
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(result.current).toEqual(["g1"]);
    bodies = { "": groups(["g1", "g2"]) };
    await act(() => vi.advanceTimersByTimeAsync(LIVE_POLL_MS + 50));
    expect(result.current).toEqual(["g1", "g2"]);

    // The next poll of the summary says the session ended: the groups stop polling.
    live = false;
    await act(() => vi.advanceTimersByTimeAsync(3_100));
    bodies = { "": groups(["g1", "g2", "g3"]) };
    await act(() => vi.advanceTimersByTimeAsync(LIVE_POLL_MS * 3));
    expect(result.current).toEqual(["g1", "g2"]);
  });
});
