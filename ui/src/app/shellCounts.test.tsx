// The shell's badge counts must not make a live capture work for them: findings are costly to
// compute, and the shell shows them on every screen.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FINDINGS_POLL_MS, useFindings } from "../api/findings";
import { SHELL_FINDINGS_POLL_MS, useShellCounts } from "./counts";
import { useScope } from "./store";

const initial = useScope.getState();

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

let calls: string[];
let live: boolean;

const findingsCalls = () => calls.filter((c) => c.includes("/findings")).length;
const summaryCalls = () => calls.filter((c) => c.includes("/summary")).length;

beforeEach(() => {
  vi.useFakeTimers();
  calls = [];
  live = true;
  useScope.setState({ ...initial, session: 1 }, true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (url.includes("/summary")) {
        const session = { live };
        return new Response(JSON.stringify({ session, auctions: 3, auctions_hook: 3, auctions_inferred: 0, console_errors: 2 }), { status: 200 });
      }
      return new Response(JSON.stringify({ counts: { critical: 1, warn: 2, info: 0, insight: 0 } }), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useShellCounts", () => {
  it("polls findings slowly while the session is live", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useShellCounts(), { wrapper: wrapper(client) });
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(findingsCalls()).toBe(1);
    expect(result.current.critical).toBe(1);
    expect(result.current.warn).toBe(2);
    expect(result.current.consoleErrors).toBe(2);

    await act(() => vi.advanceTimersByTimeAsync(SHELL_FINDINGS_POLL_MS - 1_000));
    expect(findingsCalls()).toBe(1); // the summary has been polled meanwhile, findings have not
    expect(summaryCalls()).toBeGreaterThan(5);

    await act(() => vi.advanceTimersByTimeAsync(2_000));
    expect(findingsCalls()).toBe(2);
  });

  it("polls no findings at all once the session has ended", async () => {
    live = false;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => useShellCounts(), { wrapper: wrapper(client) });
    await act(() => vi.advanceTimersByTimeAsync(SHELL_FINDINGS_POLL_MS * 3));
    expect(findingsCalls()).toBe(1);
  });

  it("leaves the Brief's own faster refresh alone", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => useFindings(1, { live: true }), { wrapper: wrapper(client) });
    await act(() => vi.advanceTimersByTimeAsync(FINDINGS_POLL_MS + 500));
    expect(findingsCalls()).toBe(2);
  });
});
