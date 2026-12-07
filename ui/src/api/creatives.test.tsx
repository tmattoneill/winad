import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useCreative, type MarkupSource } from "./creatives";

const SHA = "a".repeat(64);

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      // The shape `creative_detail` in src/winad/api/routes/creatives.py returns.
      const body = {
        session_id: 3,
        item: { id: SHA },
        markup: { id: SHA, kind: "vast", source: "vast_cache", text: "<VAST/>", length: 7, clipped: false },
        requests: [],
        bids: [],
        images: [],
      };
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("useCreative", () => {
  it("carries the markup's source from the API", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
    const { result } = renderHook(() => useCreative(3, SHA), { wrapper });
    await waitFor(() => expect(result.current.data).toBeDefined());
    // `source` must exist on the type: this line does not compile without it.
    const source: MarkupSource | undefined = result.current.data?.markup?.source;
    expect(source).toBe("vast_cache");
  });
});
