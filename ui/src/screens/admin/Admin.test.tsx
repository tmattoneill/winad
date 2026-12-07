import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { buildLocation, parseLocation } from "../../app/route";
import { routeOf, useScope } from "../../app/store";
import Admin from "./Admin";

const initial = useScope.getState();

const config = {
  data_dir: "C:\\Users\\me\\AppData\\Local\\WinAd",
  rules: {
    mode: "packaged", override_path: "", overlay_path: "", overlay_exists: false, overlay_error: null,
    overlay: {}, base: { rules: 84, bidder_codes: 40, ignore_hosts: 2, buyers: 12 },
    effective: { rules: 84, bidder_codes: 40, ignore_hosts: 2, buyers: 12 },
  },
  secrets_path: "x", enrichment_path: "y", enrichment_exists: false, capture_running: false, local_client: true,
};

const secrets = {
  path: "C:\\Users\\me\\AppData\\Local\\WinAd\\secrets.env",
  dev_path: null,
  dev_exists: false,
  local_client: true,
  items: [
    { name: "ADITUDE_API_KEY", label: "Aditude Insights API key", secret: true, set: false, source: null, last4: null, in_file: false },
    { name: "SINCERA_API_KEY", label: "Sincera publisher API key", secret: true, set: true, source: "file", last4: "cdef", in_file: true },
  ],
};

const bidders = {
  mode: "packaged",
  vendors: ["PubMatic", "The Trade Desk"],
  items: [
    { code: "pubmatic", vendor: "PubMatic", origin: "packaged", packaged_vendor: "PubMatic" },
    { code: "zzlocal", vendor: "Zed", origin: "local", packaged_vendor: null },
  ],
};

const unmapped = {
  session_id: 7,
  codes: [{ code: "zzcode", events: 12, ad_unit: "top", first_t: 1 }],
  stale_events: 0,
  unknown_bidder_hosts: [],
  unclassified_post_hosts: [{ host: "bid.zed.example", requests: 3, example: "https://bid.zed.example/x", now_vendor: null }],
};

const rules = {
  mode: "packaged",
  local: [],
  disable: [],
  packaged: [{ index: 0, vendor: "PubMatic", category: "ssp", match: { host_suffix: "pubmatic.com" }, disabled: false }],
  vendors: ["PubMatic"],
  categories: ["ssp", "identity"],
  match_keys: ["host_suffix", "host_contains", "path_contains", "path_regex"],
};

const noSections = { bidder: { map: {}, channels: {}, suffixes: {}, ignore: [] }, ad_unit: { map: {} }, media_type: { map: {} } };

const enrichment = {
  path: "C:\\Users\\me\\AppData\\Local\\WinAd\\enrichment.yaml",
  exists: true,
  error: null,
  types: ["ads_txt", "file"],
  always_on: ["ads_txt"],
  sources: [
    { name: "ads_txt", type: "ads_txt", options: {}, configured: false, enabled: true, key_env: null, key_set: false, mapping_path: null, mapping_exists: false },
    {
      name: "wrapper",
      type: "file",
      options: { path: "w.csv", enabled: false, ttl_hours: 12, domains: ["a.example", "b.example"] },
      configured: true,
      enabled: false,
      key_env: "SINCERA_API_KEY",
      key_set: true,
      mapping_path: "m.yaml",
      mapping_exists: false,
    },
  ],
};

const saved = { ok: true, reload: { reloaded: true, restart_required: false, rules: 84, bidder_codes: 41 } };

type Call = { url: string; method: string; body: unknown };
let calls: Call[] = [];
let failNext: { status: number; error: string; message: string } | null = null;
let confirmSpy: ReturnType<typeof vi.spyOn>;

function respond(url: string, method: string): unknown {
  if (method !== "GET") {
    if (url.startsWith("/api/admin/rules")) return { ...saved, dry_run: true, rules: 85, tests: [{ url: "https://bid.zed.example/x", vendor: "Zed", category: "ssp" }] };
    if (url.startsWith("/api/admin/reanalyse")) return { ok: true, session_id: 7, counts: { reclassified: 3, ad_event_vendors: 12 } };
    if (url.startsWith("/api/admin/secrets")) return { ok: true, item: secrets.items[0] };
    return saved;
  }
  if (url.startsWith("/api/admin/config")) return config;
  if (url.startsWith("/api/admin/secrets")) return secrets;
  if (url.startsWith("/api/admin/bidders")) return bidders;
  if (url.startsWith("/api/admin/unmapped")) return unmapped;
  if (url.startsWith("/api/admin/enrichment")) return enrichment;
  if (url.startsWith("/api/admin/mappings/wrapper/coverage")) return { available: false, message: "No snapshot yet." };
  if (url.startsWith("/api/admin/mappings/wrapper")) return { path: "m.yaml", exists: false, mapping: noSections };
  if (url.startsWith("/api/admin/rules")) return rules;
  if (url.startsWith("/api/admin/ignore-hosts")) return { packaged: ["medal.tv"], local: [] };
  if (url.startsWith("/api/sessions")) return { items: [{ id: 7, label: null, profile: "medal", started_at: 1, ended_at: 2 }] };
  return {};
}

