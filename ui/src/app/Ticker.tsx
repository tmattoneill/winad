// Footer ticker: session totals from /api/sessions/{id}/summary (spec section 2). Refreshes
// every few seconds while the session is live. U1 adds findings counts.

import { useSummary } from "../api/core";
import Money from "../components/Money";
import { fmtDuration, fmtInt, fmtPct } from "../components/format";
import { useScope } from "./store";

export default function Ticker() {
  const session = useScope((s) => s.session);
  const summary = useSummary(session);
  const s = summary.data;
  if (!s) return <footer className="shell-footer">{summary.isError ? "summary unavailable" : ""}</footer>;
  const money = s.observed_value.values;
  return (
    <footer className="shell-footer">
      <span>{fmtDuration(s.duration_s)}</span>
      <span>
        req <b>{fmtInt(s.requests)}</b>
      </span>
      <span>
        ad <b>{fmtPct(s.ad_share)}</b>
      </span>
      <span>
        auctions <b>{fmtInt(s.auctions)}</b>
      </span>
      <span title={s.bids_source ? `from ${s.bids_source}` : undefined}>
        bids <b>{fmtInt(s.bids)}</b>
      </span>
      <span>
        won <b>{fmtInt(s.wins)}</b>
      </span>
      <span title={s.observed_value.note}>
        obs. value{" "}
        {money.length === 0 ? (
          <b>–</b>
        ) : (
          money.map((m) => (
            <b key={m.currency}>
              <Money value={m.value} currency={m.currency} unit="obs." />{" "}
            </b>
          ))
        )}
      </span>
      {s.failed_requests > 0 && <span className="warn">▲ {fmtInt(s.failed_requests)} failed</span>}
      {s.console_errors > 0 && <span className="crit">● {fmtInt(s.console_errors)} console errors</span>}
    </footer>
  );
}
