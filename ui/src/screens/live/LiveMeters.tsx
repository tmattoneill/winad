// Header meters above the bidder table (spec 5.2), with the spec section 3 wording: the money
// figure is observed Prebid value (rendered wins), never revenue.

import type { Meters } from "../../api/live";
import Meter from "../../components/Meter";
import { fmtInt, fmtMoney, fmtPct } from "../../components/format";

interface MeterTileProps {
  label: string;
  value: string;
  share?: number | null; // 0..1 for the bar; omitted: no bar
  tone?: "accent" | "warn" | "info" | "crit" | "ok";
  note: string;
  title?: string;
}

function MeterTile({ label, value, share, tone = "accent", note, title }: MeterTileProps) {
  return (
    <div className="live-meter" title={title}>
      <div className="live-meter-top">
        <span className="live-meter-label">{label}</span>
        <span className="live-meter-value">{value}</span>
      </div>
      {share !== undefined && share !== null ? <Meter value={share} tone={tone} /> : <span className="meter meter-none" />}
      <div className="live-meter-note">{note}</div>
    </div>
  );
}

export default function LiveMeters({ meters, live }: { meters: Meters | null; live: boolean }) {
  if (!meters) {
    return (
      <div className="live-meters" aria-busy="true">
        {["Auctions / min", "Bid rate", "In flight", "Timeout rate", "Obs. value / hour"].map((l) => (
          <MeterTile key={l} label={l} value="–" note="waiting for data" />
        ))}
      </div>
    );
  }
  const m = meters;
  const gap = m.refresh_gap_median_s !== null ? `refresh gap, median ${Math.round(m.refresh_gap_median_s)} s` : "no refresh gap yet";
  const obs = m.observed[0];
  const others = m.observed.slice(1);
  const timeoutNote =
    m.timeouts === 0
      ? "no timeouts"
      : `${fmtInt(m.timeouts)} timeouts${m.top_timeout ? `, ${fmtInt(m.top_timeout.timeouts)} from ${m.top_timeout.bidder}` : ""}`;
  return (
    <div className="live-meters">
      <MeterTile
        label="Auctions / min"
        value={m.auctions_per_min === null ? "–" : m.auctions_per_min.toFixed(1)}
        share={m.auctions_per_min !== null ? Math.min(1, m.auctions_per_min / 6) : null}
        note={`${fmtInt(m.auctions)} auctions, ${gap}`}
        title={live ? "Prebid auctions started in the last minute" : "Prebid auctions per minute over the session"}
      />
      <MeterTile
        label="Bid rate"
        value={fmtPct(m.bid_rate, 1)}
        share={m.bid_rate !== null ? m.bid_rate / 100 : null}
        note={m.hooks ? `${fmtInt(m.bids)} bids from ${fmtInt(m.slots)} bid slots` : "no Prebid hook events"}
        title="Prebid bidResponse events per bid slot asked (ad unit x media type)"
      />
      <MeterTile
        label="In flight"
        value={live ? fmtInt(m.in_flight) : "–"}
        share={live ? Math.min(1, m.in_flight / 20) : null}
        tone="info"
        note={
          !live
            ? "session ended"
            : m.in_flight_source === "network"
              ? "bid requests open now"
              : "Prebid requests not yet answered"
        }
        title={
          m.in_flight_source === "network"
            ? "Network bid requests started and not finished (live capture in this server)"
            : "From the store: requests appear only when complete, so this counts unanswered Prebid bid requests"
        }
      />
      <MeterTile
        label="Timeout rate"
        value={fmtPct(m.timeout_rate, 1)}
        share={m.timeout_rate !== null ? m.timeout_rate / 100 : null}
        tone="warn"
        note={timeoutNote}
        title="Prebid bidTimeout events per bid slot asked"
      />
      <MeterTile
        label="Obs. value / hour"
        value={obs?.per_hour !== null && obs?.per_hour !== undefined ? fmtMoney(obs.per_hour, obs.currency) : "–"}
        note={
          obs
            ? `${fmtMoney(obs.value, obs.currency)} obs. over ${fmtInt(m.rendered_wins)} rendered wins${others.length ? ` (+${others.map((o) => fmtMoney(o.value, o.currency)).join(", ")})` : ""}`
            : `no rendered Prebid wins yet`
        }
        title="Observed Prebid value: sum of bidWon CPM / 1000 for wins that rendered, per hour of this session. Not revenue: no AdX, direct or Open Bidding prices, before revenue share."
      />
    </div>
  );
}
