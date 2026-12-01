// Auctions screen (U4, spec section 5.3): a sortable table of auctions and, for the selected
// one, the waterfall: bidders, Prebid Server seats, GAM and the render on one time axis.
// Bid CPMs are bids (not what was paid); a Prebid win is not a GAM impression.

import {
  useEffect,
  useMemo,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useAuction, useAuctions, type Auction, type AuctionRow } from "../../api/auctions";
import { useSummary } from "../../api/core";
import Chip from "../../components/Chip";
import ClearFilter from "../../components/ClearFilter";
import EmptyState from "../../components/EmptyState";
import ErrorState from "../../components/ErrorState";
import Table, { type Column } from "../../components/Table";
import { fmtClock, fmtInt, fmtMoney } from "../../components/format";
import { BIDDERS_BID, PREBID_CPM, PRICE_HELP } from "../../components/prices";
import { useScreenKeys } from "../../app/keys";
import { useScope } from "../../app/store";
import { nextSort } from "./geometry";
import { refreshText, resultLabel, shortId, unitName, unitsText } from "./labels";
import Waterfall from "./Waterfall";
import "./auctions.css";

const WIDTH_KEY = "winad.auctions.listWidth";
const MIN_LIST = 360;

function storedWidth(): number | null {
  try {
    const v = Number(window.localStorage.getItem(WIDTH_KEY));
    return Number.isFinite(v) && v >= MIN_LIST ? v : null;
  } catch {
    return null;
  }
}

function storeWidth(w: number | null): void {
  try {
    if (w === null) window.localStorage.removeItem(WIDTH_KEY);
    else window.localStorage.setItem(WIDTH_KEY, String(w));
  } catch {
    // storage blocked: the width lasts until reload
  }
}

/** The list | detail split: drag the handle (or focus it and use ← →, Home resets) to resize;
 * the width is remembered in this browser. null: the CSS default, which fits every column at
 * a 1440 px window. */
function useSplit() {
  const [width, setWidth] = useState<number | null>(storedWidth);
  // The handle sits between the list and the detail, so its parent is the split container.
  const clamp = (box: HTMLElement | null, w: number) => {
    const max = Math.max(MIN_LIST, (box?.clientWidth ?? 1200) * 0.7);
    return Math.round(Math.min(max, Math.max(MIN_LIST, w)));
  };
  const save = (w: number | null) => {
    setWidth(w);
    storeWidth(w);
  };
  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    const handle = e.currentTarget;
    const box = handle.parentElement;
    const left = box?.getBoundingClientRect().left ?? 0;
    handle.setPointerCapture?.(e.pointerId);
    const move = (ev: PointerEvent) => save(clamp(box, ev.clientX - left));
    const up = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", up);
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", up);
    e.preventDefault();
  };
  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const box = e.currentTarget.parentElement;
    const current = width ?? box?.querySelector(".auctions-list")?.getBoundingClientRect().width ?? 480;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      save(clamp(box, current + (e.key === "ArrowRight" ? 24 : -24)));
    } else if (e.key === "Home") {
      save(null);
    } else {
      return;
    }
    e.preventDefault();
    e.stopPropagation();
  };
  return { width, onPointerDown, onKeyDown };
}

function ResultCell({ row }: { row: AuctionRow }) {
  const l = resultLabel(row.result);
  return (
    <span className={l.tone} title={l.title}>
      {l.glyph} {l.text}
    </span>
  );
}

const MASKED = /^hb_adid|^hb_uuid|^hb_cache_id/;

function mask(key: string, value: string): string {
  if (!MASKED.test(key) || value.length <= 6) return value;
  return `${value.slice(0, 6)}… (masked)`;
}

