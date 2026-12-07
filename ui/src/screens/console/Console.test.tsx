import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ConsoleEntry, ConsoleGroup, ConsoleResponse } from "../../api/console";
import { useScope } from "../../app/store";
import Console from "./Console";

const initial = useScope.getState();

const cors: ConsoleGroup = {
  key: "g1",
  level: "error",
  levels: { error: 2 },
  count: 2,
  message: "Access to fetch at 'https://api.rlcdn.com/api/identity/envelope?…' has been blocked by CORS policy",
  text: "Access to fetch at 'https://api.rlcdn.com/api/identity/envelope?pid=1' has been blocked by CORS policy <img src=x onerror=alert(1)>",
  normalised: "",
  vendor: "LiveRamp",
  category: "identity",
  ad_context: true,
  sources: ["javascript"],
  kinds: ["log"],
  target: "ad page",
  url: "https://medal.tv/ads/x",
  stack: null,
  first_seen: 100,
  last_seen: 130,
  linked: 2,
  requests: [{ method: "GET", host: "api.rlcdn.com", path: "/api/identity/envelope", state: "CORS MissingAllowOriginHeader", failed: true, count: 2, row: 41 }],
  histogram: [1, 0, 1],
  first_entry: 1,
};

function entry(id: number, row: number): ConsoleEntry {
  return {
    id, run_id: 1, kind: "log", level: "error", bucket: "error", source: "javascript", text: cors.text, url: null,
    line: null, col: null, stack: null, wall_time: 100 + id, truncated: false, network_request_id: null,
    target: { type: "page", url: null, title: null, ad_context: true }, vendor: "LiveRamp", category: "identity",
    ad_context: true, link: "url", group: "g1",
    request: {
      row, method: "GET", url: "https://api.rlcdn.com/api/identity/envelope?pid=1", host: "api.rlcdn.com",
      path: "/api/identity/envelope", status: 401, failed: true, canceled: false, error_text: "net::ERR_FAILED",
      cors_error: "MissingAllowOriginHeader", vendor: "LiveRamp", category: "identity", resource_type: "Fetch",
    },
  };
}

const base = {
  session_id: 2, total: 2, next_cursor: null, counts: { error: 2, warning: 0, info: 5, verbose: 1 },
  hidden: { level: 6, app: 0 }, timeline: { start: 0, end: 600, bin_s: 20, errors: [1, 1] },
  query: { q: "", terms: [], errors: [] },
};
const grouped: ConsoleResponse = { ...base, group: "message", groups: [cors] };
const entries: ConsoleResponse = { ...base, group: "none", items: [entry(1, 41), entry(2, 42)] };

beforeEach(() => {
  useScope.setState({ ...initial, session: 2, screen: "console" }, true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      // The lists ask the summary whether the session is live (to refresh); this one has ended.
      if (url.includes("/summary")) return new Response(JSON.stringify({ session: { live: false } }), { status: 200 });
      const body = url.includes("group=none") ? entries : grouped;
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Console />
    </QueryClientProvider>,
  );
}

describe("Console screen", () => {
  it("shows level chips with counts and the grouped message", async () => {
    mount();
    expect(await screen.findByText("LiveRamp")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Errors\s*2/ }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: /Info\s*5/ }).getAttribute("aria-pressed")).toBe("false");
    expect(screen.getByText(/2 linked requests, all failed/)).toBeTruthy();
    expect(useScope.getState().feedback.text).toBe("1 group, 2 messages");
  });

  it("opens the failed request of a CORS entry", async () => {
    mount();
    const entriesTable = await screen.findByLabelText("Entries of this group");
    await waitFor(() => expect(within(entriesTable).getAllByRole("row")).toHaveLength(3));
    // rows[0] is the header; double click (or Enter) activates an entry.
    fireEvent.doubleClick(within(entriesTable).getAllByRole("row")[2]!);
    expect(useScope.getState().drawer.row).toBe(42);
    fireEvent.click(screen.getByRole("button", { name: /Open request/ }));
    expect(useScope.getState().drawer.row).toBe(41);
  });

  it("shows message text as text, never as markup", async () => {
    const { container } = mount();
    await screen.findByText("LiveRamp");
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
  });
});
