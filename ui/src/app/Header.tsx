import { useState } from "react";
import { useSessions, useSummary } from "../api/core";
import Chip from "../components/Chip";
import { fmtClock } from "../components/format";
import { runAppliesTo, runIgnoredReason } from "./runScope";
import { SERVER_DOWN_TITLE, useServerReachable } from "./serverStatus";
import { useScope } from "./store";

export const QUERY_INPUT_ID = "winad-query";

function QueryBar() {
  const q = useScope((s) => s.q);
  const setQuery = useScope((s) => s.setQuery);
  const feedback = useScope((s) => s.feedback);
  const [draft, setDraft] = useState(q);
  const [shown, setShown] = useState(q);
  if (q !== shown) {
    // The committed query changed elsewhere (URL, back button): show it.
    setShown(q);
    setDraft(q);
  }
  return (
    <form
      className="querybar"
      role="search"
      onSubmit={(e) => {
        e.preventDefault();
        setQuery(draft.trim());
      }}
    >
      <span className="slash">/</span>
      <input
        id={QUERY_INPUT_ID}
        type="text"
        value={draft}
        spellCheck={false}
        autoComplete="off"
        placeholder="Filter this screen (press /, Enter to apply)"
        aria-label="Filter"
        onChange={(e) => {
          setDraft(e.target.value);
          // Emptying the box clears the filter at once: an empty box must never hide rows.
          if (!e.target.value.trim() && q) setQuery("");
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            setDraft(q);
            e.currentTarget.blur();
          }
        }}
      />
      {draft.trim() !== q && <span className="feedback">Enter to apply</span>}
      {q && (
        <button
          type="button"
          className="query-clear"
          aria-label="Clear filter"
          title="Clear filter"
          onClick={() => {
            setDraft("");
            setQuery("");
          }}
        >
          ✕
        </button>
      )}
      {feedback.errors.map((err) => (
        <Chip key={err.term} tone="crit" title={`Ignored on this screen: ${err.reason}`}>
          ▲ {err.term} ignored
        </Chip>
      ))}
      {feedback.text && <span className="feedback">{feedback.text}</span>}
    </form>
  );
}

/** "medal.tv, x.com +3": the first sites visited, in order. */
function sitesText(hosts: string[], limit = 2): string {
  const more = hosts.length - limit;
  return hosts.slice(0, limit).join(", ") + (more > 0 ? ` +${more}` : "");
}

function Breadcrumb() {
  const session = useScope((s) => s.session);
  const run = useScope((s) => s.run);
  const screen = useScope((s) => s.screen);
  const admin = useScope((s) => s.admin) !== null;
  // The chosen run stays in the scope for the screens that use it; the others cover every run.
  const runApplies = runAppliesTo(screen, admin);
  const setSession = useScope((s) => s.setSession);
  const setRun = useScope((s) => s.setRun);
  const sessions = useSessions();
  const summary = useSummary(session);
  const current = sessions.data?.find((s) => s.id === session);
  const runs = summary.data?.session.runs ?? [];
  return (
    <nav className="crumbs" aria-label="Scope">
      <span title={current?.browser ?? undefined}>
        {current?.app ?? summary.data?.session.app ?? "…"}
      </span>
      <span className="sep">/</span>
      <select
        className="crumb-select"
        aria-label="Session"
        value={typeof session === "number" ? String(session) : ""}
        onChange={(e) => setSession(Number(e.target.value))}
      >
        {!sessions.data?.length && <option value="">no sessions</option>}
        {sessions.data?.map((s) => (
          <option key={s.id} value={s.id}>
            #{s.id} {s.label ?? ""} {s.live ? "(live)" : ""}
            {s.sites.length ? ` · ${sitesText(s.sites)}` : ""}
          </option>
        ))}
      </select>
      {runs.length > 1 ? (
        <>
          <span className="sep">/</span>
          <select
            className="crumb-select"
            aria-label="Run"
            value={runApplies && run !== null ? String(run) : ""}
            disabled={!runApplies}
            title={runApplies ? undefined : runIgnoredReason(screen, admin)}
            onChange={(e) => setRun(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">all runs</option>
            {runs.map((r, i) => (
              <option key={r.id} value={r.id}>
                run {i + 1}
              </option>
            ))}
          </select>
        </>
      ) : runs.length === 1 ? (
        <>
          <span className="sep">/</span>
          <span>run 1</span>
        </>
      ) : null}
      {current && current.sites.length > 0 && (
        <>
          <span className="sep">/</span>
          <span className="dim" title={`Sites visited: ${current.sites.join(", ")}`}>
            {sitesText(current.sites)}
          </span>
        </>
      )}
    </nav>
  );
}

function StatusPill() {
  const session = useScope((s) => s.session);
  const summary = useSummary(session);
  const reachable = useServerReachable();
  const s = summary.data?.session;
  // The last summary may say LIVE, but it is old: the server stopped answering.
  if (!reachable) {
    return (
      <div className="status-pill offline" role="status" title={SERVER_DOWN_TITLE}>
        <span className="dot" />
        NOT REACHABLE
      </div>
    );
  }
  if (!s) return <div className="status-pill" role="status" />;
  return s.live ? (
    <div className="status-pill live" role="status" title="No end recorded yet: live, or the capture stopped without closing">
      <span className="dot" />
      LIVE
    </div>
  ) : (
    <div className="status-pill" role="status" title={s.end_reason ?? undefined}>
      <span className="dot" />
      ENDED {fmtClock(s.ended_at, false)}
    </div>
  );
}

export default function Header() {
  return (
    <header className="shell-header">
      <div className="wordmark">WINAD</div>
      <Breadcrumb />
      <QueryBar />
      <StatusPill />
    </header>
  );
}
