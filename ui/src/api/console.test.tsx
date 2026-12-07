// The console entry list is keyed by group: switching group must not show the old group's rows
// while the new group loads.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useConsoleEntries, type ConsoleOptions } from "./console";

const OPTS: ConsoleOptions = { levels: ["error", "warning"], app: true, order: "vendor", run: null };

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

const page = (ids: number[]) => ({ session_id: 1, group: "none", total: ids.length, items: ids.map((id) => ({ id })), next_cursor: null });

let release: (() => void) | null;

beforeEach(() => {
  release = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.includes("/summary")) return new Response(JSON.stringify({ session: { live: false } }), { status: 200 });
      const key = new URL(url, "http://x").searchParams.get("key");
      if (key === "g2") await new Promise<void>((resolve) => (release = resolve)); // the new group is slow
      return new Response(JSON.stringify(key === "g2" ? page([20, 21]) : page([10, 11])), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const ids = (data: { pages: { items?: { id: number }[] }[] } | undefined) => data?.pages.flatMap((p) => (p.items ?? []).map((e) => e.id));

describe("useConsoleEntries", () => {
  it("shows no rows of the old group while a new group loads", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result, rerender } = renderHook(({ key }) => useConsoleEntries(1, "", OPTS, key), {
      wrapper: wrapper(client),
      initialProps: { key: "g1" as string | null },
    });
    await waitFor(() => expect(ids(result.current.data)).toEqual([10, 11]));

    rerender({ key: "g2" });
    expect(ids(result.current.data)).toBeUndefined();
    expect(result.current.isPending).toBe(true);

    release?.();
    await waitFor(() => expect(ids(result.current.data)).toEqual([20, 21]));
  });

  it("keeps the rows on screen while a filter, level or run change reloads the same group", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result, rerender } = renderHook(({ q }) => useConsoleEntries(1, q, OPTS, "g1"), {
      wrapper: wrapper(client),
      initialProps: { q: "" },
    });
    await waitFor(() => expect(ids(result.current.data)).toEqual([10, 11]));
    rerender({ q: "host:a.example" });
    expect(ids(result.current.data)).toEqual([10, 11]);
    expect(result.current.isPlaceholderData).toBe(true);
  });
});
