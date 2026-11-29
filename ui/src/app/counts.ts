// Session counts the shell shows (footer ticker, nav badges), from endpoints the screens fetch
// anyway: the summary and the findings (same TanStack Query keys, so no extra requests).

import { useSummary } from "../api/core";
import { useFindings } from "../api/findings";
import { useScope } from "./store";

export interface ShellCounts {
  critical: number | null;
  warn: number | null;
  auctions: number | null;
  consoleErrors: number | null;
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
    auctions: s ? s.auctions : null,
    consoleErrors: s ? s.console_errors : null,
  };
}
