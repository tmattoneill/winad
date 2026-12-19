// Bidder codes: Prebid bidder codes and Prebid Server seats -> YieldScope vendor. The merged view
// shows where each mapping comes from (shipped with YieldScope, or local in rules.local.yaml).
// "Unmapped codes seen" lists codes from the session's hook events that no rule maps, with a
// one-click map. `#/admin/bidders?code=<code>` (the Live table's marker) pre-fills the form.

import { useMemo, useState } from "react";
import { useLocation } from "react-router-dom";
import { useBidderCodes, useSaveBidder, useUnmapped, type BidderCode } from "../../api/admin";
import ErrorState from "../../components/ErrorState";
import { fmtInt } from "../../components/format";
import type { OnSaved } from "./Admin";
import { errorText } from "./util";

const ORIGIN: Record<string, { text: string; tone: string; title: string }> = {
  packaged: { text: "shipped", tone: "dim", title: "In the rules YieldScope ships" },
  local: { text: "local", tone: "ok", title: "Set on this machine (rules.local.yaml)" },
  removed: { text: "removed", tone: "warn", title: "A shipped mapping hidden on this machine" },
};

export const VENDOR_LIST_ID = "admin-vendors";

export function VendorList({ vendors }: { vendors: string[] }) {
  return (
    <datalist id={VENDOR_LIST_ID}>
      {vendors.map((v) => (
        <option key={v} value={v} />
      ))}
    </datalist>
  );
}

