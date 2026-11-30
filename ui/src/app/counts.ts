// Session counts the shell shows (footer ticker, nav badges), from endpoints the screens fetch
// anyway: the summary and the findings (same TanStack Query keys, so no extra requests).

import { useSummary } from "../api/core";
import { useFindings } from "../api/findings";
import { fmtInt } from "../components/format";
import { useScope } from "./store";

export interface AuctionCounts {
  total: number;
  hook: number;
  inferred: number;
}

export interface ShellCounts {
  critical: number | null;
  warn: number | null;
  /** The Auctions screen's count: hook auctions plus inferred ones (runs without hooks). */
  auctions: AuctionCounts | null;
  consoleErrors: number | null;
}

/** Where the auction count comes from, e.g. "12 auctions (10 hook, 2 inferred)". */
export function auctionsTitle(a: AuctionCounts): string {
  const n = `${fmtInt(a.total)} auction${a.total === 1 ? "" : "s"}`;
  if (a.inferred === 0) return `${n} (Prebid hooks)`;
  if (a.hook === 0) return `${n}, inferred from traffic (no Prebid hooks)`;
  return `${n} (${fmtInt(a.hook)} hook, ${fmtInt(a.inferred)} inferred)`;
}

export function useShellCounts(): ShellCounts {
  const session = useScope((s) => s.session);
  const summary = useSummary(session);
  const findings = useFindings(session, { live: summary.data?.session.live ?? false });
  const counts = findings.data?.counts;
  const s = summary.data;
  return {
    critical: counts ? counts.critical : null,
    warn: counts ? counts.warn : null,
    auctions: s ? { total: s.auctions, hook: s.auctions_hook, inferred: s.auctions_inferred } : null,
    consoleErrors: s ? s.console_errors : null,
  };
}
