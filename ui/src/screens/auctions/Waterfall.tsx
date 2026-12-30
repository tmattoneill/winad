// The waterfall for one auction: a row per bidder (bar from request to response), Prebid
// Server calls with their seats, then GAM and the render, on one time axis with the timeout
// line. Every bar with a joined network row opens it in the drawer.

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { Auction, Bid, Bidder, Seat } from "../../api/auctions";
import { fmtInt, fmtMoney } from "../../components/format";
import { BIDDERS_BID, PREBID_CPM, PRICE_BUCKET, PRICE_HELP, priceChain, stepText } from "../../components/prices";
import { openRequest } from "../../app/store";
import { barGeom, buildRows, domainMs, makeScale, ticks, type WaterfallRow } from "./geometry";

const ROW_H = 24;
const AXIS_H = 34;

/** Bar class by outcome: colour is backed by the glyph and text in the outcome column. */
export function barClass(r: WaterfallRow): string {
  // A seat placed by time has no timing of its own from Prebid Server: its bar is Prebid's
  // request-to-answer view, so draw it faint and dashed rather than as a real seat timing.
  const placed = r.kind === "seat" && r.seat?.join === "time" ? " wf-placed" : "";
  return outcomeClass(r) + placed;
}

function outcomeClass(r: WaterfallRow): string {
  switch (r.outcome) {
    case "won":
      return "wf-won";
    case "bid":
      return "wf-bid";
    case "late":
    case "timeout":
      return "wf-timeout";
    case "rejected":
    case "error":
      return "wf-crit";
    case "pbs":
      return "wf-pbs";
    case "gam":
      return "wf-gam";
    case "render":
      return "wf-render";
    default:
      return "wf-nobid";
  }
}

function price(b: Bid | null | undefined): string {
  return b ? fmtMoney(b.cpm, b.currency) : "–";
}

/** The price name for a bid: the Prebid CPM (hook) or the bidder's bid (its response). */
function priceName(b: Bid): string {
  return b.source === "network" ? BIDDERS_BID : PREBID_CPM;
}

/** Why a hook bid's Prebid CPM differs from the bidder's bid; nothing when it doesn't. */
export function StepMark({ bid }: { bid: Bid }) {
  const step = bid.price_step;
  const why = stepText(step, bid.bidder_bid?.currency);
  if (!step || !why) return null;
  const cls = step.kind === "converted" ? "dim" : "warn";
  const mark = step.kind === "unclear" ? `≠ ${why}` : why;
  return (
    <span className={cls} title={priceChain(bid)} data-testid="price-step">
      {" "}
      {mark}
    </span>
  );
}

function SourceTag({ source }: { source: string }) {
  return <span className="wf-src">{source === "network" ? "net" : source}</span>;
}

function bidText(b: Bid): ReactNode {
  const via = b.dsp ?? b.buyers?.[0] ?? null;
  return (
    <>
      <span className="ok-ish" title={b.source === "network" ? PRICE_HELP.bidder : priceChain(b)}>
        {price(b)}
      </span>{" "}
      <span className="dim">{priceName(b)}</span>
      <StepMark bid={b} /> <SourceTag source={b.source} />{" "}
      {b.size && b.size !== "0x0" ? `${b.size} ` : b.media === "video" ? "video " : ""}
      {b.adomain[0] ? <span>{b.adomain[0]} </span> : null}
      {via ? <span className="dim">via {via}</span> : null}
    </>
  );
}

