import { describe, expect, it } from "vitest";
import { finding } from "./fixtures";
import { evidenceText, impactText, noteText } from "./note";

describe("copy as note", () => {
  it("is plain text with the numbers, evidence, impact and next action", () => {
    const text = noteText(finding(), { sessionId: 2, sessionLabel: "soak-2h", when: "29/11/2026, 10:24" });
    expect(text).toBe(
      [
        "[CRIT] LiveRamp ID calls blocked by CORS",
        "309 of 329 requests failed (94%), mostly to api.rlcdn.com.",
        'Evidence: 309 of 329 failed (network + console). Query: vendor:LiveRamp -vendor:"LiveRamp (Launchpad)" is:failed',
        "Impact: 309 wasted requests",
        "Next: Ask LiveRamp whether the app origin is allowed on its envelope API (CORS).",
        "YieldScope session #2 (soak-2h), 29/11/2026, 10:24; rule ids.provider_failing",
      ].join("\n"),
    );
    expect(text).not.toMatch(/<[a-z]/i);
  });

  it("says what the rows are when they are not the count (hook evidence)", () => {
    const f = finding({
      severity: "warn",
      evidence: {
        ...finding().evidence,
        count: 245,
        label: "245 of 615",
        source: "hook",
        query: "is:bid vendor:OpenX",
        rows: 16,
        exact: false,
        note: "The bidder's HTTP bid requests; the timeouts are Prebid hook events.",
      },
    });
    expect(evidenceText(f)).toBe(
      "245 of 615 (hook). Query: is:bid vendor:OpenX (16 rows: The bidder's HTTP bid requests; the timeouts are Prebid hook events.)",
    );
    expect(noteText(f, { sessionId: 4 }).split("\n")[0]).toBe("[WARN] LiveRamp ID calls blocked by CORS");
    expect(noteText(f, { sessionId: 4 }).split("\n").at(-1)).toBe("YieldScope session #4; rule ids.provider_failing");
  });

  it("labels value at risk as an upper bound and leaves out an empty impact", () => {
    expect(
      impactText({
        auctions_share: 0.4,
        auctions_affected: 2,
        latency_ms: 1720,
        value_at_risk: [{ currency: "USD", value: 0.0025, upper_bound: true }],
      }),
    ).toBe("40% of auctions affected (2); latency 1720 ms; value at risk $0.0025 (upper bound)");
    const text = noteText(finding({ impact: {} }), { sessionId: 1 });
    expect(text).not.toContain("Impact:");
  });
});
