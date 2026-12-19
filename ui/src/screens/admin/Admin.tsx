// Admin panel (`#/admin/<tab>`): YieldScope's config files behind a UI. Needs no session, so App
// renders it before the "no sessions" gate. Tabs: API keys, bidder codes, rules & hosts,
// buyers, enrichment & mappings.
//
// Rules edits go to rules.local.yaml (an overlay on the rules YieldScope ships); the server checks
// every edit before writing and reloads its rules at once. A running capture keeps the rules
// it started with ("restart the capture"), and stored sessions keep the vendors they were
// labelled with until they are re-analysed (offered after a save).

import { useState } from "react";
import { useSessions } from "../../api/core";
import { useAdminConfig, useReanalyse, useReload, type SaveResult } from "../../api/admin";
import ErrorState from "../../components/ErrorState";
import { useScope } from "../../app/store";
import BiddersTab from "./BiddersTab";
import BuyersTab from "./BuyersTab";
import EnrichmentTab from "./EnrichmentTab";
import KeysTab from "./KeysTab";
import RulesTab from "./RulesTab";
import { errorText } from "./util";
import "./admin.css";

export const ADMIN_TABS = [
  { key: "keys", label: "API keys" },
  { key: "bidders", label: "Bidder codes" },
  { key: "rules", label: "Rules & hosts" },
  { key: "buyers", label: "Buyers" },
  { key: "enrichment", label: "Enrichment & mappings" },
] as const;

/** What a save did, shown above the tab until the next one. */
export interface Notice {
  text: string;
  tone: "ok" | "warn" | "crit";
  /** Offer to re-analyse the session (rules changed what stored rows should say). */
  reanalyse?: boolean;
}

export type OnSaved = (what: string, result: SaveResult | null, opts?: { reanalyse?: boolean }) => void;

/** The session the panel works with: the scope's, else the newest. */
export function useAdminSession(): number | null {
  const session = useScope((s) => s.session);
  const sessions = useSessions();
  if (typeof session === "number") return session;
  return sessions.data?.[0]?.id ?? null;
}

export default function Admin() {
  const tab = useScope((s) => s.admin) ?? "keys";
  const setAdmin = useScope((s) => s.setAdmin);
  const config = useAdminConfig();
  const session = useAdminSession();
  const reload = useReload();
  const reanalyse = useReanalyse();
  const [notice, setNotice] = useState<Notice | null>(null);

  const onSaved: OnSaved = (what, result, opts) => {
    const restart = result?.reload?.restart_required;
    setNotice({
      text: `${what} saved.${result?.reload ? " Rules reloaded." : ""}${restart ? " A capture is running: restart it to apply." : ""}`,
      tone: restart ? "warn" : "ok",
      reanalyse: opts?.reanalyse,
    });
  };

  const doReload = () =>
    reload.mutate(undefined, {
      onSuccess: (r) =>
        setNotice({
          text: `Reloaded from the files: ${r.rules} rules, ${r.bidder_codes} bidder codes.${r.restart_required ? " Restart the running capture to apply." : ""}`,
          tone: r.restart_required ? "warn" : "ok",
        }),
      onError: (e) => setNotice({ text: errorText(e), tone: "crit" }),
    });

  const doReanalyse = () => {
    if (session === null) return;
    reanalyse.mutate(session, {
      onSuccess: (r) => {
        const n = (r.counts.reclassified ?? 0) + (r.counts.ad_event_vendors ?? 0);
        setNotice({
          text: `Session ${r.session_id} re-analysed: ${r.counts.reclassified ?? 0} requests re-labelled, ${r.counts.ad_event_vendors ?? 0} hook events re-mapped.${n ? "" : " Nothing changed."}`,
          tone: "ok",
        });
      },
      onError: (e) => setNotice({ text: errorText(e), tone: "crit" }),
    });
  };

  const current = ADMIN_TABS.find((t) => t.key === tab) ?? ADMIN_TABS[0];
  const cfg = config.data;

  return (
    <div className="admin">
      <div className="admin-head">
        <h1>Admin</h1>
        <div className="admin-tabs" role="tablist">
          {ADMIN_TABS.map((t) => (
            <button
              key={t.key}
              type="button"
              role="tab"
              aria-selected={t.key === current.key}
              className={`admin-tab${t.key === current.key ? " active" : ""}`}
              onClick={() => {
                setNotice(null);
                setAdmin(t.key);
              }}
            >
              {t.label}
            </button>
          ))}
        </div>
        <span className="spacer" />
        <button type="button" className="btn" onClick={doReload} disabled={reload.isPending} title="Re-read the rules files (after editing them by hand)">
          Reload rules
        </button>
      </div>
      {config.isError && <ErrorState error={config.error} onRetry={() => void config.refetch()} />}
      {cfg && (
        <div className="admin-meta dim">
          Data folder <span className="mono">{cfg.data_dir}</span> · rules:{" "}
          {cfg.rules.mode === "override" ? (
            <span className="warn" title={cfg.rules.override_path}>
              full override rules.yaml (shipped rules not used)
            </span>
          ) : (
            "shipped"
          )}{" "}
          + local overlay <span className="mono">{cfg.rules.overlay_exists ? "rules.local.yaml" : "(none yet)"}</span>
          {cfg.capture_running && <span className="warn"> · capture running</span>}
          {cfg.rules.overlay_error && <div className="crit">rules.local.yaml: {cfg.rules.overlay_error}</div>}
        </div>
      )}
      {notice && (
        <div className={`admin-notice ${notice.tone}`} role="status">
          <span>{notice.text}</span>
          {notice.reanalyse && session !== null && (
            <button type="button" className="btn" onClick={doReanalyse} disabled={reanalyse.isPending || cfg?.capture_running}>
              {reanalyse.isPending ? "Re-analysing…" : `Re-analyse session ${session}`}
            </button>
          )}
          <button type="button" className="btn" aria-label="Dismiss" onClick={() => setNotice(null)}>
            ×
          </button>
        </div>
      )}
      <div className="admin-body">
        {current.key === "keys" && <KeysTab />}
        {current.key === "bidders" && <BiddersTab session={session} onSaved={onSaved} />}
        {current.key === "rules" && <RulesTab session={session} onSaved={onSaved} />}
        {current.key === "buyers" && <BuyersTab onSaved={onSaved} />}
        {current.key === "enrichment" && <EnrichmentTab session={session} />}
      </div>
    </div>
  );
}
