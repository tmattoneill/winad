import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiDelete, apiGet, apiPut, apiUrl, blobUrl, bootstrapToken, getToken, setToken } from "./client";

afterEach(() => {
  vi.unstubAllGlobals();
  setToken(null);
});

function stubFetch(status: number, body: unknown) {
  const fn = vi.fn(async () => new Response(typeof body === "string" ? body : JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fn);
  return fn;
}

describe("apiUrl", () => {
  it("prefixes /api and drops empty params", () => {
    expect(apiUrl("sessions")).toBe("/api/sessions");
    expect(apiUrl("/api/sessions/1/requests", { q: "cat:ssp", cursor: null, run: undefined, limit: 50 })).toBe(
      "/api/sessions/1/requests?q=cat%3Assp&limit=50",
    );
  });

  it("builds blob URLs", () => {
    expect(blobUrl("ab12")).toBe("/api/blobs/ab12");
  });
});

describe("apiGet", () => {
  it("returns JSON and sends the cookie", async () => {
    const fetch = stubFetch(200, { items: [1] });
    await expect(apiGet("sessions")).resolves.toEqual({ items: [1] });
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/sessions");
    expect(init.credentials).toBe("same-origin");
    expect((init.headers as Record<string, string>)["X-WinAd-Token"]).toBeUndefined();
  });

  it("sends a stored token as a header", async () => {
    const fetch = stubFetch(200, {});
    setToken("tok");
    await apiGet("sessions");
    const init = (fetch.mock.calls[0] as unknown as [string, RequestInit])[1];
    expect((init.headers as Record<string, string>)["X-WinAd-Token"]).toBe("tok");
  });

  it("turns error bodies into typed errors", async () => {
    stubFetch(401, { error: "unauthorized", message: "Open the link" });
    const err = await apiGet("sessions").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(401);
    expect((err as ApiError).code).toBe("unauthorized");
    expect((err as ApiError).unauthorized).toBe(true);
    expect((err as ApiError).message).toBe("Open the link");
  });

  it("copes with non-JSON errors and network failures", async () => {
    stubFetch(502, "<html>bad gateway</html>");
    const err = (await apiGet("x").catch((e: unknown) => e)) as ApiError;
    expect([err.status, err.code]).toEqual([502, "http_error"]);
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    const net = (await apiGet("x").catch((e: unknown) => e)) as ApiError;
    expect([net.status, net.code]).toEqual([0, "network"]);
  });
});

describe("apiPut / apiDelete", () => {
  it("sends a JSON body with PUT", async () => {
    const fetch = stubFetch(200, { ok: true });
    await expect(apiPut("admin/bidders", { code: "rise", vendor: "Rise" })).resolves.toEqual({ ok: true });
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/admin/bidders");
    expect(init.method).toBe("PUT");
    expect(init.body).toBe(JSON.stringify({ code: "rise", vendor: "Rise" }));
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });

  it("sends DELETE without a body and surfaces errors", async () => {
    const fetch = stubFetch(403, { error: "forbidden", message: "only from this machine" });
    const err = (await apiDelete("admin/secrets/X").catch((e: unknown) => e)) as ApiError;
    const init = (fetch.mock.calls[0] as unknown as [string, RequestInit])[1];
    expect(init.method).toBe("DELETE");
    expect(init.body).toBeUndefined();
    expect([err.status, err.code, err.message]).toEqual([403, "forbidden", "only from this machine"]);
  });
});

describe("bootstrapToken", () => {
  it("keeps a ?token= and strips it from the address bar", () => {
    const replaceState = vi.fn();
    const loc = { search: "?token=abc&x=1", pathname: "/", hash: "#/s/1/brief" } as Location;
    expect(bootstrapToken(loc, { state: null, replaceState } as unknown as History)).toBe("abc");
    expect(getToken()).toBe("abc");
    expect(replaceState).toHaveBeenCalledWith(null, "", "/?x=1#/s/1/brief");
  });

  it("does nothing without a token", () => {
    const replaceState = vi.fn();
    const loc = { search: "", pathname: "/", hash: "" } as Location;
    expect(bootstrapToken(loc, { state: null, replaceState } as unknown as History)).toBeNull();
    expect(replaceState).not.toHaveBeenCalled();
  });
});