beforeEach(() => {
  calls = [];
  failNext = null;
  confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (failNext && method !== "GET") {
        const { status, error, message } = failNext;
        failNext = null;
        return new Response(JSON.stringify({ error, message }), { status });
      }
      return new Response(JSON.stringify(respond(url, method)), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  confirmSpy.mockRestore();
  vi.unstubAllGlobals();
  useScope.setState(initial, true);
});

function renderAdmin(tab: string, path = `/admin/${tab}`) {
  useScope.setState({ ...initial, session: 7, admin: tab }, true);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Admin />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const writes = () => calls.filter((c) => c.method !== "GET");

describe("admin route", () => {
  it("parses and builds #/admin/<tab> without touching the session scope", () => {
    expect(parseLocation("/admin/bidders", "?code=zz")).toMatchObject({ admin: "bidders", session: null });
    expect(parseLocation("/admin", "").admin).toBe("keys");
    expect(buildLocation({ session: 3, screen: "live", q: "", run: null, auction: null, admin: "rules" })).toBe("/admin/rules");
    useScope.setState({ ...initial, session: 3, screen: "live" }, true);
    useScope.getState().setRoute(parseLocation("/admin/rules", ""));
    expect(useScope.getState()).toMatchObject({ session: 3, screen: "live", admin: "rules" });
    expect(buildLocation(routeOf(useScope.getState()))).toBe("/admin/rules");
    useScope.getState().setScreen("live"); // the same screen still leaves the panel
    expect(useScope.getState().admin).toBeNull();
    expect(buildLocation(routeOf(useScope.getState()))).toBe("/s/3/live");
  });
});

describe("Admin panel", () => {
  it("shows keys masked and saves a new one", async () => {
    renderAdmin("keys");
    expect(await screen.findByText("SINCERA_API_KEY")).toBeTruthy();
    expect(screen.getByText(/••••cdef/)).toBeTruthy();
    const input = screen.getByLabelText("New value for ADITUDE_API_KEY");
    expect((input as HTMLInputElement).type).toBe("password");
    fireEvent.change(input, { target: { value: "new-key-value-1234" } });
    fireEvent.click(within(input.closest("form") as HTMLElement).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0]).toEqual({ url: "/api/admin/secrets", method: "PUT", body: { name: "ADITUDE_API_KEY", value: "new-key-value-1234" } });
    confirmSpy.mockReturnValueOnce(false);
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(String(confirmSpy.mock.calls[0]?.[0])).toContain("SINCERA_API_KEY");
    expect(writes()).toHaveLength(1); // declined: nothing is cleared
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(writes()[1]).toMatchObject({ url: "/api/admin/secrets/SINCERA_API_KEY", method: "DELETE" }));
  });

  it("maps an unmapped code in one click and offers to re-analyse", async () => {
    renderAdmin("bidders");
    const input = await screen.findByLabelText("Vendor for zzcode");
    fireEvent.change(input, { target: { value: "Zed SSP" } });
    fireEvent.click(within(input.closest("form") as HTMLElement).getByRole("button", { name: "Map" }));
    await waitFor(() => expect(writes()[0]).toEqual({ url: "/api/admin/bidders", method: "PUT", body: { code: "zzcode", vendor: "Zed SSP" } }));
    expect(await screen.findByText(/zzcode → Zed SSP saved\. Rules reloaded\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Re-analyse session 7" }));
    await waitFor(() => expect(writes()[1]).toMatchObject({ url: "/api/admin/reanalyse?session=7", method: "POST" }));
    expect(await screen.findByText(/3 requests re-labelled, 12 hook events re-mapped/)).toBeTruthy();
  });

  it("pre-fills the code from ?code= and offers remove / revert", async () => {
    renderAdmin("bidders", "/admin/bidders?code=ZZLOCAL");
    expect(((await screen.findByLabelText("Bidder code")) as HTMLInputElement).value).toBe("zzlocal");
    const table = await screen.findByRole("table", { name: "Bidder codes" });
    const row = within(table).getByText("pubmatic").closest("tr") as HTMLElement;
    fireEvent.click(within(row).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(writes()[0]?.body).toEqual({ code: "pubmatic", vendor: null }));
  });

  it("checks a rule for a host without one before adding it", async () => {
    renderAdmin("rules");
    fireEvent.click(await screen.findByRole("button", { name: "Add a rule" }));
    fireEvent.change(screen.getByLabelText("Vendor"), { target: { value: "Zed" } });
    fireEvent.change(screen.getByLabelText("Test URLs"), { target: { value: "https://bid.zed.example/x" } });
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0]?.body).toEqual({
      rules: [{ vendor: "Zed", category: "ssp", match: { host_suffix: "bid.zed.example" } }],
      dry_run: true,
      test_urls: ["https://bid.zed.example/x"],
    });
    expect(await screen.findByText(/Valid: 85 rules in effect/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Add rule" }));
    await waitFor(() => expect(writes()[1]?.body).toEqual({ rules: [{ vendor: "Zed", category: "ssp", match: { host_suffix: "bid.zed.example" } }] }));
  });

  it("keeps a comma inside a query value and a test URL", async () => {
    renderAdmin("rules");
    fireEvent.change(await screen.findByLabelText("Vendor"), { target: { value: "Zed" } });
    fireEvent.change(screen.getByLabelText("Query contains"), { target: { value: "sizes=300x250,728x90" } });
    fireEvent.change(screen.getByLabelText("Test URLs"), { target: { value: "https://bid.zed.example/x?sizes=1,2\nhttps://bid.zed.example/y" } });
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0]?.body).toEqual({
      rules: [{ vendor: "Zed", category: "ssp", match: { query_contains: "sizes=300x250,728x90" } }],
      dry_run: true,
      test_urls: ["https://bid.zed.example/x?sizes=1,2", "https://bid.zed.example/y"],
    });
  });

  it("keeps the new rule on screen when the server refuses it", async () => {
    renderAdmin("rules");
    fireEvent.change(await screen.findByLabelText("Vendor"), { target: { value: "Zed" } });
    fireEvent.change(screen.getByLabelText("Path regex"), { target: { value: "(" } });
    failNext = { status: 400, error: "bad_request", message: "Not saved: bad path_regex" };
    fireEvent.click(screen.getByRole("button", { name: "Add rule" }));
    expect(await screen.findByText(/Not saved: bad path_regex/)).toBeTruthy();
    expect((screen.getByLabelText("Vendor") as HTMLInputElement).value).toBe("Zed");
    expect((screen.getByLabelText("Path regex") as HTMLInputElement).value).toBe("(");
  });

  it("asks before it removes an enrichment source", async () => {
    renderAdmin("enrichment");
    const table = await screen.findByRole("table", { name: "Enrichment sources" });
    const row = within(table).getByText("wrapper").closest("tr") as HTMLElement;
    confirmSpy.mockReturnValueOnce(false);
    fireEvent.click(within(row).getByRole("button", { name: "Remove" }));
    expect(String(confirmSpy.mock.calls[0]?.[0])).toContain("wrapper");
    expect(writes()).toHaveLength(0);
    fireEvent.click(within(row).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(writes()[0]).toEqual({ url: "/api/admin/enrichment/sources", method: "PUT", body: { name: "wrapper", settings: null } }));
  });

  it("saves an edited source with its settings still typed", async () => {
    renderAdmin("enrichment");
    const table = await screen.findByRole("table", { name: "Enrichment sources" });
    const row = within(table).getByText("wrapper").closest("tr") as HTMLElement;
    fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
    const settings = screen.getByLabelText("Settings") as HTMLTextAreaElement;
    expect(settings.value).toBe("path: w.csv\nenabled: false\nttl_hours: 12\ndomains: a.example, b.example");
    fireEvent.change(settings, { target: { value: `${settings.value}\nretries: 3` } });
    fireEvent.click(screen.getByRole("button", { name: "Save source" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0]).toEqual({
      url: "/api/admin/enrichment/sources",
      method: "PUT",
      body: {
        name: "wrapper",
        settings: { type: "file", key_env: "SINCERA_API_KEY", path: "w.csv", enabled: false, ttl_hours: 12, domains: ["a.example", "b.example"], retries: 3 },
      },
    });
  });

  it("adds a source with a new POST and shows the 409 for a name already in use", async () => {
    renderAdmin("enrichment");
    fireEvent.click(await screen.findByRole("button", { name: "Add source" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "wrapper" } });
    fireEvent.change(screen.getByLabelText("Settings"), { target: { value: "enabled: false\nwindow: 7d" } });
    failNext = { status: 409, error: "conflict", message: "A source named 'wrapper' already exists. Edit it, or choose another name." };
    fireEvent.click(screen.getByRole("button", { name: "Save source" }));
    expect(await screen.findByText(/already exists/)).toBeTruthy();
    expect(writes()[0]).toMatchObject({ url: "/api/admin/enrichment/sources", method: "POST" });
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "wrapper2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save source" }));
    await waitFor(() => expect(writes()).toHaveLength(2));
    expect(writes()[1]).toEqual({
      url: "/api/admin/enrichment/sources",
      method: "POST",
      body: { name: "wrapper2", settings: { type: "file", key_env: null, enabled: false, window: "7d" } },
    });
  });
});
