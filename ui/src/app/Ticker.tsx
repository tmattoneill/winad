// Footer ticker: session totals from /api/sessions/{id}/summary and the open findings counts
// from /api/sessions/{id}/findings (spec section 2, Brief mock). Refreshes while the session is
// live; says so, in red, when the server stops answering. Failed requests and console errors are
// on the nav (Console badge) and the screens.

import { useSummary } from "../api/core";
import Money from "../components/Money";
import { fmtDuration, fmtInt, fmtPct } from "../components/format";
import { auctionsTitle, useShellCounts } from "./counts";
import { SERVER_DOWN_TITLE, useServerReachable } from "./serverStatus";
import { useScope } from "./store";

export default function Ticker() {
  const session = useScope((s) => s.session);
  const setScreen = useScope((s) => s.setScreen);
  const summary = useSummary(session);
  const counts = useShellCounts();
  const reachable = useServerReachable();
  const s = summary.data;
  // Shown first, ahead of the last known numbers, which stay so the user sees where it stopped.
  const notice = reachable ? null : (
    <span className="crit" role="alert" title={SERVER_DOWN_TITLE}>
      ● server not reachable, retrying
    </span>
  );
  if (!s) {
    return (
      <footer className="shell-footer">
        {notice ?? (summary.isError ? "summary unavailable" : "")}
      </footer>
    );
  }
  const money = s.observed_value.values;
  return (
    <footer className="shell-footer">
      {notice}
      <span>{fmtDuration(s.duration_s)}</span>
      <span>
        req <b>{fmtInt(s.requests)}</b>
      </span>
      <span>
        ad <b>{fmtPct(s.ad_share)}</b>
      </span>
      <span title={auctionsTitle({ total: s.auctions, hook: s.auctions_hook, inferred: s.auctions_inferred })}>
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
      {counts.critical !== null && counts.warn !== null && (
        <button
          type="button"
          className="ticker-findings"
          title="Open findings (muted ones included); opens the Brief"
          onClick={() => setScreen("brief")}
        >
          <span className={counts.critical ? "crit" : "dim"}>● {fmtInt(counts.critical)} critical</span>
          <span className={counts.warn ? "warn" : "dim"}>▲ {fmtInt(counts.warn)} warn</span>
        </button>
      )}
    </footer>
  );
}
