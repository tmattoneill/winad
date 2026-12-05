// Brief (spec section 5.1): what is wrong, what changed, what to do. A verdict line, KPI tiles
// with deltas against the baseline session, the ranked findings, and on the right the top
// bidders, top advertisers and changes since the baseline.
//
// Keys on the findings list: ↑ ↓ (j k) select, Enter opens the evidence (the request list with
// the finding's query, or the one request in the drawer), a opens the auction the finding points
// at (when it has one), c copies a note, m mutes (or unmutes) the finding for this rule and
// subject.

import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useSummary } from "../../api/core";
import { useFindings, type Finding, type FindingsResponse, type KpiKey } from "../../api/findings";
import { copyText } from "../../app/clipboard";
import { typing } from "../../app/keys";
import { useScope } from "../../app/store";
import EmptyState from "../../components/EmptyState";
import ErrorState from "../../components/ErrorState";
import Meter from "../../components/Meter";
import Money from "../../components/Money";
import SeverityGlyph, { type Severity } from "../../components/SeverityGlyph";
import Tile from "../../components/Tile";
import { fmtClock, fmtInt, fmtMoney } from "../../components/format";
import { go, openAuction, openEvidence } from "./evidence";
import { KPI_ORDER, kpiDelta, kpiDisplay } from "./kpi";
import { useMutes } from "./mutes";
import { evidenceText, noteText } from "./note";
import "./brief.css";

const GLYPH_LEVEL: Record<Finding["severity"], Severity> = {
  critical: "crit",
  warn: "warn",
  info: "info",
  insight: "insight",
};

// -- verdict and KPIs --------------------------------------------------------------------------

function Verdict({ data }: { data: FindingsResponse }) {
  const v = data.verdict;
  const tail = v.headline.slice(v.lead.length);
  return (
    <section className="panel brief-verdict" aria-label="Verdict">
      <h1>
        {v.lead}
        <span className={v.tone === "crit" ? "crit" : undefined}>{tail}</span>
      </h1>
      <p className="dim">{v.detail}</p>
    </section>
  );
}

function KpiTiles({ data }: { data: FindingsResponse }) {
  const base = data.baseline ? `vs #${data.baseline.session_id}` : null;
  return (
    <section className="brief-kpis" aria-label="Key numbers">
      {KPI_ORDER.map((key: KpiKey) => {
        const k = data.kpis[key];
        if (!k) return null;
        const shown = kpiDisplay(k);
        const delta = kpiDelta(key, k);
        const target = k.screen ?? (k.query ? "_requests" : null);
        const note = delta ? (
          <span title={k.note}>
            <span className={delta.tone ?? undefined}>{delta.text}</span> {base}
          </span>
        ) : (
          <span title={k.note}>{k.note}</span>
        );
        return (
          <Tile
            key={key}
            label={k.label}
            value={<span title={`${k.note}${k.source ? ` (${k.source})` : ""}`}>{shown.value}</span>}
            unit={shown.unit || undefined}
            note={note}
            onClick={target ? () => go(target, k.query ?? "") : undefined}
          />
        );
      })}
    </section>
  );
}

// -- findings ----------------------------------------------------------------------------------

interface FindingsProps {
  data: FindingsResponse;
  sessionLabel: string | null;
  startedAt: number | null;
}

