// The htop-like bidder table: one row per bidder, replaced in place on every tick.

import type { BidderRow, BidderState } from "../../api/live";
import Table, { type Column } from "../../components/Table";
import { fmtInt, fmtMoney, fmtMs } from "../../components/format";
import { PREBID_CPM, PRICE_HELP } from "../../components/prices";
import Sparkline from "./Sparkline";

const STATE_VIEW: Record<BidderState, { glyph: string; label: string; tone: string; title: string }> = {
  healthy: { glyph: "●", label: "healthy", tone: "ok", title: "Bidding, p95 under 1 s and under 20% timeouts" },
  slow: { glyph: "■", label: "slow", tone: "warn", title: "p95 over 1 s, or 20% or more of bid slots timed out" },
  silent: { glyph: "■", label: "silent", tone: "crit", title: "Asked, never bid" },
  buyer_only: { glyph: "■", label: "buyer only", tone: "info", title: "Seen only as the buyer of other bidders' bids (parsed responses)" },
  unknown: { glyph: "i", label: "network only", tone: "ref", title: "Bid requests on the network, no Prebid hook events: bids are parsed after the capture" },
};

const num = (n: number | null | undefined) => (n === null || n === undefined ? "–" : fmtInt(n));
const ms = (n: number | null) => (n === null ? "–" : fmtMs(n).replace(" ms", ""));

function obsCell(row: BidderRow) {
  if (row.obs_value === null) return "–";
  const extra = row.obs.length > 1 ? " +" : "";
  return `${fmtMoney(row.obs_value, null)}${row.obs_currency && row.obs_currency !== "USD" ? ` ${row.obs_currency}` : ""}${extra}`;
}

/** The bidder's name, with a marker linking to Admin when its code maps to no vendor. */
function BidderName({ row }: { row: BidderRow }) {
  return (
    <>
      <span className="bidder-name">{row.bidder}</span>
      {row.unmapped && (
        <a
          className="unmapped-mark"
          href={`#/admin/bidders?code=${encodeURIComponent(row.bidder)}`}
          title="No rule maps this bidder code to a vendor: map it in Admin"
          onClick={(e) => e.stopPropagation()}
        >
          unmapped
        </a>
      )}
    </>
  );
}

export interface BidderTableProps {
  rows: BidderRow[];
  sort: string;
  onSort: (sort: string) => void;
  selected: string | null;
  onSelect: (row: BidderRow) => void;
  onActivate: (row: BidderRow) => void;
  followed: string | null;
  sparkSpan: number;
  live: boolean;
}

export default function BidderTable({
  rows,
  sort,
  onSort,
  selected,
  onSelect,
  onActivate,
  followed,
  sparkSpan,
  live,
}: BidderTableProps) {
  const spanLabel = sparkSpan <= 61 ? "60 s" : `${Math.round(sparkSpan / 60)} min`;
  const columns: Column<BidderRow>[] = [
    { key: "bidder", header: "Bidder", sortKey: "bidder", render: (r) => <BidderName row={r} />, title: (r) => r.category ?? undefined },
    { key: "path", header: "Path", width: "64px", sortKey: "path", mono: true, render: (r) => <span className="dim">{r.path ?? "–"}</span> },
    { key: "req", header: "Req", width: "56px", align: "right", mono: true, sortKey: "req", render: (r) => num(r.req), title: (r) => (r.bids === null ? `${r.net_req} network bid requests` : `${r.req} Prebid requests, ${r.slots} bid slots, ${r.net_req} on the network`) },
    { key: "open", header: "Open", width: "52px", align: "right", mono: true, sortKey: "open", render: (r) => (live ? <span className={r.open ? "info" : "dim"}>{r.open}</span> : "–") },
    { key: "bids", header: "Bids", width: "52px", align: "right", mono: true, sortKey: "bids", render: (r) => num(r.bids) },
    { key: "bid_rate", header: "Bid %", width: "60px", align: "right", mono: true, sortKey: "bid_rate", render: (r) => (r.bid_rate === null ? "–" : <span className={r.bid_rate === 0 ? "crit" : undefined}>{r.bid_rate.toFixed(1)}</span>) },
    { key: "won", header: "Won", width: "48px", align: "right", mono: true, sortKey: "won", render: (r) => num(r.won) },
    { key: "timeouts", header: "T/O", width: "48px", align: "right", mono: true, sortKey: "timeouts", render: (r) => <span className={r.timeouts ? "warn" : undefined}>{num(r.timeouts)}</span> },
    { key: "errors", header: "Err", width: "44px", align: "right", mono: true, sortKey: "errors", render: (r) => <span className={r.errors ? "warn" : undefined}>{r.errors}</span> },
    { key: "median_ms", header: "Med ms", width: "64px", align: "right", mono: true, sortKey: "median_ms", render: (r) => ms(r.median_ms), title: (r) => (r.latency_source ? `from ${r.latency_source}` : undefined) },
    { key: "p95_ms", header: "P95 ms", width: "64px", align: "right", mono: true, sortKey: "p95_ms", render: (r) => <span className={r.p95_ms !== null && r.p95_ms > 1000 ? "warn" : undefined}>{ms(r.p95_ms)}</span> },
    { key: "last_cpm", header: <span title={`Last ${PRICE_HELP.prebid}`}>Last CPM</span>, width: "64px", align: "right", mono: true, sortKey: "last_cpm", render: (r) => fmtMoney(r.last_cpm, r.currency), title: (r) => `last ${PREBID_CPM}${r.currency ? ` (${r.currency})` : ""}; a bid, not what was paid` },
    { key: "max_cpm", header: <span title={`Highest ${PRICE_HELP.prebid}`}>Max CPM</span>, width: "64px", align: "right", mono: true, sortKey: "max_cpm", render: (r) => fmtMoney(r.max_cpm, r.currency), title: (r) => `highest ${PREBID_CPM}${r.currency ? ` (${r.currency})` : ""}; a bid, not what was paid` },
    { key: "obs", header: "Obs. $", width: "86px", align: "right", mono: true, sortKey: "obs", render: obsCell, title: (r) => (r.obs.length ? `observed Prebid value from ${r.rendered} rendered wins: ${r.obs.map((o) => `${o.value} ${o.currency}`).join(", ")} (not revenue)` : undefined) },
    { key: "spark", header: spanLabel, width: "112px", render: (r) => <Sparkline values={r.spark} title={`bids per ${Math.round(sparkSpan / 60)} s bucket, last ${spanLabel}`} /> },
    {
      key: "state",
      header: "State",
      width: "124px",
      sortKey: "state",
      render: (r) => {
        const s = STATE_VIEW[r.state];
        return (
          <span className={`state state-${s.tone}`} title={s.title}>
            <span aria-hidden="true">{s.glyph}</span> {s.label}
          </span>
        );
      },
    },
  ];
  return (
    <Table
      label="Bidders"
      columns={columns}
      rows={rows}
      rowKey={(r) => r.bidder}
      sort={sort}
      onSort={onSort}
      selectedKey={selected}
      onSelect={onSelect}
      onActivate={onActivate}
      rowClassName={(r) => (r.bidder === followed ? "followed" : undefined)}
      empty={<div className="live-empty dim">No bidders yet: no bid requests or Prebid events in this session.</div>}
    />
  );
}
