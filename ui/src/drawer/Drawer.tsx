// Right-side request detail drawer. Opened from anywhere with openRequest(row) (app/store);
// Esc closes it; pinned, it stays open across screen changes.

import { useState } from "react";
import { useRequestDetail } from "../api/core";
import ErrorState from "../components/ErrorState";
import { fmtMs } from "../components/format";
import { useScope } from "../app/store";
import { HeadersTab, ParsedTab, PayloadTab, RelatedTab, ResponseTab, TimingTab } from "./tabs";
import "./drawer.css";

export const TABS = ["Headers", "Payload", "Response", "Parsed", "Timing", "Related"] as const;
export type Tab = (typeof TABS)[number];

export default function Drawer() {
  const row = useScope((s) => s.drawer.row);
  const pinned = useScope((s) => s.drawer.pinned);
  const close = useScope((s) => s.closeDrawer);
  const togglePin = useScope((s) => s.togglePin);
  const [tab, setTab] = useState<Tab>("Headers");
  const detail = useRequestDetail(row);

  if (row === null) return null;
  const d = detail.data;
  const r = d?.request;
  const counts: Partial<Record<Tab, number>> = d
    ? { Parsed: d.parsed.length, Related: d.redirects.length + d.console.length }
    : {};

  return (
    <aside className={`drawer${pinned ? " pinned" : ""}`} aria-label="Request detail">
      <header className="drawer-head">
        <div className="drawer-title">
          <span className="mono dim">#{row}</span>
          {r && (
            <>
              <span className="mono">{r.method}</span>
              <span className={`mono ${r.failed ? "crit" : r.status && r.status < 400 ? "ok" : "dim"}`}>
                {r.status ?? (r.canceled ? "cancelled" : (r.outcome ?? "–"))}
              </span>
              <span className="mono drawer-url" title={r.url}>
                {r.host}
                <span className="dim">{r.path}</span>
              </span>
              <span className="mono dim">{fmtMs(r.duration_ms)}</span>
            </>
          )}
        </div>
        <button type="button" className={`btn${pinned ? " on" : ""}`} onClick={togglePin} title="Keep open across screens">
          {pinned ? "Pinned" : "Pin"}
        </button>
        <button type="button" className="btn" onClick={close} title="Close (Esc)">
          <span className="k">Esc</span>Close
        </button>
      </header>
      <nav className="drawer-tabs" role="tablist">
        {TABS.map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            aria-selected={tab === t}
            className={tab === t ? "active" : undefined}
            onClick={() => setTab(t)}
          >
            {t}
            {counts[t] ? <span className="mute"> {counts[t]}</span> : null}
          </button>
        ))}
      </nav>
      <div className="drawer-body">
        {detail.isPending && <div className="mute drawer-section">Loading…</div>}
        {detail.isError && <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />}
        {d && tab === "Headers" && <HeadersTab d={d} />}
        {d && tab === "Payload" && <PayloadTab d={d} />}
        {d && tab === "Response" && <ResponseTab d={d} />}
        {d && tab === "Parsed" && <ParsedTab d={d} />}
        {d && tab === "Timing" && <TimingTab d={d} />}
        {d && tab === "Related" && <RelatedTab d={d} />}
      </div>
    </aside>
  );
}
