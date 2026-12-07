import { describe, expect, it } from "vitest";
import type { AdEvent, BidderRow, ConsoleEvent, Hello, Meters, RequestEvent, Snapshot, Tick } from "../../api/live";
import { followsBidder, initialLive, liveReducer, TAIL_MAX, visibleLines, type LiveAction, type LiveState } from "./reducer";
import { lineFor, tagFor, TAG_TONE } from "./tags";

const meters = (over: Partial<Meters> = {}): Meters => ({
  duration_s: 60,
  auctions: 2,
  auctions_per_min: 2,
  refresh_gap_median_s: 30,
  bids: 1,
  slots: 4,
  requests: 2,
  bid_rate: 25,
  in_flight: 0,
  in_flight_source: "hooks",
  timeouts: 0,
  timeout_rate: 0,
  top_timeout: null,
  observed: [],
  rendered_wins: 0,
  gam_renders: 0,
  running_auction: null,
  spark_span_s: 60,
  hooks: true,
  ...over,
});

const row = (bidder: string, over: Partial<BidderRow> = {}): BidderRow => ({
  bidder,
  category: "ssp",
  path: "client",
  req: 2,
  net_req: 2,
  slots: 4,
  open: 0,
  bids: 1,
  no_bids: 1,
  bid_rate: 25,
  won: 0,
  timeouts: 0,
  errors: 0,
  median_ms: 200,
  p95_ms: 300,
  latency_source: "network",
  last_cpm: 1.2,
  max_cpm: 1.2,
  currency: "USD",
  obs: [],
  obs_value: null,
  obs_currency: null,
  rendered: 0,
  bought: 0,
  spark: new Array(60).fill(0),
  state: "healthy",
  last_row: null,
  last_t: null,
  ...over,
});

const hello = (source: Hello["source"] = "poll", live = true): Hello => ({
  source,
  live,
  interval: 1,
  query: { q: "", terms: [], errors: [] },
  session: { id: 7, label: "t", profile: "medal", started_at: 1000, ended_at: live ? null : 1100, end_reason: live ? null : "stopped by user", live },
});

const request = (over: Partial<RequestEvent> = {}): RequestEvent => ({
  kind: "request",
  t: 1001,
  row: 11,
  run_id: 1,
  request_id: "r1",
  seq: 0,
  vendor: "PubMatic",
  category: "ssp",
  host: "hbopenbid.pubmatic.com",
  method: "POST",
  url: "https://hbopenbid.pubmatic.com/translator?source=prebid-client",
  type: "XHR",
  status: 200,
  outcome: "finished",
  failed: false,
  canceled: false,
  ms: 212,
  size: 900,
  ad_context: true,
  error: null,
  ...over,
});

const adEvent = (type: string, over: Partial<AdEvent> = {}): AdEvent => ({
  kind: "ad_event",
  t: 1002,
  row: null,
  run_id: 1,
  library: "prebid",
  type,
  auction_id: "A1",
  ad_unit: "sidebar_300x250",
  bidder: "pubmatic",
  vendor: "PubMatic",
  cpm: type === "bidResponse" || type === "bidWon" ? 1.84 : null,
  currency: "USD",
  size: "300x250",
  media_type: "banner",
  source: "client",
  ttr: 212,
  status: null,
  ad_id: null,
  slots: null,
  timeout: null,
  backfill: false,
  ...over,
});

const consoleError: ConsoleEvent = {
  kind: "console",
  t: 1003,
  row: 5,
  run_id: 1,
  level: "error",
  source: "network",
  text: "Access to fetch at 'https://api.rlcdn.com/api/identity/envelope' has been blocked by CORS policy\nmore",
  url: "https://api.rlcdn.com/api/identity/envelope",
};

const snapshot = (over: Partial<Snapshot> = {}): Snapshot => ({
  session_id: 7,
  live: true,
  final: false,
  now: 1010,
  rows: [row("PubMatic"), row("Magnite", { bids: 0, state: "silent" })],
  meters: meters(),
  events: [request()],
  ...over,
});

const tick = (over: Partial<Tick> = {}): Tick => ({
  live: true,
  now: 1011,
  rows: [row("PubMatic", { bids: 2 })],
  meters: meters({ bids: 2 }),
  counters: { records: 10 },
  dropped: 0,
  idle_s: 0.4,
  ...over,
});

function run(actions: LiveAction[], from: LiveState = initialLive): LiveState {
  return actions.reduce(liveReducer, from);
}

