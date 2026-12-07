import { describe, expect, it } from "vitest";
import { buildLocation, parseLocation, sameRoute } from "./route";

describe("parseLocation", () => {
  it("reads session, screen, query and run", () => {
    expect(parseLocation("/s/14/console", "?q=is%3Aadctx+level%3Aerror&run=2")).toEqual({
      session: 14,
      screen: "console",
      q: "is:adctx level:error",
      run: 2,
      auction: null,
    });
  });

  it("defaults to the brief and the latest session", () => {
    expect(parseLocation("/", "")).toEqual({ session: null, screen: "brief", q: "", run: null, auction: null });
    expect(parseLocation("/s/latest", "").session).toBe("latest");
    expect(parseLocation("/s/abc/live", "").session).toBeNull();
  });

  it("ignores a bad run", () => {
    expect(parseLocation("/s/1/brief", "?run=x").run).toBeNull();
  });
});

describe("buildLocation", () => {
  it("round-trips", () => {
    const route = { session: 3, screen: "_requests", q: 'cat:ssp host:"a b"', run: null, auction: null };
    const built = buildLocation(route);
    const [path, search = ""] = built.split("?");
    expect(parseLocation(path ?? "", `?${search}`)).toEqual(route);
  });

  it("omits empty query and run", () => {
    expect(buildLocation({ session: 1, screen: "brief", q: "  ", run: null, auction: null })).toBe("/s/1/brief");
    expect(buildLocation({ session: null, screen: "", q: "", run: 4, auction: null })).toBe("/s/latest/brief?run=4");
  });

  it("compares routes by URL", () => {
    expect(sameRoute({ session: 1, screen: "brief", q: "a ", run: null, auction: null }, { session: 1, screen: "brief", q: "a", run: null, auction: null })).toBe(true);
  });
});

describe("auction deep link", () => {
  it("reads and writes the selected auction as a", () => {
    expect(parseLocation("/s/5/auctions", "?a=656fe71c-1").auction).toBe("656fe71c-1");
    const route = { session: 5, screen: "auctions", q: "", run: null, auction: "656fe71c-1" };
    expect(buildLocation(route)).toBe("/s/5/auctions?a=656fe71c-1");
    expect(parseLocation("/s/5/auctions", "?a=").auction).toBeNull();
  });
});

describe("malformed percent-encoding", () => {
  it("keeps the raw text instead of throwing", () => {
    expect(() => parseLocation("/s/5/%E0%A4%A", "")).not.toThrow();
    expect(parseLocation("/s/5/100%", "").screen).toBe("100%");
    expect(parseLocation("/s/5/%E0%A4%A", "").session).toBe(5);
  });

  it("still decodes a good escape next to a bad one", () => {
    expect(parseLocation("/s/5/a%20b%", "").screen).toBe("a b%");
  });

  it("covers the Admin tab as well", () => {
    expect(parseLocation("/admin/%zz", "").admin).toBe("%zz");
    expect(parseLocation("/admin/bidders", "").admin).toBe("bidders");
  });

  it("tolerates a bad escape in the query string", () => {
    expect(() => parseLocation("/s/5/brief", "?q=100%&run=2")).not.toThrow();
    expect(parseLocation("/s/5/brief", "?q=100%&run=2").run).toBe(2);
  });
});
