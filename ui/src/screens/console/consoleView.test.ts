import { describe, expect, it } from "vitest";
import type { ConsoleGroup } from "../../api/console";
import {
  bars,
  binLabel,
  feedbackText,
  fmtRate,
  groupAsNote,
  groupNote,
  groupSources,
  hiddenNote,
  position,
  requestState,
  severityOf,
  shortUrl,
  sourceLabel,
  stackLines,
  targetLabel,
} from "./consoleView";

function group(over: Partial<ConsoleGroup> = {}): ConsoleGroup {
  return {
    key: "k",
    level: "error",
    levels: { error: 304 },
    count: 304,
    message: "Access to fetch at 'https://api.rlcdn.com/api/identity/envelope?pid=1' has been blocked by CORS policy",
    text: null,
    normalised: "",
    vendor: "LiveRamp",
    category: "identity",
    ad_context: true,
    sources: ["javascript"],
    kinds: ["log"],
    target: "ad page",
    url: null,
    stack: null,
    first_seen: 1000,
    last_seen: 1000 + 303 * 30,
    linked: 304,
    requests: [
      { method: "GET", host: "api.rlcdn.com", path: "/api/identity/envelope", state: "CORS MissingAllowOriginHeader", failed: true, count: 304, row: 9 },
    ],
    histogram: [1, 2],
    first_entry: 1,
    ...over,
  };
}

describe("console display logic", () => {
  it("maps levels to glyph severities", () => {
    expect(severityOf("error")).toBe("crit");
    expect(severityOf("warning")).toBe("warn");
    expect(severityOf("info")).toBe("info");
    expect(severityOf("verbose")).toBe("ref");
  });

  it("names sources", () => {
    expect(sourceLabel("exception", "javascript")).toBe("exception");
    expect(sourceLabel("console", "console-api")).toBe("console API");
    expect(sourceLabel("log", "network")).toBe("network log");
    expect(groupSources({ kinds: ["log"], sources: ["javascript", "network"] })).toBe("javascript log, network log");
    expect(groupSources({ kinds: ["console"], sources: ["console-api"] })).toBe("console API");
  });

  it("labels targets", () => {
    expect(targetLabel({ target: { type: "page", url: null, title: null, ad_context: true } })).toBe("ad page");
    expect(targetLabel({ target: { type: "iframe", url: null, title: null, ad_context: true } })).toBe("iframe");
    expect(targetLabel({ target: null })).toBe("unknown");
  });

  it("shortens URLs and keeps a marker for the query", () => {
    expect(shortUrl("https://api.rlcdn.com/api/identity/envelope?pid=1&gdpr=1")).toBe("api.rlcdn.com/api/identity/envelope?…");
    expect(shortUrl("https://a.example/x")).toBe("a.example/x");
    expect(shortUrl("https://a.example/" + "y".repeat(100), 20)).toHaveLength(20);
    expect(shortUrl(null)).toBe("");
    expect(position("https://a.example/ats.js", 1, 5)).toBe("a.example/ats.js:1:5");
    expect(position(null, 1, 1)).toBe("");
  });

  it("prints stacks like DevTools (1-based lines)", () => {
    expect(stackLines([{ functionName: "fetchEnvelope", url: "https://a.example/ats.js?v=1", lineNumber: 0, columnNumber: 9 }])).toEqual([
      "at fetchEnvelope (a.example/ats.js?…:1:10)",
    ]);
    expect(stackLines([{ url: "" }])).toEqual(["at (anonymous) (native)"]);
    expect(stackLines(null)).toEqual([]);
  });

  it("summarises a group under its message", () => {
    expect(groupNote(group())).toBe("304 linked requests, all failed, about 2.0 / min");
    const mixed = group({ levels: { error: 3, warning: 2 }, count: 5, linked: 0, requests: [], first_seen: 1, last_seen: 1 });
    expect(groupNote(mixed)).toBe("3 error, 2 warning");
  });

  it("formats rates", () => {
    expect(fmtRate(41, 60)).toBe("about 40 / min");
    expect(fmtRate(3, 60)).toBe("about 2.0 / min");
    expect(fmtRate(3, 0.4)).toBe("all within 1 s");
    expect(fmtRate(2, 3600)).toBe("one every 60 min");
    expect(fmtRate(1, 0)).toBe("1 time");
  });

  it("names request states and bins", () => {
    expect(requestState({ state: "CORS MissingAllowOriginHeader" })).toBe("CORS blocked");
    expect(requestState({ state: "404" })).toBe("404");
    expect(binLabel(20)).toBe("20 s");
    expect(binLabel(240)).toBe("4 min");
    expect(binLabel(7200)).toBe("2.0 h");
  });

  it("scales histogram bars to the max", () => {
    expect(bars([0, 2, 4])).toEqual([0, 0.5, 1]);
    expect(bars([0, 0])).toEqual([0, 0]);
    expect(bars([])).toEqual([]);
  });

  it("writes feedback and hidden notes", () => {
    expect(feedbackText(7, 414)).toBe("7 groups, 414 messages");
    expect(feedbackText(1, 1)).toBe("1 group, 1 message");
    expect(feedbackText(null, 1204)).toBe("1,204 messages");
    expect(hiddenNote({ level: 1204, app: 212 })).toBe(
      "1,204 messages at hidden levels and 212 app messages (not ad context) hidden by the filter.",
    );
    expect(hiddenNote({ level: 0, app: 0 })).toBeNull();
  });

  it("copies a group as a plain-text note", () => {
    const note = groupAsNote(group(), 2);
    expect(note.split("\n")[0]).toBe("ERROR LiveRamp: 304 occurrences (WinAd session 2)");
    expect(note).toContain("GET api.rlcdn.com/api/identity/envelope  CORS blocked  x304");
  });
});
