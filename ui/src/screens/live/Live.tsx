// Live screen (spec 5.2, the htop view): header meters, three modes over one stream
// (Bidders, Auctions, Events; Tab switches) and the event tail. Data comes from the SSE
// stream (useLiveStream); for an ended session the stream sends the final snapshot and ends.
//
// Keys (ignored while typing in an input): Tab mode, s/S sort column / reverse, Space pause
// the tail, e errors only, f follow the selected bidder, ↑ ↓ j k select, Enter open the
// latest bid request of the selected bidder in the drawer.

import { useEffect, useMemo, useRef, useState } from "react";
import { latestBidRequestRow, useLiveSessions, type BidderRow } from "../../api/live";
import { fmtDuration, fmtInt } from "../../components/format";
import { openRequest, useScope } from "../../app/store";
import BidderTable from "./BidderTable";
import CaptureControl from "./CaptureControl";
import EventTail from "./EventTail";
import LiveMeters from "./LiveMeters";
import { visibleLines, type LiveState } from "./reducer";
import { DEFAULT_SORT, nextSort, reverseSort, sortLabel, sortRows } from "./sort";
import type { TailLine } from "./tags";
import { useLiveStream } from "./useLiveStream";
import "./live.css";

const MODES = ["bidders", "auctions", "events"] as const;
type Mode = (typeof MODES)[number];

function typing(target: EventTarget | null, key: string): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.tagName === "BUTTON") return key === " " || key === "Enter"; // let buttons click
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

function RecPill({ state }: { state: LiveState }) {
  const source = state.hello?.source;
  if (state.ended || source === "store") {
    return (
      <span className="rec ended" title={state.ended?.reason ?? state.hello?.session.end_reason ?? undefined}>
        ■ ENDED
      </span>
    );
  }
  if (state.connection === "reconnecting") return <span className="rec warn">▲ RECONNECTING</span>;
  if (!state.live) return <span className="rec dim">connecting…</span>;
  const started = state.hello?.session.started_at ?? null;
  const elapsed = started !== null && state.now !== null ? state.now - started : null;
  return (
    <span
      className="rec live"
      title={source === "bus" ? "Captured by this server: events within a second" : "Captured by another process: read from the store about a second behind"}
    >
      ● REC {fmtDuration(elapsed)}
      <span className="rec-src">{source === "bus" ? "live" : "store +1 s"}</span>
    </span>
  );
}

