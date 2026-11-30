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

const saved = { ok: true, reload: { reloaded: true, restart_required: false, rules: 84, bidder_codes: 41 } };

type Call = { url: string; method: string; body: unknown };
let calls: Call[] = [];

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
  if (url.startsWith("/api/admin/rules")) return rules;
  if (url.startsWith("/api/admin/ignore-hosts")) return { packaged: ["medal.tv"], local: [] };
  if (url.startsWith("/api/sessions")) return { items: [{ id: 7, label: null, profile: "medal", started_at: 1, ended_at: 2 }] };
  return {};
}

beforeEach(() => {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      return new Response(JSON.stringify(respond(url, method)), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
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
});