function UnmappedCodes({ session, onMap }: { session: number | null; onMap: (code: string, vendor: string) => void }) {
  const unmapped = useUnmapped(session);
  const [picks, setPicks] = useState<Record<string, string>>({});
  if (session === null) return null;
  if (unmapped.isError) return <ErrorState error={unmapped.error} />;
  const data = unmapped.data;
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Unmapped codes seen</h2>
        <span className="dim">session {session}</span>
      </div>
      <div className="panel-body">
        {!data ? (
          <span className="dim">Loading…</span>
        ) : data.codes.length === 0 ? (
          <span className="dim">
            Every bidder code in this session maps to a vendor.
            {data.stale_events > 0 && ` ${fmtInt(data.stale_events)} stored hook events still carry the old vendor: re-analyse to update them.`}
          </span>
        ) : (
          <table className="table admin-table" aria-label="Unmapped bidder codes">
            <thead>
              <tr>
                <th style={{ width: "200px" }}>Code</th>
                <th className="right" style={{ width: "80px" }}>
                  Events
                </th>
                <th>Map to vendor</th>
              </tr>
            </thead>
            <tbody>
              {data.codes.map((c) => (
                <tr key={c.code}>
                  <td className="mono">{c.code}</td>
                  <td className="right mono">{fmtInt(c.events)}</td>
                  <td>
                    <form
                      className="admin-inline"
                      onSubmit={(e) => {
                        e.preventDefault();
                        const v = (picks[c.code] ?? "").trim();
                        if (v) onMap(c.code, v);
                      }}
                    >
                      <input
                        className="admin-input"
                        list={VENDOR_LIST_ID}
                        aria-label={`Vendor for ${c.code}`}
                        placeholder="vendor…"
                        value={picks[c.code] ?? ""}
                        onChange={(e) => setPicks((p) => ({ ...p, [c.code]: e.target.value }))}
                      />
                      <button type="submit" className="btn primary" disabled={!(picks[c.code] ?? "").trim()}>
                        Map
                      </button>
                    </form>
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

interface TabProps {
  session: number | null;
  onSaved: OnSaved;
}

/** Remounts the tab when `?code=` changes, so the form starts from the linked code. */
export default function BiddersTab(props: TabProps) {
  const location = useLocation();
  const wanted = new URLSearchParams(location.search).get("code") ?? "";
  return <Bidders key={wanted} wanted={wanted} {...props} />;
}

function Bidders({ session, onSaved, wanted }: TabProps & { wanted: string }) {
  const codes = useBidderCodes();
  const save = useSaveBidder();
  const [filter, setFilter] = useState("");
  const [code, setCode] = useState(wanted.toLowerCase());
  const [vendor, setVendor] = useState("");
  const [error, setError] = useState<string | null>(null);

  const rows = useMemo(() => {
    const items = codes.data?.items ?? [];
    const f = filter.trim().toLowerCase();
    return f ? items.filter((i) => i.code.includes(f) || (i.vendor ?? "").toLowerCase().includes(f)) : items;
  }, [codes.data, filter]);

  const run = (vars: { code: string; vendor?: string | null; revert?: boolean }, what: string) => {
    setError(null);
    save.mutate(vars, {
      onSuccess: (r) => {
        onSaved(what, r, { reanalyse: true });
        if (vars.code === code) setVendor("");
      },
      onError: (e) => setError(errorText(e)),
    });
  };

  if (codes.isError) return <ErrorState error={codes.error} onRetry={() => void codes.refetch()} />;
  const existing = codes.data?.items.find((i) => i.code === code.trim().toLowerCase());

  return (
    <div className="admin-stack">
      <VendorList vendors={codes.data?.vendors ?? []} />
      <UnmappedCodes session={session} onMap={(c, v) => run({ code: c, vendor: v }, `${c} → ${v}`)} />
      <section className="panel">
        <div className="panel-head">
          <h2>Map a bidder code</h2>
        </div>
        <form
          className="panel-body admin-inline"
          onSubmit={(e) => {
            e.preventDefault();
            if (code.trim() && vendor.trim()) run({ code: code.trim(), vendor: vendor.trim() }, `${code.trim()} → ${vendor.trim()}`);
          }}
        >
          <input
            className="admin-input mono"
            aria-label="Bidder code"
            placeholder="bidder code"
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
          <span className="dim">→</span>
          <input
            className="admin-input wide"
            list={VENDOR_LIST_ID}
            aria-label="Vendor"
            placeholder={existing?.vendor ?? "vendor (pick or type a new name)"}
            value={vendor}
            onChange={(e) => setVendor(e.target.value)}
          />
          <button type="submit" className="btn primary" disabled={!code.trim() || !vendor.trim() || save.isPending}>
            Save
          </button>
          {existing && <span className="dim small">currently {existing.vendor ?? "removed"} ({ORIGIN[existing.origin]?.text})</span>}
        </form>
        {error && <div className="panel-body crit">{error}</div>}
      </section>
      <section className="panel admin-grow">
        <div className="panel-head">
          <h2>Bidder codes</h2>
          <span className="dim">{fmtInt(rows.length)}</span>
          <span className="spacer" />
          <input
            className="admin-input"
            aria-label="Filter bidder codes"
            placeholder="filter…"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </div>
        <div className="table-wrap">
          <table className="table admin-table" aria-label="Bidder codes">
            <thead>
              <tr>
                <th style={{ width: "180px" }}>Code</th>
                <th>Vendor</th>
                <th style={{ width: "100px" }}>Origin</th>
                <th style={{ width: "200px" }} />
              </tr>
            </thead>
            <tbody>
              {rows.map((r: BidderCode) => {
                const o = ORIGIN[r.origin];
                return (
                  <tr key={r.code} className={r.code === code.trim().toLowerCase() ? "selected" : undefined}>
                    <td className="mono">
                      <button type="button" className="admin-link" onClick={() => setCode(r.code)}>
                        {r.code}
                      </button>
                    </td>
                    <td>
                      {r.vendor ?? <span className="mute">–</span>}
                      {r.origin !== "packaged" && r.packaged_vendor && r.packaged_vendor !== r.vendor && (
                        <span className="dim small"> (shipped: {r.packaged_vendor})</span>
                      )}
                    </td>
                    <td className={o?.tone} title={o?.title}>
                      {o?.text}
                    </td>
                    <td className="right">
                      {r.origin === "packaged" && (
                        <button type="button" className="btn" onClick={() => run({ code: r.code, vendor: null }, `${r.code} removed`)}>
                          Remove
                        </button>
                      )}
                      {r.origin !== "packaged" && r.packaged_vendor && (
                        <button type="button" className="btn" onClick={() => run({ code: r.code, revert: true }, `${r.code} reverted`)}>
                          Revert to shipped
                        </button>
                      )}
                      {r.origin === "local" && !r.packaged_vendor && (
                        <button type="button" className="btn" onClick={() => run({ code: r.code, vendor: null }, `${r.code} removed`)}>
                          Remove
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
