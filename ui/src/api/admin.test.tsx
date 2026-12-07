import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useReload, useSaveBidder, useSaveRules, useSetSecret } from "./admin";

/** One query of each kind the shell holds, so the tests can see which a save marks stale. */
const SEEDED: (readonly unknown[])[] = [
  ["admin", "rules"],
  ["admin", "secrets"],
  ["summary", 1],
  ["findings", 1, null],
  ["auctions", 1, "", "-time", null],
  ["sessions"],
  ["capture-status"],
  ["capture-profiles"],
];

let body: unknown;

beforeEach(() => {
  body = { ok: true };
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { status: 200 })));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  for (const key of SEEDED) client.setQueryData(key, { seeded: true });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  /** The first key segment of every seeded query that is now marked stale. */
  const stale = () => SEEDED.filter((key) => client.getQueryState(key)?.isInvalidated).map((key) => String(key[0]) + (key[0] === "admin" ? `.${String(key[1])}` : ""));
  return { client, wrapper, stale };
}

describe("admin saves", () => {
  it("refresh nothing on a dry run (the Rules check)", async () => {
    body = { ok: true, dry_run: true, rules: 3, tests: [] };
    const { wrapper, stale } = setup();
    const { result } = renderHook(() => useSaveRules(), { wrapper });
    await act(() => result.current.mutateAsync({ rules: [], dry_run: true, test_urls: ["https://x.test/"] }));
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stale()).toEqual([]);
  });

  it("refresh the settings and the rule-dependent data on a real rules save, and no more", async () => {
    body = { ok: true, rules: 4, tests: [] };
    const { wrapper, stale } = setup();
    const { result } = renderHook(() => useSaveRules(), { wrapper });
    await act(() => result.current.mutateAsync({ rules: [] }));
    expect(stale().sort()).toEqual(
      ["admin.rules", "admin.secrets", "auctions", "findings", "sessions", "summary"].sort(),
    );
  });

  it("leave capture control alone when a bidder code changes", async () => {
    const { wrapper, stale } = setup();
    const { result } = renderHook(() => useSaveBidder(), { wrapper });
    await act(() => result.current.mutateAsync({ code: "acme", vendor: "Acme" }));
    expect(stale()).not.toContain("capture-status");
    expect(stale()).not.toContain("capture-profiles");
    expect(stale()).toContain("findings");
  });

  it("do not touch session data when a secret changes", async () => {
    const { wrapper, stale } = setup();
    const { result } = renderHook(() => useSetSecret(), { wrapper });
    await act(() => result.current.mutateAsync({ name: "SINCERA_API_KEY", value: "k" }));
    expect(stale()).toEqual(["admin.rules", "admin.secrets"]);
  });

  it("refresh again after a reload of the rules, which is not a dry run", async () => {
    body = { reloaded: true, restart_required: false, rules: 1, bidder_codes: 2 };
    const { wrapper, stale } = setup();
    const { result } = renderHook(() => useReload(), { wrapper });
    await act(() => result.current.mutateAsync());
    expect(stale()).toContain("findings");
  });
});