function FindingsPanel({ data, sessionLabel, startedAt }: FindingsProps) {
  const { mutes, mute, unmute } = useMutes();
  const [showMuted, setShowMuted] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draft, setDraft] = useState<{ id: string; reason: string } | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const reasonRef = useRef<HTMLInputElement>(null);

  const mutedCount = data.findings.filter((f) => mutes[f.id]).length;
  const visible = useMemo(
    () => (showMuted ? data.findings : data.findings.filter((f) => !mutes[f.id])),
    [data.findings, mutes, showMuted],
  );
  const selected = visible.find((f) => f.id === selectedId) ?? visible[0] ?? null;
  const index = selected ? visible.indexOf(selected) : -1;

  useEffect(() => {
    if (!flash) return;
    const t = window.setTimeout(() => setFlash(null), 2500);
    return () => window.clearTimeout(t);
  }, [flash]);

  useEffect(() => {
    if (draft) reasonRef.current?.focus();
  }, [draft]);

  useEffect(() => {
    if (!selected) return;
    const el = listRef.current?.querySelector<HTMLElement>(`[data-id="${CSS.escape(selected.id)}"]`);
    el?.scrollIntoView?.({ block: "nearest" });
  }, [selected]);

  const copy = useCallback(
    async (f: Finding) => {
      const when = startedAt ? new Date(startedAt * 1000).toLocaleString() : null;
      const ok = await copyText(noteText(f, { sessionId: data.session_id, sessionLabel, when }));
      setFlash(ok ? "Copied the note to the clipboard." : "The browser refused the clipboard.");
    },
    [data.session_id, sessionLabel, startedAt],
  );

  const toggleMute = useCallback(
    (f: Finding) => {
      if (mutes[f.id]) {
        unmute(f.id);
        setFlash(`Unmuted ${f.rule} for ${f.subject}.`);
      } else {
        setDraft({ id: f.id, reason: "" });
      }
    },
    [mutes, unmute],
  );

  const open = useCallback((f: Finding) => {
    if (!openEvidence(f)) setFlash("No request rows behind this finding.");
  }, []);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || !visible.length) return;
    const move = (to: number) => {
      const next = visible[Math.max(0, Math.min(visible.length - 1, to))];
      if (next) setSelectedId(next.id);
    };
    switch (e.key) {
      case "ArrowDown":
      case "j":
        move(index + 1);
        break;
      case "ArrowUp":
      case "k":
        move(index - 1);
        break;
      case "Home":
        move(0);
        break;
      case "End":
        move(visible.length - 1);
        break;
      case "Enter":
        if (selected) open(selected);
        break;
      case "a":
        if (!selected?.auction) return;
        openAuction(selected.auction);
        break;
      case "c":
        if (selected) void copy(selected);
        break;
      case "m":
        if (selected) toggleMute(selected);
        break;
      default:
        return;
    }
    e.preventDefault();
  };

  const confirmMute = () => {
    if (!draft) return;
    const f = data.findings.find((x) => x.id === draft.id);
    if (f) {
      mute(f, draft.reason || "no reason given");
      setFlash(`Muted ${f.rule} for ${f.subject}.`);
    }
    setDraft(null);
    listRef.current?.focus();
  };

  return (
    <section className="panel brief-findings" aria-label="Findings">
      <div className="panel-head">
        <h2>Findings</h2>
        <span className="mono dim">
          {fmtInt(data.findings.length - mutedCount)} open, {fmtInt(mutedCount)} muted
        </span>
        <label className="brief-toggle dim">
          <input type="checkbox" checked={showMuted} onChange={(e) => setShowMuted(e.target.checked)} /> show muted
        </label>
        <span className="spacer" />
        <span className="mono dim">sort: impact</span>
      </div>
      {visible.length === 0 ? (
        <EmptyState title={data.findings.length ? "Every finding is muted." : "No findings for this session."}>
          {data.findings.length ? "Tick “show muted” to see them." : "Nothing in the stored data needs attention."}
        </EmptyState>
      ) : (
        <div
          className="finding-list"
          role="listbox"
          aria-label="Findings, ranked"
          aria-activedescendant={selected ? `finding-${selected.id}` : undefined}
          tabIndex={0}
          ref={listRef}
          onKeyDown={onKeyDown}
        >
          {visible.map((f) => {
            const muted = mutes[f.id];
            const e = f.evidence;
            return (
              <div
                key={f.id}
                id={`finding-${f.id}`}
                data-id={f.id}
                role="option"
                aria-selected={f.id === selected?.id}
                className={`finding-row${f.id === selected?.id ? " selected" : ""}${muted ? " muted" : ""}`}
                onClick={() => setSelectedId(f.id)}
                onDoubleClick={() => open(f)}
              >
                <div className="finding-sev">
                  <SeverityGlyph level={GLYPH_LEVEL[f.severity]} label />
                </div>
                <div className="finding-main">
                  <div className="finding-title">{f.title}</div>
                  <div className="finding-detail dim">{f.detail}</div>
                  {muted && <div className="finding-muted mute">Muted: {muted.reason}</div>}
                  {draft?.id === f.id && (
                    <form
                      className="finding-mute-form"
                      onSubmit={(ev) => {
                        ev.preventDefault();
                        confirmMute();
                      }}
                    >
                      <input
                        ref={reasonRef}
                        aria-label="Why mute this finding"
                        placeholder="Reason (Enter to mute, Esc to cancel)"
                        value={draft.reason}
                        onChange={(ev) => setDraft({ id: f.id, reason: ev.target.value })}
                        onKeyDown={(ev) => {
                          if (ev.key === "Escape") {
                            ev.preventDefault();
                            ev.stopPropagation();
                            setDraft(null);
                            listRef.current?.focus();
                          }
                        }}
                      />
                      <button type="submit" className="btn">
                        Mute
                      </button>
                    </form>
                  )}
                </div>
                <div className="finding-evidence" title={evidenceText(f)}>
                  <div className="mono">{e.label}</div>
                  <div className="mono dim">
                    {e.source}
                    {e.query && e.rows !== null && !e.exact ? ` · ${fmtInt(e.rows)} rows` : ""}
                  </div>
                  {f.auction && (
                    <button
                      type="button"
                      className="linkish mono"
                      title={`Open auction ${f.auction} on the Auctions screen (a)`}
                      onClick={(ev) => {
                        ev.stopPropagation();
                        openAuction(f.auction ?? "");
                      }}
                    >
                      auction {f.auction.slice(0, 8)} ›
                    </button>
                  )}
                </div>
                <div className="finding-action dim">{f.next_action}</div>
              </div>
            );
          })}
        </div>
      )}
      <div className="panel-body brief-actions">
        <button type="button" className="btn primary" disabled={!selected} onClick={() => selected && open(selected)}>
          <span className="k">Enter</span>Open evidence
        </button>
        {selected?.auction && (
          <button type="button" className="btn" onClick={() => selected.auction && openAuction(selected.auction)}>
            <span className="k">a</span>Open auction
          </button>
        )}
        <button type="button" className="btn" disabled={!selected} onClick={() => selected && void copy(selected)}>
          <span className="k">c</span>Copy as note
        </button>
        <button type="button" className="btn" disabled={!selected} onClick={() => selected && toggleMute(selected)}>
          <span className="k">m</span>
          {selected && mutes[selected.id] ? "Unmute" : "Mute"}
        </button>
        <span className="dim brief-flash" role="status">
          {flash}
        </span>
      </div>
    </section>
  );
}

