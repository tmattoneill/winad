import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { analysisFinished, captureStopped, invalidateSessionData, useRefreshAfterCapture } from "./freshness";
import { useScope } from "./store";

const initial = useScope.getState();

describe("captureStopped", () => {
  it("is true only when a live session gets an end", () => {
    expect(captureStopped(true, false)).toBe(true);
    expect(captureStopped(true, true)).toBe(false);
    expect(captureStopped(false, false)).toBe(false);
    expect(captureStopped(undefined, false)).toBe(false); // first look at an ended session
    expect(captureStopped(true, undefined)).toBe(false); // summary reloading
  });
});

describe("analysisFinished", () => {
  it("is true when a capture the server ran moves on to ended or error", () => {
    expect(analysisFinished("analysing", "ended")).toBe(true);
    expect(analysisFinished("running", "error")).toBe(true);
    expect(analysisFinished("running", "analysing")).toBe(false);
    expect(analysisFinished("idle", "ended")).toBe(false);
    expect(analysisFinished(undefined, "ended")).toBe(false); // first status after a page load
    expect(analysisFinished("ended", "ended")).toBe(false);
  });
});

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

describe("invalidateSessionData", () => {
  it("marks session data stale and leaves settings and capture control alone", async () => {
    const client = new QueryClient();
    const keys = [["request", 7], ["findings", 1, null], ["auctions", 1, "", "-time", null], ["summary", 1], ["admin", "rules"], ["capture-status"], ["capture-profiles"]];
    for (const key of keys) client.setQueryData(key, { ok: true });
    await invalidateSessionData(client);
    const stale = Object.fromEntries(keys.map((key) => [String(key[0]), client.getQueryState(key)?.isInvalidated]));
    expect(stale).toEqual({
      request: true,
      findings: true,
      auctions: true,
      summary: true,
      admin: false,
      "capture-status": false,
      "capture-profiles": false,
    });
  });
});

let live: boolean;
let captureState: string;
let serverUp: boolean;

beforeEach(() => {
  live = true;
  captureState = "idle";
  serverUp = true;
  useScope.setState({ ...initial, session: 1 }, true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (!serverUp) throw new TypeError("Failed to fetch");
      if (url.includes("/summary")) return new Response(JSON.stringify({ session: { id: 1, live } }), { status: 200 });
      if (url.includes("capture/status")) return new Response(JSON.stringify({ state: captureState, running: false, session_id: 1 }), { status: 200 });
      return new Response("{}", { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("useRefreshAfterCapture", () => {
  /** Let fetches finish and TanStack Query tell the component (it batches with a timer). */
  const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)));
  const refetch = async (client: QueryClient, key: string) => {
    await act(() => client.refetchQueries({ queryKey: [key] }));
    await settle();
  };

  async function mount() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    // An opened request, as the drawer left it while the capture ran.
    client.setQueryData(["request", 7], { parsed: [] });
    renderHook(() => useRefreshAfterCapture(), { wrapper: wrapper(client) });
    await settle();
    return client;
  }
  const requestStale = (client: QueryClient) => client.getQueryState(["request", 7])?.isInvalidated;

  it("refreshes what was opened when the live session ends", async () => {
    const client = await mount();
    expect(requestStale(client)).toBe(false);
    live = false;
    await refetch(client, "summary");
    expect(requestStale(client)).toBe(true);
  });

  it("refreshes again when the analysis of a capture started here finishes", async () => {
    live = false;
    captureState = "analysing";
    const client = await mount();
    expect(requestStale(client)).toBe(false); // the session was already over when the page loaded
    captureState = "ended";
    await refetch(client, "capture-status");
    expect(requestStale(client)).toBe(true);
  });

  it("refreshes what was opened when the server comes back after a gap", async () => {
    const client = await mount();
    serverUp = false;
    await refetch(client, "summary");
    expect(requestStale(client)).toBe(false); // the gap alone changes nothing
    serverUp = true;
    await refetch(client, "summary");
    expect(requestStale(client)).toBe(true);
  });

  it("does nothing while the session stays live", async () => {
    const client = await mount();
    await refetch(client, "summary");
    await refetch(client, "capture-status");
    expect(requestStale(client)).toBe(false);
  });
});