function Header({ a, previous }: { a: Auction; previous: { id: string; time: number } | null }) {
  const s = a.summary;
  const units = [...new Set(a.ad_units.map(unitName))];
  const refresh = a.ad_units.map((u) => u.refresh_index).filter((v): v is number => v !== null);
  const gap = previous ? a.time - previous.time : null;
  return (
    <div className="auction-head">
      <h2 className="mono">Auction {shortId(a.id)}</h2>
      {a.confidence === "inferred" ? (
        <Chip tone="warn" title="Grouped from request timing: no Prebid hook events in this run">
          ? INFERRED
        </Chip>
      ) : null}
      <span className="mono" title={a.ad_units.map((u) => u.gpt_path ?? u.code).join(", ")}>
        {units.join(", ") || "no ad unit seen"}
      </span>
      {refresh.length ? (
        <span className="mono dim">
          refresh #{Math.max(...refresh)}
          {gap !== null ? `, ${gap < 10 ? gap.toFixed(1) : fmtInt(Math.round(gap))} s after the previous auction` : ""}
        </span>
      ) : null}
      {a.timeout_ms ? <span className="mono dim">timeout {fmtInt(a.timeout_ms)} ms</span> : null}
      <span className="mono">
        {fmtInt(s.asked)} asked, {fmtInt(s.bid)} bid
        {s.timed_out ? `, ${fmtInt(s.timed_out)} timed out` : ""}
      </span>
      <span className="mono dim">{fmtClock(a.time)}</span>
    </div>
  );
}

function Legend({ inferred }: { inferred: boolean }) {
  return (
    <div className="wf-legend">
      <span><i className="sw wf-won" /> Prebid win</span>
      <span><i className="sw wf-bid" /> Bid</span>
      <span><i className="sw wf-nobid" /> No bid</span>
      <span><i className="sw wf-timeout" /> Timeout or late bid</span>
      <span><i className="sw wf-crit" /> Rejected / failed</span>
      <span><i className="sw wf-pbs" /> Prebid Server call</span>
      <span><i className="sw wf-gam" /> Ad server</span>
      <span><i className="sw wf-render" /> Render</span>
      <span><i className="sw wf-net" /> network request</span>
      <span className="dim">
        {inferred
          ? "Inferred: bars are network requests; wins, timeouts and renders are unknown."
          : "Bars: Prebid hook times. Thin line: the joined network request. CPMs are bids, not prices paid."}
      </span>
    </div>
  );
}

function Notes({ a }: { a: Auction }) {
  return (
    <section className="panel auction-notes">
      <div className="panel-head">
        <h2>What this auction shows</h2>
      </div>
      <div className="panel-body">
        {a.notes.length === 0 ? <p className="dim">Nothing unusual.</p> : null}
        <ul className="notes">
          {a.notes.map((n, i) => (
            <li key={i}>
              <span className={`sev sev-${n.level}`}>{n.level.toUpperCase()}</span>
              <span>{n.text}</span>
            </li>
          ))}
          {a.not_requested.length ? (
            <li>
              <span className="sev sev-info">INFO</span>
              <span>
                Configured but not asked: <span className="mono">{a.not_requested.join(", ")}</span>
              </span>
            </li>
          ) : null}
        </ul>
      </div>
    </section>
  );
}

