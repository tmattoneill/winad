// Creatives screen (spec 5.9): what ads were served, by whom, for which advertiser. Images
// load only from the local blob store (/api/blobs/{sha256}); bid markup and VAST are shown as
// escaped text. Nothing here renders ad HTML or loads a remote resource, with one exception: an
// ad video plays from its CDN after a click on Play (no <video> exists before that).

import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { blobUrl } from "../../api/client";
import { useCreative, useCreatives, type AdVideo, type Creative, type CreativeGroup, type CreativeKind } from "../../api/creatives";
import { copyText } from "../../app/clipboard";
import { useScope } from "../../app/store";
import ClearFilter from "../../components/ClearFilter";
import EmptyState from "../../components/EmptyState";
import ErrorState from "../../components/ErrorState";
import { fmtBytes, fmtClock, fmtInt, fmtMoney } from "../../components/format";
import { PRICE_HELP } from "../../components/prices";
import {
  KIND_LABEL,
  advertiserText,
  bidderLine,
  compileCreativeFilter,
  creativeAsNote,
  isInlineImage,
  joinLabel,
  placeholder,
  priceName,
  priceText,
  sections,
} from "./creativesView";
import "./creatives.css";

const GROUPS: { key: CreativeGroup; label: string }[] = [
  { key: "advertiser", label: "Advertiser" },
  { key: "bidder", label: "Bidder" },
  { key: "size", label: "Size" },
  { key: "none", label: "None" },
];
const KINDS: CreativeKind[] = ["image", "html", "vast"];
const HEAVY_BYTES = 300 * 1024; // flagged on the card (IAB's display guideline is far lower)
type Tab = "preview" | "markup" | "bids" | "requests";

/** An image from the local store; for markup, the image its bid drew (`drawn`) when one is
 * joined, else a placeholder. */
function Thumb({ c, drawn, large = false }: { c: Creative; drawn?: Creative | undefined; large?: boolean }) {
  const [broken, setBroken] = useState(false);
  const shown = c.kind !== "image" && drawn && isInlineImage(drawn) ? drawn : c;
  if (isInlineImage(shown) && !broken) {
    return (
      <img
        className="cre-img"
        src={blobUrl(shown.sha256)}
        alt={`${shown.size ?? ""} ${shown.mime_type ?? ""} creative${shown === c ? "" : ` drawn by this ${c.kind}`}`}
        loading="lazy"
        onError={() => setBroken(true)}
      />
    );
  }
  const [kind, size] = placeholder(c);
  const w = c.width ?? 300;
  const h = c.height ?? 250;
  const scale = Math.min((large ? 320 : 150) / w, (large ? 240 : 120) / h, 1);
  return (
    <div className="cre-ph mono" style={{ width: Math.max(w * scale, 70), height: Math.max(h * scale, 30) }}>
      <span>{kind}</span>
      <span>{size}</span>
    </div>
  );
}

function copy(text: string): void {
  void copyText(text);
}