describe("liveReducer", () => {
  it("builds state from hello, snapshot, events and ticks", () => {
    const s = run([
      { event: "hello", data: hello() },
      { event: "snapshot", data: snapshot() },
      { event: "ad_event", data: adEvent("bidResponse") },
      { event: "console", data: consoleError },
      { event: "tick", data: tick() },
    ]);
    expect(s.connection).toBe("open");
    expect(s.live).toBe(true);
    expect(s.tail.map((l) => l.tag)).toEqual(["REQ", "BID", "ERR"]);
    expect(s.rows).toHaveLength(1); // a tick replaces the rows
    expect(s.rows[0]?.bids).toBe(2);
    expect(s.meters?.bids).toBe(2);
    expect(s.counters).toEqual({ records: 10 });
    expect(s.idleS).toBe(0.4);
    expect(s.lastEventAt).toBe(1003);
  });

  it("queues lines while paused and flushes them on resume", () => {
    let s = run([{ event: "hello", data: hello() }, { event: "snapshot", data: snapshot({ events: [] }) }]);
    s = run([{ event: "pause" }, { event: "ad_event", data: adEvent("noBid") }, { event: "ad_event", data: adEvent("bidTimeout") }], s);
    expect(s.paused).toBe(true);
    expect(s.tail).toHaveLength(0);
    expect(s.queued.map((l) => l.tag)).toEqual(["NOBID", "TMO"]);
    // ticks still update the table while paused
    s = liveReducer(s, { event: "tick", data: tick() });
    expect(s.rows[0]?.bids).toBe(2);
    s = liveReducer(s, { event: "pause" });
    expect(s.paused).toBe(false);
    expect(s.queued).toHaveLength(0);
    expect(s.tail.map((l) => l.tag)).toEqual(["NOBID", "TMO"]);
  });

  it("keeps the tail bounded", () => {
    let s = run([{ event: "hello", data: hello() }, { event: "snapshot", data: snapshot({ events: [] }) }]);
    for (let i = 0; i < TAIL_MAX + 25; i++) s = liveReducer(s, { event: "request", data: request({ row: i }) });
    expect(s.tail).toHaveLength(TAIL_MAX);
    expect(s.tail[s.tail.length - 1]?.row).toBe(TAIL_MAX + 24);
  });

  it("a reconnect snapshot replaces the tail", () => {
    let s = run([{ event: "hello", data: hello() }, { event: "snapshot", data: snapshot() }]);
    s = liveReducer(s, { event: "connection", data: "reconnecting" });
    expect(s.connection).toBe("reconnecting");
    s = run([{ event: "hello", data: hello() }, { event: "snapshot", data: snapshot({ events: [request({ row: 99 })] }) }], s);
    expect(s.connection).toBe("open");
    expect(s.tail.map((l) => l.row)).toEqual([99]);
  });

  it("ends with the final snapshot and ignores later connection noise", () => {
    const s = run([
      { event: "hello", data: hello("store", false) },
      { event: "snapshot", data: snapshot({ live: false, final: true }) },
      { event: "end", data: { session_id: 7, reason: "stopped by user" } },
      { event: "connection", data: "reconnecting" },
    ]);
    expect(s.ended?.reason).toBe("stopped by user");
    expect(s.final).toBe(true);
    expect(s.live).toBe(false);
    expect(s.connection).toBe("closed");
    expect(s.rows).toHaveLength(2);
  });

  it("counts requests in flight from request_start", () => {
    const start = { kind: "request_start" as const, t: 1, run_id: 1, request_id: "r1", vendor: "PubMatic", category: "ssp", host: null, method: "POST", url: "https://x/", type: "XHR", ad_context: false };
    let s = run([{ event: "request_start", data: start }, { event: "request_start", data: { ...start, request_id: "r2" } }]);
    expect(s.inFlight).toBe(2);
    s = liveReducer(s, { event: "request", data: request() });
    expect(s.inFlight).toBe(1);
    expect(s.tail).toHaveLength(1);
  });

  it("filters errors only and follows a bidder", () => {
    const s = run([
      { event: "hello", data: hello() },
      { event: "snapshot", data: snapshot({ events: [request(), request({ row: 12, failed: true, status: 500 }), consoleError] }) },
    ]);
    expect(visibleLines(s.tail, true).map((l) => l.key)).toEqual(["request:12", "console:5"]);
    expect(visibleLines(s.tail, true)[1]?.row).toBeNull(); // only request lines open the drawer
    expect(s.tail.filter((l) => followsBidder(l, "PubMatic")).length).toBe(2);
    expect(followsBidder(s.tail[0]!, null)).toBe(false);
  });
});