function Targeting({ a }: { a: Auction }) {
  const units = a.ad_units.filter((u) => u.targeting || u.gam);
  return (
    <section className="panel auction-targeting">
      <div className="panel-head">
        <h2>Targeting sent to GAM</h2>
        <span className="dim">{a.confidence === "hook" ? "from the auctionEnd snapshot (hook)" : "from the GAM request (network)"}</span>
      </div>
      <div className="panel-body">
        {units.length === 0 ? <p className="dim">No targeting seen for this auction.</p> : null}
        {units.map((u, i) => {
          const kv = u.targeting ?? u.gam?.hb ?? {};
          const sent = u.gam?.hb ?? null;
          return (
            <div key={`${u.code}-${i}`} className="kv-block">
              <div className="mono dim">
                {u.code}
                {u.gpt_path && u.gpt_path !== u.code ? ` → ${u.gpt_path}` : ""}
              </div>
              <table className="kv">
                <tbody>
                  {Object.entries(kv)
                    .filter(([k]) => !(kv.hb_bidder && k !== "hb_bidder" && k.endsWith(`_${kv.hb_bidder}`)))
                    .map(([k, v]) => (
                      <tr key={k}>
                        <th className="mono">{k}</th>
                        <td className="mono">
                          {mask(k, String(v))}
                          {sent && k in sent && sent[k] !== v ? (
                            <span className="warn" title="The GAM request carried a different value">
                              {" "}
                              ≠ {mask(k, String(sent[k]))} (network)
                            </span>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  {u.gam?.refresh_count ? (
                    <tr>
                      <th className="mono">refresh_count</th>
                      <td className="mono">{u.gam.refresh_count}</td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function Detail({ id }: { id: string }) {
  const session = useScope((s) => s.session);
  const detail = useAuction(session, id);
  if (detail.isError) return <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />;
  if (!detail.data) return <EmptyState title="Loading auction…" />;
  const a = detail.data.auction;
  return (
    <>
      <section className="panel auction-detail">
        <Header a={a} previous={detail.data.previous} />
        <div className="wf-scroll">
          {a.bidders.length || a.pbs.length || a.ad_units.length ? <Waterfall auction={a} /> : <EmptyState title="No bidders or ad server calls in this auction." />}
        </div>
        <Legend inferred={a.confidence === "inferred"} />
      </section>
      <div className="auction-panels">
        <Notes a={a} />
        <Targeting a={a} />
      </div>
      <div className="key-hints dim">
        <span><b className="k">j / k</b> next, previous auction</span>
        <span><b className="k">click a bar</b> open its request</span>
        <span><b className="k">/</b> filter: bidder: unit: is:won is:timeout is:late cpm&gt;1</span>
      </div>
    </>
  );
}

export default function Auctions() {
  const session = useScope((s) => s.session);
  const q = useScope((s) => s.q);
  const run = useScope((s) => s.run);
  const setFeedback = useScope((s) => s.setFeedback);
  const [sort, setSort] = useState("-time");
  // The selected auction lives in the URL (`?a=<id>`), so a copied link opens it.
  const selected = useScope((s) => s.auction);
  const setSelected = useScope((s) => s.setAuction);
  const summary = useSummary(session);
  const list = useAuctions(session, q, sort, run);
  const rows = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const first = list.data?.pages[0];
  const sessionStart = summary.data?.session.started_at ?? null;

  useEffect(() => {
    if (!first) return;
    const inferred = first.counts.inferred ? `, ${fmtInt(first.counts.inferred)} inferred` : "";
    setFeedback({ text: `${fmtInt(first.total)} of ${fmtInt(first.counts.auctions)} auctions${inferred}`, errors: first.query.errors });
  }, [first, setFeedback]);

  // The selected auction, else the first row. A linked auction that is not in the loaded page
  // (older, or filtered out) still opens in the detail; the list then highlights nothing.
  const current = rows.find((r) => r.id === selected) ?? (selected ? null : (rows[0] ?? null));
  const detailId = current?.id ?? selected;

  useScreenKeys((e) => {
    if (e.target instanceof HTMLElement && e.target.closest(".table-wrap")) return false; // Table handles it
    if (e.key !== "j" && e.key !== "k") return false;
    const i = current ? rows.indexOf(current) : -1;
    const next = rows[Math.max(0, Math.min(rows.length - 1, i + (e.key === "j" ? 1 : -1)))];
    if (!next) return false;
    setSelected(next.id);
    return true;
  });

  const split = useSplit();

  // Widths fit the default list width at a 1440 px window; in a list narrower than 480 px the
  // ms column hides (auctions.css) so the result stays visible.
  const columns: Column<AuctionRow>[] = [
    { key: "n", header: "#", width: "34px", mono: true, align: "right", sortKey: "n", render: (r) => r.n },
    {
      key: "time",
      header: "Time",
      width: "72px",
      mono: true,
      sortKey: "time",
      title: (r) => (sessionStart ? `+${Math.round(r.time - sessionStart)} s into the session` : undefined),
      render: (r) => fmtClock(r.time),
    },
    {
      key: "unit",
      header: "Unit",
      mono: true,
      sortKey: "unit",
      title: (r) =>
        [...r.ad_units.map((u) => `${u.code ?? ""} ${u.gpt_path ?? ""}`), `refresh ${refreshText(r)}`].join("\n"),
      render: (r) => (
        <span className="unit-cell">
          {r.confidence === "inferred" ? <span className="mute" title="inferred from request timing">? </span> : null}
          {unitsText(r)} <span className="dim">{refreshText(r)}</span>
        </span>
      ),
    },
    {
      key: "asked",
      header: "Ask›bid",
      width: "60px",
      mono: true,
      align: "right",
      sortKey: "bids",
      title: (r) => `${r.asked} asked, ${r.responded} answered, ${r.bids} bid${r.timed_out ? `, ${r.timed_out} timed out` : ""}`,
      render: (r) => (
        <>
          <span className="dim">{r.asked}</span> › {r.bids}
        </>
      ),
    },
    {
      key: "top",
      header: <span title={PRICE_HELP.prebid}>Top CPM</span>,
      width: "62px",
      mono: true,
      align: "right",
      sortKey: "top",
      title: (r) =>
        r.top_bid
          ? `highest ${r.top_bid.source === "network" ? BIDDERS_BID : PREBID_CPM} in the auction, from ${r.top_bid.bidder ?? "?"}; a bid, not what was paid`
          : undefined,
      render: (r) => (r.top_bid ? fmtMoney(r.top_bid.cpm, r.top_bid.currency) : <span className="mute">–</span>),
    },
    {
      key: "winner",
      header: "Win",
      width: "70px",
      title: (r) =>
        r.winner
          ? `${r.winner.bidder} won in Prebid at ${PREBID_CPM} ${fmtMoney(r.winner.cpm, r.winner.currency)} (not a GAM impression, not what was paid)`
          : undefined,
      render: (r) => (r.winner ? <span className="mono">{r.winner.bidder}</span> : <span className="mute">–</span>),
    },
    { key: "result", header: "Result", width: "92px", sortKey: "result", render: (r) => <ResultCell row={r} /> },
    {
      key: "ms",
      header: "ms",
      width: "56px",
      mono: true,
      align: "right",
      sortKey: "duration",
      className: "col-ms",
      title: () => "auction duration in ms",
      render: (r) => fmtInt(r.duration_ms),
    },
  ];

  return (
    <div
      className="auctions"
      style={split.width ? ({ "--auctions-list-w": `${split.width}px` } as CSSProperties) : undefined}
    >
      <section className="panel auctions-list">
        <div className="panel-head">
          <h2>Auctions</h2>
          <span className="mono dim">{first ? `${fmtInt(rows.length)} of ${fmtInt(first.total)}` : ""}</span>
          <span className="spacer" />
          <span className="dim">{sort === "-time" ? "newest first" : ""}</span>
        </div>
        {list.isError ? (
          <ErrorState error={list.error} onRetry={() => void list.refetch()} />
        ) : (
          <Table
            label="Auctions"
            columns={columns}
            rows={rows}
            rowKey={(r) => r.id}
            sort={sort}
            onSort={(s) => setSort(nextSort(sort, s.replace(/^-/, "")))}
            selectedKey={current?.id ?? null}
            onSelect={(r) => setSelected(r.id)}
            onActivate={(r) => setSelected(r.id)}
            rowClassName={(r) => (r.confidence === "inferred" ? "inferred" : undefined)}
            empty={
              list.isPending ? (
                <EmptyState title="Stitching auctions…" />
              ) : (
                <EmptyState title="No auctions match.">
                  <ClearFilter />{" "}
                  Sessions captured without Prebid hooks show auctions inferred from request timing.
                </EmptyState>
              )
            }
            footer={
              list.hasNextPage ? (
                <div className="panel-body">
                  <button type="button" className="btn" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                    {list.isFetchingNextPage ? "Loading…" : "Load more"}
                  </button>
                </div>
              ) : null
            }
          />
        )}
      </section>
      <div
        className="auctions-split"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the auctions list"
        title="Drag to resize (← → when focused, Home resets)"
        tabIndex={0}
        onPointerDown={split.onPointerDown}
        onKeyDown={split.onKeyDown}
      />
      <div className="auctions-detail">
        {detailId ? <Detail id={detailId} /> : <EmptyState title="Select an auction." />}
      </div>
    </div>
  );
}