function Detail({ c, session }: { c: Creative; session: number | string }) {
  const [tab, setTab] = useState<Tab>("preview");
  const [copied, setCopied] = useState(false);
  const detail = useCreative(session === "latest" ? "latest" : Number(session), c.id);
  const openRequest = useScope((s) => s.openRequest);
  const d = detail.data; // the parent keys this component by creative, so state resets
  const rows: [string, string][] = [
    ["advertiser", advertiserText(c)],
    ["bidder", bidderLine(c)],
    ["buyer", c.buyers.length ? `${c.buyers.join(", ")}, recognised from hosts` : "unknown"],
    [
      priceName(c.price_source),
      c.price === null
        ? "unpriced (no bid joined)"
        : `${fmtMoney(c.price, c.currency)} (${c.price_source === "hook" ? "Prebid hook" : "the bidder's response"}); a bid, not what was paid`,
    ],
    ...(c.ad_unit ? ([["ad unit", c.ad_unit]] as [string, string][]) : []),
    ["outcome", c.filled === "google" ? "Google filled the slot itself (isBackfill); what it paid isn't visible" : c.won ? `won ${c.won} Prebid auction${c.won === 1 ? "" : "s"} (bidWon matched to this bid)` : "no Prebid win matched to this bid"],
    ["crid", c.crid ?? "–"],
    ["joined", joinLabel(c.join, c.filled)],
    ["file", `${c.mime_type ?? "?"}, ${fmtBytes(c.bytes)}, sha256 ${c.sha256.slice(0, 6)}…${c.sha256.slice(-2)}`],
    ["first seen", fmtClock(c.first_seen)],
    ["served", `${fmtInt(c.served)} time${c.served === 1 ? "" : "s"}`],
  ];
  const tabs: { key: Tab; label: string }[] = [
    { key: "preview", label: "Preview" },
    { key: "markup", label: "Markup" },
    { key: "bids", label: `Bids ${d ? d.bids.length : ""}`.trim() },
    { key: "requests", label: `Requests ${c.request_rows.length}` },
  ];
  const markup = d?.markup ?? null;
  return (
    <aside className="panel cre-detail" aria-label="Creative">
      <div className="panel-head">
        <span className="mono cre-detail-title">{c.advertiser ?? "unknown advertiser"}</span>
        <span className="mono dim">
          {c.size ?? ""} {c.kind}, served {fmtInt(c.served)} time{c.served === 1 ? "" : "s"}
        </span>
      </div>
      <div className="cre-tabs" role="tablist">
        {tabs.map((t) => (
          <button key={t.key} type="button" role="tab" aria-selected={tab === t.key} className={tab === t.key ? "on" : ""} onClick={() => setTab(t.key)}>
            {t.label}
          </button>
        ))}
      </div>
      <div className="cre-detail-body">
        {detail.isError && <ErrorState error={detail.error} />}
        {tab === "preview" && (
          <>
            <div className="cre-preview">
              <Thumb c={c} drawn={d?.images[0]} large />
            </div>
            <dl className="cre-kv">
              {rows.map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd className="mono">{v}</dd>
                </div>
              ))}
            </dl>
            {markup && (
              <>
                <h4>{c.filled === "google" ? "Ad HTML from Google's response, shown as text" : markup.kind === "vast" ? "VAST, shown as text" : "Bid markup, shown as text"}</h4>
                <pre className="code cre-markup">{markup.text.slice(0, 4000)}{markup.text.length > 4000 ? "\n…" : ""}</pre>
              </>
            )}
            <p className="dim cre-note">
              WinAd never renders ad markup or loads it from the network, so no impression or tracking pixel fires from this
              screen. Images come from the local store.
            </p>
          </>
        )}
        {tab === "markup" &&
          (markup ? (
            <>
              <div className="dim cre-markup-meta mono">
                {markup.kind.toUpperCase()}, {fmtInt(markup.length)} characters{markup.clipped ? " (clipped for display)" : ""}
              </div>
              <pre className="code cre-markup-full">{markup.text}</pre>
            </>
          ) : (
            <EmptyState title={detail.isPending ? "Loading…" : "No markup joined"}>
              {detail.isPending ? null : "This image was not matched to a bid's markup."}
            </EmptyState>
          ))}
        {tab === "bids" &&
          (d && d.bids.length ? (
            <table className="cre-table mono">
              <thead>
                <tr>
                  <th>time</th>
                  <th>event</th>
                  <th>bidder</th>
                  <th className="right" title={PRICE_HELP.prebid}>Prebid CPM</th>
                  <th>unit</th>
                </tr>
              </thead>
              <tbody>
                {d.bids.map((b, i) => (
                  <tr key={i}>
                    <td>{fmtClock(b.wall_time)}</td>
                    <td>{b.type}</td>
                    <td>{b.bidder}</td>
                    <td className="right">{fmtMoney(b.cpm, b.currency)}</td>
                    <td title={b.ad_unit ?? undefined}>{b.ad_unit}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <EmptyState title={detail.isPending ? "Loading…" : "No hook bids with this creative id"}>
              {detail.isPending || !c.price ? null : `The ${priceName(c.price_source)} ${priceText(c)} comes from the ${c.price_source === "hook" ? "Prebid hook" : "bidder's response"}.`}
            </EmptyState>
          ))}
        {tab === "requests" && (
          <div className="cre-reqs">
            {(d?.requests ?? []).map((r) => (
              <button key={r.id} type="button" className="cre-req" onClick={() => openRequest(r.id)} title={r.url}>
                <span className="mono dim">{fmtClock(r.wall_time)}</span>
                <span className="mono">{r.status ?? "–"}</span>
                <span className="mono cre-req-url">
                  {r.host}
                  {(() => {
                    try {
                      return new URL(r.url).pathname;
                    } catch {
                      return "";
                    }
                  })()}
                </span>
              </button>
            ))}
            {d && d.images.length > 0 && <div className="dim cre-note">{d.images.length} stored image(s) were drawn from this markup.</div>}
          </div>
        )}
      </div>
      <div className="cre-actions">
        <button type="button" className="btn primary" disabled={!c.request_rows.length} onClick={() => c.request_rows[0] !== undefined && openRequest(c.request_rows[0])}>
          <span className="k">Enter</span>Open source request
        </button>
        <button
          type="button"
          className="btn"
          onClick={() => {
            copy(creativeAsNote(c, session));
            setCopied(true);
          }}
        >
          <span className="k">c</span>
          {copied ? "Copied" : "Copy as note"}
        </button>
      </div>
    </aside>
  );
}

type Show = "served" | "won" | "all";
const SHOWS: { key: Show; label: string; title: string }[] = [
  { key: "served", label: "Served", title: "Images the app loaded for ads, ads Google filled itself, and the markup of bids that won in Prebid" },
  { key: "won", label: "Won in Prebid", title: "Only creatives whose bid won a Prebid auction (bidWon matched to the exact bid)" },
  { key: "all", label: "All", title: "Every stored image and every bid's markup, losing bids included" },
];
const shows = (show: Show, c: Creative) => show === "all" || c.won > 0 || (show === "served" && (c.kind === "image" || c.filled === "google"));

const adName = (v: AdVideo) => v.advertiser ?? v.title ?? v.ad_system ?? v.vendor ?? "unknown";

function Player({ v, onClose }: { v: AdVideo; onClose: () => void }) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="cre-player">
      <div className="cre-player-head">
        <span className="mono cre-player-name" title={adName(v)}>
          {adName(v)}
        </span>
        <a href={v.url} target="_blank" rel="noopener noreferrer">
          Open in new tab ↗
        </a>
        <button type="button" className="cre-chip" onClick={onClose}>
          Close
        </button>
      </div>
      {failed ? (
        <div className="dim cre-note">This video can't play here: the CDN may have removed it, or the format needs another player. Try the new tab.</div>
      ) : (
        <video src={v.url} controls autoPlay playsInline onError={() => setFailed(true)} aria-label={`Ad video: ${adName(v)}`} />
      )}
    </div>
  );
}