describe("tags", () => {
  it("tags events in path order", () => {
    expect(tagFor(request())).toBe("REQ");
    expect(tagFor(request({ failed: true }))).toBe("ERR");
    expect(tagFor(request({ category: "identity" }))).toBe("SYNC");
    expect(tagFor(request({ category: "ad_server", url: "https://securepubads.g.doubleclick.net/gampad/ads?iu=x" }))).toBe("GAM");
    expect(tagFor(request({ category: "video", url: "https://x/vast.xml" }))).toBe("VAST");
    expect(tagFor(adEvent("bidResponse"))).toBe("BID");
    expect(tagFor(adEvent("noBid"))).toBe("NOBID");
    expect(tagFor(adEvent("bidTimeout"))).toBe("TMO");
    expect(tagFor(adEvent("bidWon"))).toBe("WIN");
    expect(tagFor(adEvent("slotRenderEnded", { library: "gpt" }))).toBe("RND");
    expect(tagFor(adEvent("impressionViewable", { library: "gpt" }))).toBe("VIEW");
    expect(tagFor(adEvent("adRenderFailed"))).toBe("ERR");
    expect(tagFor(consoleError)).toBe("ERR");
    expect(tagFor(adEvent("somethingNew"))).toBe("EVT");
  });

  it("describes lines for the tail", () => {
    const bid = lineFor(adEvent("bidResponse", { source: "s2s", bidder: "ix_s2s" }), 1);
    expect(bid).toMatchObject({ who: "ix_s2s", where: "sidebar_300x250", cpm: 1.84, ms: 212, detail: "300x250, s2s" });
    const req = lineFor(request(), 2);
    expect(req.row).toBe(11);
    expect(req.detail).toBe("200 POST /translator?source=prebid-client");
    const err = lineFor(consoleError, 3);
    expect(err.who).toBe("api.rlcdn.com");
    expect(err.detail.includes("\n")).toBe(false);
    expect(lineFor(adEvent("noBid"), 4).key).not.toBe(lineFor(adEvent("noBid"), 5).key);
  });
});

describe("tags: empty slots and hook events the capture cut or dropped", () => {
  it("tags an empty GPT slot as empty, not rendered", () => {
    const empty = adEvent("slotRenderEnded", { library: "gpt", status: "empty" });
    expect(tagFor(empty)).toBe("EMPTY");
    expect(TAG_TONE[tagFor(empty)]).toBe("warn");
    expect(lineFor(empty, 1)).toMatchObject({ tag: "EMPTY", detail: "empty slot", error: false });
    const filled = adEvent("slotRenderEnded", { library: "gpt", status: "filled", size: "300x250" });
    expect(tagFor(filled)).toBe("RND");
    expect(lineFor(filled, 2).detail).toBe("rendered 300x250");
  });

  it("shows a dropped hook event as a warning row with its reason and size", () => {
    const dropped = {
      ...adEvent("hookDropped", { library: "winad", bidder: null, vendor: null, ad_unit: null, row: 40 }),
      dropped: { reason: "oversized", bytes: 5_452_595, lib: "prebid", type: "auctionEnd" },
    };
    expect(tagFor(dropped)).toBe("HOOK");
    expect(TAG_TONE.HOOK).toBe("warn");
    const line = lineFor(dropped, 1);
    expect(line.detail).toBe("hook event dropped: oversized, 5.2 MB (prebid auctionEnd)");
    expect(line.error).toBe(true); // survives "errors only": the capture lost data
    expect(line.who).toBe("winad");
  });

  it("names a dropped hook event even when the server sends no detail", () => {
    const line = lineFor(adEvent("hookDropped", { library: "winad", bidder: null }), 1);
    expect(line.tag).toBe("HOOK");
    expect(line.detail).toBe("hook event dropped");
  });

  it("marks a hook event whose payload was cut to fit", () => {
    const cut = {
      ...adEvent("auctionEnd", { row: 41 }),
      truncated: { original_bytes: 131_072, limit_bytes: 65_536, fields: ["data.targeting"] },
    };
    const line = lineFor(cut, 1);
    expect(line.tag).toBe("AUC");
    expect(line.cut).toBe("payload cut to fit: 128.0 KB to 64.0 KB (data.targeting)");
    expect(lineFor(adEvent("auctionEnd"), 2).cut).toBeNull();
  });

  it("ignores a truncated mark that is not an object (the page can send any payload)", () => {
    const odd = { ...adEvent("bidResponse"), truncated: "yes" } as unknown as Parameters<typeof lineFor>[0];
    expect(lineFor(odd, 1).cut).toBeNull();
  });
});
