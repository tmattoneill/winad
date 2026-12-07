import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRequestDetail, useRequests, useSessionLive, type RequestRow } from "./core";
import { LIVE_POLL_MS } from "./pages";

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

function newClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function row(id: number): RequestRow {
  return { id, url: `https://x.test/${id}` } as RequestRow;
}

function page(ids: number[], next: string | null) {
  return { session_id: 1, items: ids.map(row), total: 100, next_cursor: next, query: { q: "", terms: [], errors: [] } };
}

/** useRequests, reading what the tests need while rendering (TanStack re-renders only for the
 * fields a component reads). */
function useRequestIds() {
  const list = useRequests(1, "");
  return {
    ids: list.data?.pages.flatMap((p) => p.items.map((r) => r.id)),
    pageCount: list.data?.pages.length ?? 0,
    fetchNextPage: list.fetchNextPage,
  };
}

let calls: string[];
let summaryLive: boolean;
let pages: Record<string, ReturnType<typeof page>>;

beforeEach(() => {
  calls = [];
  summaryLive = true;
  pages = {};
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (url.includes("/summary")) return new Response(JSON.stringify({ session: { live: summaryLive } }), { status: 200 });
      if (url.includes("/requests?")) {
        const cursor = new URL(url, "http://x").searchParams.get("cursor") ?? "";
        return new Response(JSON.stringify(pages[cursor] ?? page([], null)), { status: 200 });
      }
      return new Response(JSON.stringify({ request: { id: 7 } }), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useSessionLive", () => {
  it("is true while the session has no end, false once it has one", async () => {
    const client = newClient();
    const { result } = renderHook(() => useSessionLive(1), { wrapper: wrapper(client) });
    expect(result.current).toBe(false); // nothing known yet
    await waitFor(() => expect(result.current).toBe(true));
    summaryLive = false;
    await act(() => client.invalidateQueries({ queryKey: ["summary"] }));
    await waitFor(() => expect(result.current).toBe(false));
  });

  it("is false without a session, and asks for nothing", () => {
    const { result } = renderHook(() => useSessionLive(null), { wrapper: wrapper(newClient()) });
    expect(result.current).toBe(false);
    expect(calls).toEqual([]);
  });
});

describe("useRequestDetail", () => {
  it("fetches again after a while, because analysis can add parser output to a stored request", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const client = newClient();
    const fetches = () => calls.filter((c) => c.includes("requests/7")).length;
    const open = async () => {
      const view = renderHook(() => useRequestDetail(7).isSuccess, { wrapper: wrapper(client) });
      await waitFor(() => expect(view.result.current).toBe(true));
      view.unmount();
    };

    await open();
    expect(fetches()).toBe(1);

    vi.setSystemTime(Date.now() + 5_000);
    await open();
    expect(fetches()).toBe(1); // still fresh: reopening the drawer costs nothing

    vi.setSystemTime(Date.now() + 60_000);
    renderHook(() => useRequestDetail(7).isSuccess, { wrapper: wrapper(client) });
    await waitFor(() => expect(fetches()).toBe(2));
  });
});

describe("useRequests", () => {
  it("shows a row once when page 2 repeats it after new rows arrived", async () => {
    summaryLive = false;
    pages = { "": page([5, 4, 3], "c1"), c1: page([3, 2, 1], null) };
    const { result } = renderHook(useRequestIds, { wrapper: wrapper(newClient()) });
    await waitFor(() => expect(result.current.pageCount).toBe(1));
    await act(() => result.current.fetchNextPage());
    await waitFor(() => expect(result.current.pageCount).toBe(2));
    expect(result.current.ids).toEqual([5, 4, 3, 2, 1]);
  });

  it("refetches the first page on a timer while the session is live", async () => {
    vi.useFakeTimers();
    pages = { "": page([2, 1], null) };
    const { result } = renderHook(useRequestIds, { wrapper: wrapper(newClient()) });
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(result.current.ids).toEqual([2, 1]);
    pages = { "": page([3, 2, 1], null) };
    await act(() => vi.advanceTimersByTimeAsync(LIVE_POLL_MS + 50));
    expect(result.current.ids).toEqual([3, 2, 1]);
  });

  it("does not poll an ended session", async () => {
    vi.useFakeTimers();
    summaryLive = false;
    pages = { "": page([2, 1], null) };
    const { result } = renderHook(useRequestIds, { wrapper: wrapper(newClient()) });
    await act(() => vi.advanceTimersByTimeAsync(50));
    pages = { "": page([3, 2, 1], null) };
    await act(() => vi.advanceTimersByTimeAsync(LIVE_POLL_MS * 3));
    expect(result.current.ids).toEqual([2, 1]);
  });
});