export default function Live() {
  const session = useScope((s) => s.session);
  const q = useScope((s) => s.q);
  const setFeedback = useScope((s) => s.setFeedback);
  const setScreen = useScope((s) => s.setScreen);
  const setSession = useScope((s) => s.setSession);
  const [state, dispatch] = useLiveStream(session, q);
  const [mode, setMode] = useState<Mode>("bidders");
  const [sort, setSort] = useState(DEFAULT_SORT);
  const [selected, setSelected] = useState<string | null>(null);
  const [followed, setFollowed] = useState<string | null>(null);
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const rows = useMemo(() => sortRows(state.rows, sort), [state.rows, sort]);
  const lines = useMemo(() => visibleLines(state.tail, errorsOnly), [state.tail, errorsOnly]);
  const ended = state.ended !== null || state.hello?.source === "store";
  const liveSessions = useLiveSessions(ended);
  const newer = liveSessions.data?.find((s) => s.id !== state.hello?.session.id);

  useEffect(() => {
    if (!state.hello) return;
    const errors = state.hello.query.errors;
    setFeedback({ text: `${fmtInt(state.rows.length)} bidders`, errors });
  }, [state.hello, state.rows.length, setFeedback]);

  const openBidder = async (row: BidderRow) => {
    setNotice(null);
    if (row.last_row !== null) {
      openRequest(row.last_row);
      return;
    }
    const sid = state.hello?.session.id ?? session;
    if (sid === null || sid === undefined) return;
    try {
      const found = await latestBidRequestRow(sid, row.bidder);
      if (found !== null) openRequest(found);
      else setNotice(`No stored bid request for ${row.bidder} yet.`);
    } catch {
      setNotice(`Could not look up ${row.bidder}'s requests.`);
    }
  };

  // Keyboard, through a ref so the listener sees current state without re-binding.
  const keys = useRef<(e: KeyboardEvent) => boolean>(() => false);
  const handleKey = (e: KeyboardEvent): boolean => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented || typing(e.target, e.key)) return false;
    const inTable = e.target instanceof HTMLElement && e.target.closest(".table-wrap") !== null;
    switch (e.key) {
      case "Tab": {
        const i = MODES.indexOf(mode);
        setMode(MODES[(i + (e.shiftKey ? MODES.length - 1 : 1)) % MODES.length] ?? "bidders");
        return true;
      }
      case "s":
        setSort(nextSort(sort));
        return true;
      case "S":
        setSort(reverseSort(sort));
        return true;
      case " ":
        dispatch({ event: "pause" });
        return true;
      case "e":
        setErrorsOnly((v) => !v);
        return true;
      case "f":
        setFollowed((f) => (f === selected || selected === null ? null : selected));
        return true;
    }
    if (inTable || mode !== "bidders") return false; // the table handles its own arrows/Enter
    const index = rows.findIndex((r) => r.bidder === selected);
    const move = (delta: number) => {
      const next = rows[Math.max(0, Math.min(rows.length - 1, (index < 0 ? -1 : index) + delta))];
      if (next) setSelected(next.bidder);
    };
    switch (e.key) {
      case "ArrowDown":
      case "j":
        move(1);
        return true;
      case "ArrowUp":
      case "k":
        move(-1);
        return true;
      case "Enter": {
        const row = rows[index];
        if (row) void openBidder(row);
        return row !== undefined;
      }
    }
    return false;
  };
  useEffect(() => {
    keys.current = handleKey;
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (keys.current(e)) e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const meters = state.meters;
  const running = meters?.running_auction;
  const tailHead = (
    <div className="panel-head">
      <h2>Event tail</h2>
      <span className="dim mono">
        {followed ? `following ${followed}` : errorsOnly ? "errors only" : `${fmtInt(lines.length)} lines`}
        {errorsOnly && followed ? ", errors only" : ""}
      </span>
      <span className="spacer" />
      {state.paused && (
        <span className="warn mono" role="status">
          ▲ paused, {fmtInt(state.queued.length)} queued (Space resumes)
        </span>
      )}
      {state.dropped > 0 && <span className="warn mono">{fmtInt(state.dropped)} dropped (slow connection)</span>}
    </div>
  );
  const openLine = (l: TailLine) => {
    if (l.row !== null) openRequest(l.row);
  };

  return (
    <div className="live">
      {ended && (
        <div className="live-banner" role="status">
          <span>
            ■ Session #{state.hello?.session.id} ended
            {state.ended?.reason || state.hello?.session.end_reason
              ? `: ${state.ended?.reason ?? state.hello?.session.end_reason}`
              : ""}
            . Showing its final numbers.
          </span>
          {newer && (
            <button type="button" className="btn primary" onClick={() => setSession(newer.id)}>
              Follow live session #{newer.id}
            </button>
          )}
        </div>
      )}
      {state.live && state.idleS !== null && state.idleS > 60 && (
        <div className="live-banner warn" role="status">
          ▲ No new rows for {Math.round(state.idleS)} s. The capture may have stopped without closing the session.
        </div>
      )}
      <LiveMeters meters={meters} live={state.live} />
      <section className="panel live-main">
        <div className="panel-head">
          <div className="modes" role="tablist" aria-label="Live mode">
            {MODES.map((m) => (
              <button
                key={m}
                type="button"
                role="tab"
                aria-selected={mode === m}
                className={`mode${mode === m ? " active" : ""}`}
                onClick={() => setMode(m)}
              >
                {m[0]?.toUpperCase()}
                {m.slice(1)}
              </button>
            ))}
          </div>
          <span className="dim mono">Tab to switch</span>
          <span className="spacer" />
          <span className="dim mono live-status">
            {mode === "bidders" && sortLabel(sort)}
            {running &&
              `. Auction running: ${running.answered} of ${running.asked} answered${
                running.elapsed_ms !== null ? `, ${fmtInt(running.elapsed_ms)}${running.timeout_ms ? ` of ${fmtInt(running.timeout_ms)}` : ""} ms` : ""
              }`}
          </span>
          <RecPill state={state} />
          <CaptureControl />
        </div>
        {notice && <div className="live-notice warn mono">{notice}</div>}
        {mode === "bidders" && (
          <BidderTable
            rows={rows}
            sort={sort}
            onSort={setSort}
            selected={selected}
            onSelect={(r) => setSelected(r.bidder)}
            onActivate={(r) => void openBidder(r)}
            followed={followed}
            sparkSpan={meters?.spark_span_s ?? 60}
            live={state.live}
          />
        )}
        {mode === "auctions" && (
          <div className="live-empty">
            <p>Auctions mode (one row per auction, filling in as events arrive) comes with the Auctions screen.</p>
            <button type="button" className="btn" onClick={() => setScreen("auctions")}>
              <span className="k">3</span>Open Auctions
            </button>
          </div>
        )}
        {mode === "events" && (
          <>
            {tailHead}
            <EventTail lines={lines} followed={followed} onOpen={openLine} tall />
          </>
        )}
      </section>
      {mode === "bidders" && (
        <section className="panel live-tail">
          {tailHead}
          <EventTail lines={lines} followed={followed} onOpen={openLine} />
        </section>
      )}
      <div className="live-keys" aria-label="Keys">
        <span><kbd>/</kbd> Filter</span>
        <span><kbd>s</kbd> Sort</span>
        <span><kbd>Space</kbd> {state.paused ? "Resume" : "Pause"}</span>
        <span className={followed ? "on" : undefined}><kbd>f</kbd> Follow</span>
        <span className={errorsOnly ? "on" : undefined}><kbd>e</kbd> Errors only</span>
        <span><kbd>Enter</kbd> Detail</span>
        <span><kbd>Tab</kbd> Mode</span>
      </div>
    </div>
  );
}
