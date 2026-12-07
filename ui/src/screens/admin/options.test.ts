import { describe, expect, it } from "vitest";
import { optionsText, parseOptions } from "./options";

describe("source settings text", () => {
  it("shows each setting as text, lists comma separated, and leaves key_env to its own field", () => {
    expect(optionsText({ key_env: "K", enabled: false, ttl_hours: 12, domains: ["a.com", "b.com"], window: "7d" })).toBe(
      "enabled: false\nttl_hours: 12\ndomains: a.com, b.com\nwindow: 7d",
    );
  });

  it("keeps booleans, numbers and lists through a round trip", () => {
    const original = { enabled: false, ttl_hours: 12, domains: ["a.com", "b.com"], app_domains: ["c.com"], path: "w.csv", window: "7d" };
    expect(parseOptions(optionsText(original), original)).toEqual(original);
  });

  it("keeps a setting the form cannot type exactly as it was", () => {
    const original = { nested: { days: 7 }, odd: ["a,b", "c"], zip: "007" };
    expect(parseOptions(optionsText(original), original)).toEqual(original);
  });

  it("types the known settings from their text", () => {
    expect(parseOptions("enabled: false\nttl_hours: 6\ndomains: a.com, b.com\napp_domains: c.com\npath: C:\\data\\w.csv")).toEqual({
      enabled: false,
      ttl_hours: 6,
      domains: ["a.com", "b.com"],
      app_domains: ["c.com"],
      path: "C:\\data\\w.csv",
    });
  });

  it("accepts the other spellings of on and off", () => {
    expect(parseOptions("enabled: No")).toEqual({ enabled: false });
    expect(parseOptions("enabled: ON")).toEqual({ enabled: true });
  });

  it("types an edited setting by what it was, and a new one by what it looks like", () => {
    expect(parseOptions("window: 8", { window: "7" })).toEqual({ window: "8" });
    expect(parseOptions("retries: 3", { retries: 2 })).toEqual({ retries: 3 });
    expect(parseOptions("tags: x y", { tags: ["a"] })).toEqual({ tags: ["x", "y"] });
    expect(parseOptions("retries: 3\nverbose: true\nwindow: 7d\npid: 007")).toEqual({ retries: 3, verbose: true, window: "7d", pid: "007" });
  });

  it("drops a setting left empty", () => {
    expect(parseOptions("enabled:\ndomains:\nwindow", { enabled: false, domains: ["a.com"] })).toEqual({});
  });

  it("names the setting that is wrong", () => {
    expect(parseOptions("enabled: maybe")).toBe('"enabled" must be true or false.');
    expect(parseOptions("ttl_hours: soon")).toBe('"ttl_hours" must be a number.');
    expect(parseOptions("ttl_hours: -2")).toBe('"ttl_hours" must be a number.');
    expect(parseOptions("Bad Name: 1")).toMatch(/"Bad Name" is not a setting name/);
  });
});