function seatText(s: Seat): ReactNode {
  const bid = s.hook_bid ?? s.bids[0] ?? null;
  if ((s.outcome === "bid" || s.outcome === "won") && bid) {
    return (
      <>
        {bidText(bid)}
        {s.outcome === "won" ? <b className="wf-wonmark"> ✓ WON</b> : null}
      </>
    );
  }
  if (s.outcome === "error") return <span className="crit">● error {s.errors[0] ?? ""}</span>;
  const placed = s.join === "time" ? <span className="mute"> (not in the response; placed by time; bar is Prebid's view)</span> : null;
  if (s.outcome === "timeout" || s.outcome === "late") return <span className="warn">▲ timeout{placed}</span>;
  if (s.outcome === "no_response") return <span className="mute">no response seen{placed}</span>;
  return (
    <span className="dim">
      no bid{placed}
    </span>
  );
}

/** How a hook bidder's bid request was found on the network ("" when none was joined, or
 * for an inferred auction, where every row is network-only anyway). */
export function bidderJoinText(join: Bidder["join"]): string {
  switch (join) {
    case "bid_id":
      return "joined by bid id";
    case "tid":
      return "joined by auction id";
    case "transaction_id":
      return "joined by ad unit transaction id";
    case "vendor+time":
      return "joined by vendor + time";
    default:
      return "";
  }
}

export function outcomeText(r: WaterfallRow, a: Auction): ReactNode {
  if (r.kind === "bidder" && r.bidder) {
    const note = bidderJoinText(r.bidder.join);
    return (
      <>
        {bidderOutcome(r.bidder)}
        {note ? <span className="mute"> ({note})</span> : null}
      </>
    );
  }
  return otherOutcome(r, a);
}

function bidderOutcome(b: Bidder): ReactNode {
  switch (b.outcome) {
    case "won":
    case "bid":
      return (
        <>
          {b.top ? bidText(b.top) : null}
          {b.won ? <b className="wf-wonmark"> ✓ WON</b> : null}
        </>
      );
    case "late":
      return (
        <span className="warn">
          ▲ timeout, late bid ({PREBID_CPM} {price(b.late_bid)}) at {fmtInt(b.late_bid?.t_ms)} ms
        </span>
      );
    case "timeout":
      return <span className="warn">▲ timeout</span>;
    case "rejected":
      return (
        <span className="crit">
          ● rejected{b.rejected[0]?.reason ? `: ${b.rejected[0].reason}` : ""}
          {b.rejected[0]?.cpm !== null && b.rejected[0]?.cpm !== undefined
            ? ` (${PREBID_CPM} ${fmtMoney(b.rejected[0].cpm, b.rejected[0].currency)})`
            : ""}
        </span>
      );
    case "error":
      return <span className="crit">● request failed ({b.requests[0]?.status ?? "no status"})</span>;
    case "no_response":
      return <span className="mute">no response seen</span>;
    default:
      return <span className="dim">no bid</span>;
  }
}

function otherOutcome(r: WaterfallRow, a: Auction): ReactNode {
  if (r.kind === "pbs" && r.pbs) {
    const p = r.pbs;
    return (
      <span>
        <span className="dim">{p.host} </span>
        {p.seats_called} seats called, {p.seats_bid} bid{p.seats_bid === 1 ? "" : "s"}
        {!p.parsed ? <span className="mute"> (response not parsed)</span> : null}
      </span>
    );
  }
  if (r.kind === "seat" && r.seat) return seatText(r.seat);
  if (r.kind === "gam") {
    const u = a.ad_units.find((x) => (x.code ?? x.gpt_path ?? "?") === r.unit);
    const g = u?.gam;
    if (!g) return null;
    const bucket = g.hb.hb_pb ? `${PRICE_BUCKET} ${g.hb.hb_pb}` : "";
    const who = g.hb.hb_bidder ? `for ${g.hb.hb_bidder}` : "";
    const hb = [bucket, who].filter(Boolean).join(" ");
    return (
      <span>
        {g.status ?? "–"} {u?.gpt_path ? <span className="dim">{u.gpt_path.split("/").pop()} </span> : null}
        {hb ? <span title={PRICE_HELP.bucket}>{hb}</span> : <span className="dim">no hb_ targeting</span>}{" "}
        <span className="mute">({g.join === "hb_adid" ? "joined by hb_adid" : g.join === "unit+time" ? "joined by unit + time" : "inferred"})</span>
      </span>
    );
  }
  if (r.kind === "render") {
    const u = a.ad_units.find((x) => (x.code ?? x.gpt_path ?? "?") === r.unit);
    if (u?.render?.empty) return <span className="warn">▲ empty slot</span>;
    const size = u?.render?.size ?? "";
    const v = u?.viewable?.t_ms;
    return (
      <span className="ok">
        ✓ rendered {size}
        {v !== null && v !== undefined ? `, viewable at +${fmtInt(v)} ms` : ", not viewable (yet)"}
        {u?.render?.backfill ? <span className="dim"> backfill</span> : null}
      </span>
    );
  }
  return null;
}

function useWidth(fallback: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width;
      if (w && w > 40) setWidth(Math.floor(w));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width] as const;
}