function AdVideos({ videos, onOpenRequest }: { videos: AdVideo[]; onOpenRequest: (row: number) => void }) {
  const [playing, setPlaying] = useState<string | null>(null);
  const current = videos.find((v) => v.url === playing);
  return (
    <section className="cre-section" aria-label="Ad videos">
      <h3 className="cre-section-head">
        <span>Ad videos</span>
        <span className="dim">played from the ad's CDN when you press Play; WinAd doesn't keep the video</span>
      </h3>
      {current && <Player key={current.url} v={current} onClose={() => setPlaying(null)} />}
      <table className="cre-table">
        <thead>
          <tr>
            <th>Video</th>
            <th>Ad</th>
            <th>Length</th>
            <th>Host</th>
            <th>First seen</th>
            <th className="right">Requests</th>
            <th className="cre-vid-actions" />
          </tr>
        </thead>
        <tbody>
          {videos.map((v) => (
            <tr key={v.url}>
              <td>
                {/^https:\/\//i.test(v.url) ? (
                  <button type="button" className={`cre-chip${playing === v.url ? " on" : ""}`} onClick={() => setPlaying(v.url)} title={v.url}>
                    ▶ Play
                  </button>
                ) : /^http:\/\//i.test(v.url) ? (
                  <a href={v.url} target="_blank" rel="noopener noreferrer" title={v.url}>
                    Watch ↗
                  </a>
                ) : (
                  "no link"
                )}
              </td>
              <td title={v.title ?? undefined}>{adName(v)}</td>
              <td className="mono">{v.duration ?? ""}</td>
              <td className="mono">{v.host}</td>
              <td className="mono">{fmtClock(v.first_seen)}</td>
              <td className="mono right">{fmtInt(v.request_rows.length)}</td>
              <td>
                <button type="button" className="cre-chip" onClick={() => copyText(v.url)}>
                  Copy link
                </button>{" "}
                {v.request_rows[0] !== undefined && (
                  <button type="button" className="cre-chip" onClick={() => onOpenRequest(v.request_rows[0]!)}>
                    Request
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

export default function Creatives() {
  const session = useScope((s) => s.session);
  const q = useScope((s) => s.q);
  const setFeedback = useScope((s) => s.setFeedback);
  const openRequest = useScope((s) => s.openRequest);
  const [group, setGroup] = useState<CreativeGroup>("advertiser");
  const [kinds, setKinds] = useState<CreativeKind[]>(KINDS);
  const [icons, setIcons] = useState(false);
  const [show, setShow] = useState<Show>("served");
  const [showVideos, setShowVideos] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const gridRef = useRef<HTMLDivElement>(null);

  const query = useCreatives(session, group, icons);
  const data = query.data;
  const filter = useMemo(() => compileCreativeFilter(q), [q]);
  const items = useMemo(
    () => (data?.items ?? []).filter((c) => kinds.includes(c.kind) && shows(show, c) && filter.test(c)),
    [data, kinds, show, filter],
  );
  const count = (s: Show) => (data?.items ?? []).filter((c) => shows(s, c)).length;
  // markup id -> the first image its bid drew, for markup thumbnails
  const drawnBy = useMemo(() => {
    const m = new Map<string, Creative>();
    for (const c of data?.items ?? []) {
      if (c.kind !== "image") continue;
      for (const id of c.markup_ids) {
        const had = m.get(id); // the largest image: a bid may also draw logos
        if (!had || (c.width ?? 0) * (c.height ?? 0) > (had.width ?? 0) * (had.height ?? 0)) m.set(id, c);
      }
    }
    return m;
  }, [data]);
  const selected = items.find((c) => c.id === selectedId) ?? items[0] ?? null;

  useEffect(() => {
    if (!data) return;
    setFeedback({ text: `${fmtInt(items.length)} creative${items.length === 1 ? "" : "s"}`, errors: filter.errors });
  }, [data, items.length, filter, setFeedback]);

  useEffect(() => {
    const el = gridRef.current?.querySelector<HTMLElement>(`[data-id="${selected?.id}"]`);
    el?.scrollIntoView?.({ block: "nearest" });
  }, [selected?.id]);

  const onGridKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.altKey || e.ctrlKey || e.metaKey || !items.length) return;
    const i = Math.max(0, items.findIndex((c) => c.id === selected?.id));
    const cols = Math.max(1, Math.round((gridRef.current?.clientWidth ?? 600) / 260));
    const moves: Record<string, number> = { ArrowRight: 1, l: 1, ArrowLeft: -1, h: -1, ArrowDown: cols, j: cols, ArrowUp: -cols, k: -cols };
    if (e.key in moves) {
      e.preventDefault();
      const next = items[Math.min(items.length - 1, Math.max(0, i + moves[e.key]!))];
      if (next) setSelectedId(next.id);
    } else if (e.key === "Enter" && selected?.request_rows[0] !== undefined) {
      e.preventDefault();
      openRequest(selected.request_rows[0]);
    } else if (e.key === "c" && selected) {
      e.preventDefault();
      copy(creativeAsNote(selected, data?.session_id ?? String(session)));
    }
  };

  const toolbar = (
    <div className="panel cre-toolbar">
      {SHOWS.map((s) => (
        <button key={s.key} type="button" className={`cre-seg${show === s.key ? " on" : ""}`} aria-pressed={show === s.key} onClick={() => setShow(s.key)} title={s.title}>
          {s.label} <span className="mono">{fmtInt(data ? count(s.key) : null)}</span>
        </button>
      ))}
      <span className="cre-sep" />
      <span className="dim">Group by</span>
      {GROUPS.map((g) => (
        <button key={g.key} type="button" className={`cre-seg${group === g.key ? " on" : ""}`} aria-pressed={group === g.key} onClick={() => setGroup(g.key)}>
          {g.label}
        </button>
      ))}
      <span className="cre-sep" />
      {KINDS.map((k) => (
        <button
          key={k}
          type="button"
          className={`cre-chip${kinds.includes(k) ? " on" : ""}`}
          aria-pressed={kinds.includes(k)}
          onClick={() => setKinds((cur) => (cur.includes(k) ? cur.filter((x) => x !== k) : KINDS.filter((x) => x === k || cur.includes(x))))}
        >
          {KIND_LABEL[k]} <span className="mono">{fmtInt(data?.counts[k] ?? null)}</span>
        </button>
      ))}
      <button
        type="button"
        className={`cre-chip${icons ? " on" : ""}`}
        aria-pressed={icons}
        onClick={() => setIcons(!icons)}
        title="AdChoices marks, logos and spacers under 50 px"
      >
        Icons {!icons && data ? <span className="mono">{fmtInt(data.counts.icons_hidden)} hidden</span> : null}
      </button>
      <button
        type="button"
        className={`cre-chip${showVideos ? " on" : ""}`}
        aria-pressed={showVideos}
        onClick={() => setShowVideos(!showVideos)}
        title="Ad videos the app loaded, won or not (never its own clips). The other filters don't apply to them."
      >
        Ad videos <span className="mono">{fmtInt(data ? data.ad_videos.length : null)}</span>
      </button>
      <span className="spacer" />
      {data && (
        <span className="mono dim cre-summary">
          sorted by times served. {fmtInt(data.unpriced)} unpriced
          {data.video_media.length ? `, ${data.video_media.length} VAST media files (${data.video_media.filter((m) => m.requested).length} requested)` : ""}
        </span>
      )}
    </div>
  );

  if (query.isError) {
    return (
      <>
        {toolbar}
        <ErrorState error={query.error} onRetry={() => void query.refetch()} />
      </>
    );
  }
  if (query.isPending) {
    return (
      <>
        {toolbar}
        <EmptyState title="Loading…" />
      </>
    );
  }
  if (!data || (data.total === 0 && data.ad_videos.length === 0)) {
    return (
      <>
        {toolbar}
        <EmptyState title="No stored creatives in this session">
          WinAd stores image creatives and the markup inside bid responses as it sees them. Sessions captured before
          creative storage, or short ones with few fills, may have none. {data && data.counts.icons_hidden > 0 ? `${data.counts.icons_hidden} icons are hidden; switch Icons on to see them.` : ""}
        </EmptyState>
      </>
    );
  }

  return (
    <>
      {toolbar}
      <div className="cre-body">
        <div className="cre-grid-wrap" ref={gridRef} tabIndex={0} onKeyDown={onGridKey} aria-label="Creatives gallery">
          {showVideos && data.ad_videos.length > 0 && <AdVideos videos={data.ad_videos} onOpenRequest={openRequest} />}
          {items.length === 0 &&
            (show !== "all" && count(show) === 0 ? (
              <EmptyState title={show === "won" ? "No Prebid wins matched in this session." : "No served creatives in this session."}>
                <button type="button" className="cre-chip" onClick={() => setShow("all")}>
                  Show all {fmtInt(data.total)} creatives
                </button>
              </EmptyState>
            ) : (
              <EmptyState title="No creatives match this filter.">
                <ClearFilter />
              </EmptyState>
            ))}
          {sections(items).map((s) => (
            <section key={s.key ?? "all"} className="cre-section">
              {s.key !== null && (
                <h3 className="cre-section-head">
                  <span className="mono">{s.key}</span>
                  <span className="dim mono">
                    {s.items.length} creative{s.items.length === 1 ? "" : "s"}, {fmtInt(s.items.reduce((n, c) => n + c.served, 0))} served
                  </span>
                </h3>
              )}
              <div className="cre-grid">
                {s.items.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    data-id={c.id}
                    className={`cre-card${selected?.id === c.id ? " selected" : ""}`}
                    onClick={() => setSelectedId(c.id)}
                    onDoubleClick={() => c.request_rows[0] !== undefined && openRequest(c.request_rows[0])}
                    tabIndex={-1}
                  >
                    <div className="cre-thumb">
                      <Thumb c={c} drawn={drawnBy.get(c.id)} />
                    </div>
                    <div className="cre-meta">
                      <div className="cre-line1">
                        <span className="mono cre-adv">{c.advertiser ?? (c.price === null ? "unpriced" : "unknown advertiser")}</span>
                        <span className="mono" title={c.price === null ? undefined : `${priceName(c.price_source)}; a bid, not what was paid`}>
                          {priceText(c)}
                        </span>
                      </div>
                      <div className="cre-line2" title={bidderLine(c)}>
                        {bidderLine(c)}
                      </div>
                      <div className="cre-line3 mono">
                        <span>
                          {c.kind} {fmtInt(c.served)} served
                        </span>
                        {c.bytes !== null && c.bytes > HEAVY_BYTES ? (
                          <span className="warn" title="Heavy creative">
                            ▲ {fmtBytes(c.bytes)}
                          </span>
                        ) : (
                          <span className="dim">
                            {c.price === null ? "unpriced" : c.won ? `won ${c.won}` : c.bytes !== null ? fmtBytes(c.bytes) : ""}
                          </span>
                        )}
                      </div>
                    </div>
                  </button>
                ))}
              </div>
            </section>
          ))}
        </div>
        {selected && <Detail key={selected.id} c={selected} session={data.session_id} />}
      </div>
    </>
  );
}
