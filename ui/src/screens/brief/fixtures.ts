// Sample findings payloads for the Brief tests (synthetic numbers, no captured data).

import type { Finding, FindingsResponse, Kpi } from "../../api/findings";

export function finding(over: Partial<Finding> = {}): Finding {
  return {
    id: "ids.provider_failing:LiveRamp",
    rule: "ids.provider_failing",
    severity: "critical",
    subject: "LiveRamp",
    title: "LiveRamp ID calls blocked by CORS",
    detail: "309 of 329 requests failed (94%), mostly to api.rlcdn.com.",
    evidence: {
      count: 309,
      label: "309 of 329 failed",
      source: "network + console",
      query: 'vendor:LiveRamp -vendor:"LiveRamp (Launchpad)" is:failed',
      rows: 309,
      row: null,
      exact: true,
      note: null,
      query_errors: [],
    },
    impact: { wasted_requests: 309 },
    confidence: "network",
    next_action: "Ask LiveRamp whether the app origin is allowed on its envelope API (CORS).",
    flags: ["LiveRamp: 309 of 329 requests failed (93.9%)"],
    items: [],
    ...over,
  };
}

function kpi(over: Partial<Kpi>): Kpi {
  return {
    label: "K", value: null, unit: "", of: null, currency: null, source: null, note: "", query: null,
    screen: null, baseline: null, delta: null, ...over,
  }; // prettier-ignore
}

export function response(findings: Finding[] = [finding()]): FindingsResponse {
  return {
    session_id: 14,
    verdict: {
      headline: "Ads are serving, with 1 critical issue",
      lead: "Ads are serving",
      tone: "crit",
      detail: "0 warnings, 0 notes. Capture trusted: hooks attached on every page with bid requests, 0 late attaches.",
      trust: { level: "trusted", reasons: [] },
    },
    counts: { critical: 1, warn: 0, info: 0, insight: 0 },
    findings,
    kpis: {
      auctions: kpi({ label: "Auctions", value: 38, delta: 4, baseline: 34, screen: "auctions", source: "hook" }),
      bid_rate: kpi({ label: "Bid rate", value: 13.8, unit: "%", delta: -3.1, delta_unit: "pt", query: "is:bid" }),
      win_rate: kpi({ label: "Win rate", value: 7.5, unit: "%" }),
      timeout_rate: kpi({ label: "Timeouts", value: 1.9, unit: "%", delta: 1.2, delta_unit: "pt" }),
      rendered: kpi({ label: "Rendered", value: 31, of: 38, note: "82% of 38 GPT slot renders" }),
      viewable: kpi({ label: "Viewable", value: 74, unit: "%" }),
      observed_ecpm: kpi({ label: "Observed eCPM", value: 3.03, unit: "obs.", currency: "USD", delta: -0.41 }),
      observed_value_per_hour: kpi({ label: "Observed value / hour", value: 0.73, unit: "obs.", currency: "USD" }),
    },
    baseline: { session_id: 12, label: "prebid9", profile: "medal", started_at: 1, prebid_versions: ["9.19.0"], auto: true },
    top_bidders: {
      basis: "observed_value",
      currency: "USD",
      total: 0.094,
      rendered_wins: 31,
      items: [{ vendor: "PubMatic", value: 0.029, share: 0.31, count: 9 }],
    },
    top_advertisers: { basis: "wins", items: [{ domain: "brand.example", wins: 11, bids: 0, via: ["PubMatic"], buyers: [] }] },
    changes: [{ kind: "bidder", added: ["Smaato"], removed: ["Kargo"], added_total: 1, removed_total: 1 }],
    health: {
      late_attaches: 0, partial_rows: 0, dropped_writes: 0, pause_median_ms: 200, pause_p95_ms: 900, hooks: true,
      bid_pages: 3, bid_pages_without_hooks: 0,
    }, // prettier-ignore
  };
}