// -- right column ------------------------------------------------------------------------------

function TopBidders({ data }: { data: FindingsResponse }) {
  const t = data.top_bidders;
  const sub =
    t.basis === "observed_value"
      ? `share of observed Prebid value, ${fmtMoney(t.total, t.currency)} over ${fmtInt(t.rendered_wins)} rendered wins`
      : t.basis === "wins"
        ? "share of Prebid wins (no priced renders)"
        : t.basis === "bids"
          ? "share of bids (no Prebid wins seen)"
          : null;
  return (
    <section className="panel" aria-label="Top bidders">
      <div className="panel-head">
        <h2>Top bidders</h2>
        {sub && <span className="dim brief-sub">{sub}</span>}
      </div>
      <div className="panel-body">
        {t.items.length === 0 ? (
          <span className="dim">No bids in this session.</span>
        ) : (
          <table className="brief-bars">
            <tbody>
              {t.items.map((b) => (
                <tr key={b.vendor}>
                  <td>
                    {b.others ? (
                      <span>{b.vendor}</span>
                    ) : (
                      <button type="button" className="linkish" onClick={() => go("_requests", `vendor:"${b.vendor}"`)}>
                        {b.vendor}
                      </button>
                    )}
                  </td>
                  <td className="bar">
                    <Meter value={b.share ?? 0} />
                  </td>
                  <td className="num">{b.share === null ? "–" : `${Math.round(b.share * 100)}%`}</td>
                  <td className="num">
                    {t.basis === "observed_value" ? (
                      <Money value={b.value} currency={t.currency} />
                    ) : (
                      `${fmtInt(b.count)} ${t.basis === "wins" ? "win" : "bid"}${b.count === 1 ? "" : "s"}`
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

function TopAdvertisers({ data }: { data: FindingsResponse }) {
  const a = data.top_advertisers;
  return (
    <section className="panel" aria-label="Top advertisers">
      <div className="panel-head">
        <h2>Top advertisers</h2>
        {a.basis === "bids" && <span className="dim brief-sub">by bids (no Prebid wins)</span>}
      </div>
      <div className="panel-body">
        {a.items.length === 0 ? (
          <span className="dim">No advertiser domains in bids or wins.</span>
        ) : (
          <table className="brief-adv">
            <tbody>
              {a.items.map((i) => {
                const n = a.basis === "wins" ? i.wins : i.bids;
                const via = [i.buyers[0], i.via.length ? `via ${i.via.join(", ")}` : null].filter(Boolean).join(" ");
                return (
                  <tr key={i.domain}>
                    <td className="mono">{i.domain}</td>
                    <td className="num">
                      {fmtInt(n)} {a.basis === "wins" ? (n === 1 ? "win" : "wins") : n === 1 ? "bid" : "bids"}
                    </td>
                    <td className="dim">{via}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

/** "a, b, c and 9 more": at most `limit` names in the narrow right column. */
function listed(names: string[], total: number, limit = 6): string {
  const shown = names.slice(0, limit);
  const more = total - shown.length;
  return shown.join(", ") + (more > 0 ? ` and ${more} more` : "");
}

function Changes({ data }: { data: FindingsResponse }) {
  const b = data.baseline;
  return (
    <section className="panel" aria-label="Changes since baseline">
      <div className="panel-head">
        <h2>{b ? `Changes since #${b.session_id}` : "Changes"}</h2>
        {b && (
          <span className="dim brief-sub">
            {b.label ?? ""}
            {b.prebid_versions.length ? ` · Prebid ${b.prebid_versions.join(", ")}` : ""}
          </span>
        )}
      </div>
      <div className="panel-body">
        {!b ? (
          <span className="dim">No earlier session with this profile to compare with.</span>
        ) : data.changes.length === 0 ? (
          <span className="dim">Same bidders, hosts, ad units, IDs and Prebid version as #{b.session_id}.</span>
        ) : (
          <table className="brief-changes">
            <tbody>
              {data.changes.flatMap((c) => {
                const rows = [];
                if (c.added_total) {
                  rows.push(
                    <tr key={`${c.kind}+`}>
                      <td className="ok mono">+</td>
                      <td className="dim">{c.kind}</td>
                      <td className="mono">{listed(c.added, c.added_total)}</td>
                    </tr>,
                  );
                }
                if (c.removed_total) {
                  rows.push(
                    <tr key={`${c.kind}-`}>
                      <td className="warn mono">-</td>
                      <td className="dim">{c.kind}</td>
                      <td className="mono">{listed(c.removed, c.removed_total)}</td>
                    </tr>,
                  );
                }
                return rows;
              })}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

// -- the screen --------------------------------------------------------------------------------

export default function Brief() {
  const session = useScope((s) => s.session);
  const summary = useSummary(session);
  const live = summary.data?.session.live ?? false;
  const findings = useFindings(session, { live });

  if (findings.isError) return <ErrorState error={findings.error} onRetry={() => void findings.refetch()} />;
  if (!findings.data) return <EmptyState title="Working out the findings…" />;
  const data = findings.data;
  const s = summary.data?.session;
  return (
    <div className="brief">
      <Verdict data={data} />
      <KpiTiles data={data} />
      <div className="brief-body">
        <FindingsPanel data={data} sessionLabel={s?.label ?? null} startedAt={s?.started_at ?? null} />
        <aside className="brief-side">
          <TopBidders data={data} />
          <TopAdvertisers data={data} />
          <Changes data={data} />
          {s && (
            <div className="dim mono brief-foot">
              #{data.session_id} {s.label ?? ""} · started {fmtClock(s.started_at, false)}
              {live ? " · live, refreshing" : ""}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