export default function Waterfall({ auction }: { auction: Auction }) {
  const rows = useMemo(() => buildRows(auction), [auction]);
  const maxMs = useMemo(() => domainMs(auction), [auction]);
  const [axisRef, width] = useWidth(420);
  const scale = makeScale(maxMs, width);
  const height = AXIS_H + rows.length * ROW_H;
  const timeout = auction.timeout_ms;
  const viewables = auction.ad_units.map((u) => u.viewable?.t_ms).filter((v): v is number => v !== null && v !== undefined);

  const open = (r: WaterfallRow) => {
    if (r.row !== null) openRequest(r.row);
  };

  return (
    <div className="wf" role="table" aria-label="Auction waterfall">
      <div className="wf-col wf-labels" role="rowgroup">
        <div className="wf-head caps">Bidder</div>
        {rows.map((r) => (
          <div key={r.key} className={`wf-cell wf-label ${r.kind === "seat" ? "wf-indent" : ""}`} role="row" title={r.bidder?.vendor ?? r.seat?.vendor ?? undefined}>
            {r.row !== null ? (
              <button type="button" className="wf-link" onClick={() => open(r)} title="Open the request in the drawer">
                {r.label}
              </button>
            ) : (
              <span>{r.label}</span>
            )}
          </div>
        ))}
      </div>
      <div className="wf-col wf-paths">
        <div className="wf-head caps">Path</div>
        {rows.map((r) => (
          <div key={r.key} className="wf-cell dim mono">
            {r.path}
          </div>
        ))}
      </div>
      <div className="wf-col wf-axis" ref={axisRef}>
        <svg width={width} height={height} className="wf-svg" aria-hidden="false">
          {ticks(maxMs).map((t) => (
            <g key={t}>
              <line x1={scale.x(t)} x2={scale.x(t)} y1={AXIS_H - 4} y2={height} className="wf-grid" />
              <text x={Math.min(scale.x(t) + 2, width - 30)} y={12} className="wf-tick">
                {t === 0 ? "0 ms" : fmtInt(t)}
              </text>
            </g>
          ))}
          {rows.map((r, i) => {
            const y = AXIS_H + i * ROW_H;
            const { x, w } = barGeom(scale, r.start, r.end);
            const clickable = r.row !== null;
            return (
              <g key={r.key} className={clickable ? "wf-clickable" : undefined} onClick={() => open(r)}>
                <title>
                  {`${r.label}: ${r.start ?? "?"} → ${r.end ?? "?"} ms${clickable ? " (click to open the request)" : ""}`}
                </title>
                <rect x={0} y={y + 6} width={width} height={ROW_H - 12} className="wf-track" />
                {r.kind === "render" ? (
                  <rect x={Math.max(0, x - 2)} y={y + 4} width={4} height={ROW_H - 8} className={barClass(r)} />
                ) : (
                  <rect x={x} y={y + 6} width={w} height={ROW_H - 12} rx={2} className={barClass(r)} data-testid={`bar-${r.key}`} />
                )}
                {r.bidder?.requests.map((q) => {
                  const g = barGeom(scale, q.start_ms, q.end_ms);
                  return <rect key={q.row} x={g.x} y={y + ROW_H - 6} width={g.w} height={2} className="wf-net" />;
                })}
                {r.kind === "bidder" && r.marker !== null ? (
                  <rect x={scale.x(r.marker) - 1.5} y={y + 3} width={3} height={ROW_H - 6} className="wf-timeout" data-testid={`late-${r.key}`} />
                ) : null}
              </g>
            );
          })}
          {timeout ? (
            <g>
              <line x1={scale.x(timeout)} x2={scale.x(timeout)} y1={AXIS_H - 6} y2={height} className="wf-timeout-line" data-testid="timeout-line" />
              <text x={Math.max(0, Math.min(scale.x(timeout) + 3, width - 90))} y={AXIS_H - 8} className="wf-tick wf-timeout-label" textAnchor="start">
                {fmtInt(timeout)} timeout
              </text>
            </g>
          ) : null}
          {viewables.map((v) => (
            <line key={v} x1={scale.x(v)} x2={scale.x(v)} y1={AXIS_H} y2={height} className="wf-viewable-line" />
          ))}
        </svg>
      </div>
      <div className="wf-col wf-ms">
        <div className="wf-head caps right">ms</div>
        {rows.map((r) => {
          const ms =
            r.kind === "bidder"
              ? r.bidder?.ms
              : r.kind === "seat"
                ? r.seat?.ms
                : r.kind === "render"
                  ? r.start
                  : r.end !== null && r.start !== null
                    ? r.end - r.start
                    : null;
          return (
            <div key={r.key} className="wf-cell mono right">
              {ms === null || ms === undefined ? "–" : r.kind === "render" ? `+${fmtInt(ms)}` : fmtInt(ms)}
            </div>
          );
        })}
      </div>
      <div className="wf-col wf-outcomes">
        <div className="wf-head caps">Outcome</div>
        {rows.map((r) => (
          <div key={r.key} className="wf-cell wf-outcome mono">
            {outcomeText(r, auction)}
          </div>
        ))}
      </div>
    </div>
  );
}
