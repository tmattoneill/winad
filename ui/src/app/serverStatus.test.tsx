import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import Header from "./Header";
import { serverUnreachable, type PollState } from "./serverStatus";
import { useScope } from "./store";
import Ticker from "./Ticker";

const initial = useScope.getState();

const network = new ApiError(0, "network", "Cannot reach the YieldScope server.");

function poll(over: Partial<PollState>): PollState {
  return { error: null, errorUpdatedAt: 0, dataUpdatedAt: 0, ...over };
}

describe("serverUnreachable", () => {
  it("is false while every poll works", () => {
    expect(serverUnreachable([poll({ dataUpdatedAt: 10 }), poll({ dataUpdatedAt: 12 })])).toBe(false);
    expect(serverUnreachable([])).toBe(false);
  });

  it("is true when a poll gave up on a network error and nothing has worked since", () => {
    expect(serverUnreachable([poll({ error: network, errorUpdatedAt: 20, dataUpdatedAt: 10 })])).toBe(true);
    expect(serverUnreachable([poll({ error: network, errorUpdatedAt: 20 }), poll({ dataUpdatedAt: 5 })])).toBe(true);
  });

  it("is false again once any poll succeeds after the failure", () => {
    expect(serverUnreachable([poll({ error: network, errorUpdatedAt: 20 }), poll({ dataUpdatedAt: 30 })])).toBe(false);
  });

  it("ignores errors the server itself sent: it is up", () => {
    const refused = new ApiError(500, "server_error", "boom");
    const unauthorized = new ApiError(401, "unauthorized", "no token");
    expect(serverUnreachable([poll({ error: refused, errorUpdatedAt: 20 })])).toBe(false);
    expect(serverUnreachable([poll({ error: unauthorized, errorUpdatedAt: 20 })])).toBe(false);
    expect(serverUnreachable([poll({ error: new Error("odd"), errorUpdatedAt: 20 })])).toBe(false);
  });

  it("is false once any poll gets an HTTP answer after the failure, even an error", () => {
    // A restarted `winad ui` has a new token, so every poll gets a 401; the summary of a closed
    // session never polls again and keeps its old network error. The server is back all the same.
    const unauthorized = new ApiError(401, "unauthorized", "no token");
    const stale = poll({ error: network, errorUpdatedAt: 20, dataUpdatedAt: 5 });
    expect(serverUnreachable([stale, poll({ error: unauthorized, errorUpdatedAt: 30, dataUpdatedAt: 5 })])).toBe(false);
    expect(serverUnreachable([stale, poll({ error: unauthorized, errorUpdatedAt: 15 })])).toBe(true);
  });
});

let serverUp: boolean;

beforeEach(() => {
  serverUp = false;
  useScope.setState({ ...initial, session: 7 }, true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (!serverUp) throw new TypeError("Failed to fetch");
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
      if (url.includes("/summary")) return json(summary);
      if (url.includes("capture/status")) return json({ state: "idle", running: false, session_id: null });
      if (url.endsWith("/api/sessions")) return json({ items: [] });
      return json({ error: "not_found", message: "no such thing in this test" }, 404);
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const summary = {
  session: { id: 7, live: true, ended_at: null, end_reason: null, runs: [] },
  duration_s: 60, requests: 10, ad_requests: 2, ad_share: 20, auctions: 1, bids: 1, wins: 0,
  observed_value: { values: [], note: "" },
};

function mount(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // What the page showed while the server was still up.
  client.setQueryData(["summary", 7], summary);
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

describe("when the server goes away mid-capture", () => {
  it("the header stops saying LIVE and says the server is not reachable", async () => {
    mount(<Header />);
    await waitFor(() => expect(screen.getByRole("status").textContent).toMatch(/NOT REACHABLE/i));
    expect(screen.queryByText("LIVE")).toBeNull();
    expect(screen.getByRole("status").getAttribute("title")).toMatch(/winad ui/);
  });

  it("the footer says so too, next to the last numbers", async () => {
    mount(<Ticker />);
    const notice = await screen.findByText(/server not reachable/i);
    expect(notice.getAttribute("role")).toBe("alert");
    expect(screen.getByText("req")).toBeTruthy(); // the last known numbers stay
  });

  it("the header shows LIVE while the server answers", async () => {
    serverUp = true;
    mount(<Header />);
    expect(await screen.findByText("LIVE")).toBeTruthy();
    expect(screen.queryByText(/not reachable/i)).toBeNull();
  });
});
