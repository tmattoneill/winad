import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useScope } from "../../app/store";
import Brief from "./Brief";
import { finding, response } from "./fixtures";
import { MUTES_KEY, resetMutesCache } from "./mutes";

const initial = useScope.getState();
const summary = { session: { id: 14, label: "prebid11-test", live: false, started_at: 1_795_954_291, runs: [] } };

const timeouts = finding({
  id: "bidder.timeouts:OneTag",
  rule: "bidder.timeouts",
  severity: "warn",
  subject: "OneTag",
  title: "OneTag times out on 18% of bids requested",
  detail: "41 of 228 bids requested timed out (Prebid hooks).",
  evidence: {
    count: 41, label: "41 of 228", source: "hook", query: "is:bid vendor:OneTag", rows: 30, row: null,
    exact: false, note: "The bidder's HTTP bid requests.", query_errors: [],
  }, // prettier-ignore
});
const single = finding({
  id: "host.unclassified_post:i.example",
  rule: "host.unclassified_post",
  severity: "info",
  subject: "i.example",
  title: "Unclassified host i.example receives POSTs from the ad page",
  evidence: { ...finding().evidence, count: 1, label: "1 request", source: "network", query: "host:i.example", rows: 1, row: 77 },
});

function mount(findings = [finding(), timeouts, single]) {
  const payload = response(findings);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => new Response(JSON.stringify(String(url).includes("/findings") ? payload : summary))),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Brief />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useScope.setState({ ...initial, session: 14, screen: "brief" }, true);
  window.localStorage.clear();
  resetMutesCache();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("Brief", () => {
  it("renders the verdict, KPI tiles with deltas and the ranked findings", async () => {
    mount();
    expect(await screen.findByText("LiveRamp ID calls blocked by CORS")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Ads are serving, with 1 critical issue");
    expect(screen.getByText("-3.1 pt")).toBeTruthy();
    expect(screen.getAllByText("vs #12").length).toBeGreaterThan(0);
    expect(screen.getByText("3 open, 0 muted")).toBeTruthy();
    expect(screen.getByText("Changes since #12")).toBeTruthy();
    expect(screen.getByText("Smaato")).toBeTruthy();
  });

  it("Enter opens the evidence: the request list with the query, or the one request", async () => {
    mount();
    const list = await screen.findByRole("listbox");
    fireEvent.keyDown(list, { key: "ArrowDown" });
    fireEvent.keyDown(list, { key: "Enter" });
    expect(useScope.getState().screen).toBe("_requests");
    expect(useScope.getState().q).toBe("is:bid vendor:OneTag");

    useScope.setState({ screen: "brief", q: "" });
    fireEvent.keyDown(list, { key: "End" });
    fireEvent.keyDown(list, { key: "Enter" });
    expect(useScope.getState().drawer.row).toBe(77);
    expect(useScope.getState().screen).toBe("brief");
  });

  it("a finding that points at an auction links to it (click or a); insights get ◆", async () => {
    const late = finding({
      id: "bid.late:Index Exchange",
      rule: "bid.late",
      severity: "warn",
      subject: "Index Exchange",
      title: "Bid arrived after the auction closed",
      auction: "656fe71c-aaaa-bbbb",
    });
    const best = finding({ id: "insight.highest_bid:session", rule: "insight.highest_bid", severity: "insight", subject: "session", title: "Highest bid" });
    mount([late, best]);
    expect(await screen.findByText("INSIGHT")).toBeTruthy();
    expect(screen.getByText("◆")).toBeTruthy();
    useScope.setState({ q: "vendor:x" });
    fireEvent.click(screen.getByText("auction 656fe71c ›"));
    expect(useScope.getState()).toMatchObject({ screen: "auctions", auction: "656fe71c-aaaa-bbbb", q: "" });

    useScope.setState({ screen: "brief", auction: null });
    fireEvent.keyDown(screen.getByRole("listbox"), { key: "a" });
    expect(useScope.getState().auction).toBe("656fe71c-aaaa-bbbb");
  });

  it("KPI tiles click through with their filter", async () => {
    mount();
    fireEvent.click((await screen.findByText("Bid rate")).closest("button") as HTMLElement);
    expect(useScope.getState().screen).toBe("_requests");
    expect(useScope.getState().q).toBe("is:bid");
  });

  it("c copies a plain-text note", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    mount();
    const list = await screen.findByRole("listbox");
    await act(async () => {
      fireEvent.keyDown(list, { key: "c" });
    });
    expect(writeText).toHaveBeenCalledTimes(1);
    const text = (writeText.mock.calls[0] as unknown as [string])[0];
    expect(text.split("\n")[0]).toBe("[CRIT] LiveRamp ID calls blocked by CORS");
    expect(text).toContain("YieldScope session #14 (prebid11-test)");
    expect(await screen.findByText("Copied the note to the clipboard.")).toBeTruthy();
  });

  it("m mutes per rule and subject with a reason; the toggle shows muted findings", async () => {
    mount();
    const list = await screen.findByRole("listbox");
    fireEvent.keyDown(list, { key: "m" });
    const input = screen.getByLabelText("Why mute this finding");
    fireEvent.change(input, { target: { value: "known CORS issue, ticket open" } });
    fireEvent.submit(input.closest("form") as HTMLFormElement);

    expect(screen.queryByText("LiveRamp ID calls blocked by CORS")).toBeNull();
    expect(screen.getByText("2 open, 1 muted")).toBeTruthy();
    const stored = JSON.parse(window.localStorage.getItem(MUTES_KEY) ?? "{}");
    expect(stored["ids.provider_failing:LiveRamp"].reason).toBe("known CORS issue, ticket open");

    fireEvent.click(screen.getByLabelText(/show muted/));
    expect(screen.getByText("LiveRamp ID calls blocked by CORS")).toBeTruthy();
    expect(screen.getByText("Muted: known CORS issue, ticket open")).toBeTruthy();
    // m on a muted finding unmutes it
    fireEvent.keyDown(screen.getByRole("listbox"), { key: "m" });
    expect(screen.getByText("3 open, 0 muted")).toBeTruthy();
  });

  it("shows an empty state and an error state", async () => {
    mount([]);
    expect(await screen.findByText("No findings for this session.")).toBeTruthy();
    cleanup();
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: "not_found", message: "Session 14 not found." }), { status: 404 })));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <Brief />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Session 14 not found.")).toBeTruthy();
  });
});
