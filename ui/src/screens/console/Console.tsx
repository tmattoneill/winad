// Console screen (spec 5.10): what the page logged, grouped by message, ad-vendor errors
// first, each entry linked to its request where the store can tell (network request id, or
// the URL a CORS message quotes). Enter or a click on an entry with a request opens it in the
// drawer. Messages are shown as text only.

import { useEffect, useMemo, useState } from "react";
import {
  BUCKETS,
  useConsoleEntries,
  useConsoleGroups,
  type Bucket,
  type ConsoleEntry,
  type ConsoleGroup,
  type ConsoleOptions,
} from "../../api/console";
import { useScope } from "../../app/store";
import EmptyState from "../../components/EmptyState";
import ErrorState from "../../components/ErrorState";
import SeverityGlyph from "../../components/SeverityGlyph";
import Table, { type Column } from "../../components/Table";
import { fmtClock, fmtInt } from "../../components/format";
import {
  BUCKET_LABEL,
  LEVEL_WORD,
  binLabel,
  bars,
  feedbackText,
  fmtRate,
  groupAsNote,
  groupNote,
  groupSources,
  hiddenNote,
  position,
  requestState,
  severityOf,
  shortUrl,
  sourceLabel,
  stackLines,
  targetLabel,
} from "./consoleView";
import "./console.css";

function Bars({ counts, className, label }: { counts: number[]; className: string; label: string }) {
  const heights = bars(counts);
  return (
    <div className={className} role="img" aria-label={label}>
      {heights.map((h, i) => (
        <span key={i} style={{ height: `${Math.max(h * 100, h > 0 ? 8 : 0)}%` }} />
      ))}
    </div>
  );
}

function Level({ bucket }: { bucket: Bucket }) {
  return (
    <span className={`con-level con-${bucket}`}>
      <SeverityGlyph level={severityOf(bucket)} />
      <span>{LEVEL_WORD[bucket]}</span>
    </span>
  );
}

function copy(text: string): void {
  try {
    void navigator.clipboard?.writeText(text);
  } catch {
    // clipboard blocked: nothing else to do
  }
}

export default function Console() {
  const session = useScope((s) => s.session);
  const q = useScope((s) => s.q);
  const run = useScope((s) => s.run);
  const drawerRow = useScope((s) => s.drawer.row);
  const openRequest = useScope((s) => s.openRequest);
  const setFeedback = useScope((s) => s.setFeedback);

  const [levels, setLevels] = useState<Bucket[]>(["error", "warning"]);
  const [grouped, setGrouped] = useState(true);
  const [vendorsFirst, setVendorsFirst] = useState(true);
  const [app, setApp] = useState(true);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  // Expanded / copied apply to one group; selecting another resets them.
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const opts: ConsoleOptions = useMemo(
    () => ({ levels, app, order: vendorsFirst ? "vendor" : "count", run }),
    [levels, app, vendorsFirst, run],
  );
  const groupsQuery = useConsoleGroups(session, q, opts);
  const data = groupsQuery.data;
  const groups = useMemo(() => data?.groups ?? [], [data]);
  const selected = groups.find((g) => g.key === selectedKey) ?? groups[0] ?? null;
  const expandAll = selected !== null && expandedKey === selected.key;
  const copied = selected !== null && copiedKey === selected.key;

  // Entries: the selected group's (grouped mode) or all of them (flat mode).
  const entryKey = grouped ? (selected?.key ?? null) : null;
  const entriesQuery = useConsoleEntries(session, q, opts, entryKey, grouped ? selected !== null : true);
  const entries = useMemo(() => entriesQuery.data?.pages.flatMap((p) => p.items ?? []) ?? [], [entriesQuery.data]);
  const entriesTotal = entriesQuery.data?.pages[0]?.total ?? 0;
  const [selectedEntry, setSelectedEntry] = useState<number | null>(null);

  useEffect(() => {
    if (!data) return;
    setFeedback({ text: feedbackText(grouped ? groups.length : null, data.total), errors: data.query.errors });
  }, [data, groups.length, grouped, setFeedback]);

  const toggleLevel = (b: Bucket) =>
    setLevels((cur) => (cur.includes(b) ? cur.filter((x) => x !== b) : BUCKETS.filter((x) => x === b || cur.includes(x))));

  const openGroup = (g: ConsoleGroup) => {
    const row = g.requests[0]?.row;
    if (row !== undefined) openRequest(row);
  };
  const openEntry = (e: ConsoleEntry) => {
    if (e.request) openRequest(e.request.row);
  };

  // Screen keys: x expands all entries of the group, c copies it as a note.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      const t = e.target;
      if (t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName))) return;
      if (!grouped || !selected) return;
      if (e.key === "x") {
        setExpandedKey(selected.key);
        e.preventDefault();
      } else if (e.key === "c") {
        copy(groupAsNote(selected, data?.session_id ?? String(session)));
        setCopiedKey(selected.key);
        e.preventDefault();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [grouped, selected, data, session]);

  const groupColumns: Column<ConsoleGroup>[] = [
    { key: "level", header: "Level", width: "92px", render: (g) => <Level bucket={g.level} /> },
    { key: "count", header: "Count", width: "64px", align: "right", mono: true, render: (g) => fmtInt(g.count) },
    {
      key: "vendor",
      header: "Vendor",
      width: "150px",
      title: (g) => g.vendor ?? "No vendor rule matched the message, its script or its request",
      render: (g) => (g.vendor ? <span className="con-vendor">{g.vendor}</span> : <span className="mute">Unclassified</span>),
    },
    {
      key: "message",
      header: "Message",
      render: (g) => {
        const note = groupNote(g);
        return (
          <div className="con-msg">
            <div className="mono con-msg-text" title={g.text ?? undefined}>
              {g.message}
            </div>
            {note && <div className="con-msg-note">{note}</div>}
          </div>
        );
      },
    },
    { key: "target", header: "Target", width: "84px", mono: true, render: (g) => <span className="dim">{g.target}</span> },
    { key: "first", header: "First", width: "76px", mono: true, render: (g) => fmtClock(g.first_seen) },
    { key: "last", header: "Last", width: "76px", mono: true, render: (g) => <span className="dim">{fmtClock(g.last_seen)}</span> },
  ];

  const entryColumns: Column<ConsoleEntry>[] = [
    { key: "t", header: "Time", width: "76px", mono: true, render: (e) => fmtClock(e.wall_time) },
    { key: "level", header: "Level", width: "92px", render: (e) => <Level bucket={e.bucket} /> },
    {
      key: "vendor",
      header: "Vendor",
      width: "130px",
      render: (e) => e.vendor ?? <span className="mute">–</span>,
    },
    {
      key: "text",
      header: "Message",
      title: (e) => e.text ?? undefined,
      render: (e) => <span className="mono">{(e.text ?? "").split("\n", 1)[0]}</span>,
    },
    { key: "source", header: "Source", width: "110px", render: (e) => <span className="dim">{sourceLabel(e.kind, e.source)}</span> },
    {
      key: "req",
      header: "Request",
      width: "200px",
      mono: true,
      title: (e) => (e.request ? `${e.request.url}\nlinked by ${e.link === "url" ? "the URL in the message" : "network request id"}` : undefined),
      render: (e) =>
        e.request ? (
          <span>
            <span className={e.request.failed ? "crit" : "ok"}>
              {e.request.cors_error ? "CORS" : (e.request.status ?? (e.request.failed ? "fail" : "–"))}
            </span>{" "}
            {shortUrl(`${e.request.host ?? ""}${e.request.path}`, 40)}
          </span>
        ) : (
          <span className="mute">–</span>
        ),
    },
  ];
  const groupEntryColumns = entryColumns.filter((c) => c.key !== "vendor" && c.key !== "level");

  const counts = data?.counts;
  const hidden = data ? hiddenNote(data.hidden) : null;
  const currentEntry = entries.find((e) => e.id === selectedEntry) ?? null;
  const visibleEntries = expandAll ? entries : entries.slice(0, 50);

  const toolbar = (
    <div className="panel con-toolbar">
      {BUCKETS.map((b) => (
        <button
          key={b}
          type="button"
          className={`con-chip con-${b}${levels.includes(b) ? " on" : ""}`}
          aria-pressed={levels.includes(b)}
          onClick={() => toggleLevel(b)}
        >
          <span className="con-swatch" aria-hidden="true" />
          {BUCKET_LABEL[b]} <span className="mono">{fmtInt(counts?.[b] ?? null)}</span>
        </button>
      ))}
      <span className="con-sep" />
      <button type="button" className={`con-toggle${grouped ? " on" : ""}`} aria-pressed={grouped} onClick={() => setGrouped(!grouped)}>
        Group by message
      </button>
      <button
        type="button"
        className={`con-toggle${vendorsFirst ? " on" : ""}`}
        aria-pressed={vendorsFirst}
        onClick={() => setVendorsFirst(!vendorsFirst)}
        disabled={!grouped}
      >
        Ad vendors first
      </button>
      <button type="button" className={`con-toggle${app ? " on" : ""}`} aria-pressed={app} onClick={() => setApp(!app)} title="Messages from app pages, not ad context">
        App messages
      </button>
      <span className="spacer" />
      {data && (
        <>
          <Bars counts={data.timeline.errors} className="con-spark" label="Errors over the session" />
          <span className="mono dim con-spark-label">errors / {binLabel(data.timeline.bin_s)}</span>
        </>
      )}
    </div>
  );

  if (groupsQuery.isError) {
    return (
      <>
        {toolbar}
        <ErrorState error={groupsQuery.error} onRetry={() => void groupsQuery.refetch()} />
      </>
    );
  }

  const loadingOrEmpty = groupsQuery.isPending ? (
    <EmptyState title="Loading…" />
  ) : levels.length === 0 ? (
    <EmptyState title="No levels selected">Pick Errors, Warnings, Info or Verbose above.</EmptyState>
  ) : (
    <EmptyState title="No console messages match.">{hidden ?? "This session logged nothing at these levels."}</EmptyState>
  );

  return (
    <>
      {toolbar}
      {grouped ? (
        <div className="con-body">
          <section className="panel con-list">
            <Table
              label="Console message groups"
              columns={groupColumns}
              rows={levels.length ? groups : []}
              rowKey={(g) => g.key}
              selectedKey={selected?.key ?? null}
              onSelect={(g) => setSelectedKey(g.key)}
              onActivate={openGroup}
              empty={loadingOrEmpty}
              footer={hidden && groups.length ? <div className="con-foot dim">{hidden}</div> : null}
            />
          </section>
          {selected && levels.length > 0 && (
            <aside className="panel con-detail" aria-label="Message group">
              <div className="panel-head con-detail-head">
                <span className={`con-level con-${selected.level}`}>{LEVEL_WORD[selected.level]}</span>
                <h3>
                  {selected.vendor ?? "Unclassified"}, {fmtInt(selected.count)} occurrence{selected.count === 1 ? "" : "s"}
                </h3>
              </div>
              <div className="con-detail-body">
                <pre className="code con-text">{selected.text}</pre>

                <h4>Occurrences over the session</h4>
                <Bars counts={selected.histogram} className={`con-hist con-${selected.level}`} label="Occurrences over the session" />
                <div className="con-hist-axis mono dim">
                  <span>{fmtClock(data?.timeline.start)}</span>
                  <span>{selected.count > 1 && selected.first_seen && selected.last_seen ? fmtRate(selected.count, selected.last_seen - selected.first_seen) : ""}</span>
                  <span>{fmtClock(data?.timeline.end)}</span>
                </div>

                {selected.requests.length > 0 && (
                  <>
                    <h4>Linked requests</h4>
                    <div className="con-reqs">
                      {selected.requests.map((r) => (
                        <button key={`${r.row}-${r.state}`} type="button" className="con-req" onClick={() => openRequest(r.row)} title="Open in the request drawer">
                          <span className="mono dim">{r.method}</span>
                          <span className="mono con-req-url">{shortUrl(`${r.host ?? ""}${r.path}`, 60)}</span>
                          <span className={`mono ${r.failed ? "crit" : "ok"}`}>{requestState(r)}</span>
                          <span className="mono right">{fmtInt(r.count)}</span>
                        </button>
                      ))}
                    </div>
                  </>
                )}

                <h4>Stack</h4>
                <pre className="con-stack mono">
                  {[
                    ...stackLines(selected.stack),
                    selected.url ? `source: ${position(selected.url, null, null)}` : "",
                    `${groupSources(selected)}; target: ${selected.target ?? "unknown"}`,
                  ]
                    .filter(Boolean)
                    .join("\n") || "No stack recorded."}
                </pre>

                <h4>
                  Entries <span className="mono dim">{fmtInt(entriesTotal)}</span>
                </h4>
                <div className="con-entries">
                  <Table
                    label="Entries of this group"
                    columns={groupEntryColumns}
                    rows={visibleEntries}
                    rowKey={(e) => e.id}
                    selectedKey={selectedEntry}
                    onSelect={(e) => setSelectedEntry(e.id)}
                    onActivate={openEntry}
                    rowClassName={(e) => (e.request && e.request.row === drawerRow ? "con-open" : undefined)}
                    empty={entriesQuery.isPending ? <EmptyState title="Loading…" /> : null}
                  />
                </div>
                {currentEntry && currentEntry.stack && currentEntry.stack.length > 0 && currentEntry.id !== selected.first_entry && (
                  <pre className="con-stack mono">{stackLines(currentEntry.stack).join("\n")}</pre>
                )}
                {entriesQuery.hasNextPage && expandAll && (
                  <button type="button" className="btn" disabled={entriesQuery.isFetchingNextPage} onClick={() => void entriesQuery.fetchNextPage()}>
                    {entriesQuery.isFetchingNextPage ? "Loading…" : "Load more"}
                  </button>
                )}
              </div>
              <div className="con-actions">
                <button type="button" className="btn primary" disabled={!selected.requests.length} onClick={() => openGroup(selected)}>
                  <span className="k">Enter</span>Open request
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    copy(groupAsNote(selected, data?.session_id ?? String(session)));
                    setCopiedKey(selected.key);
                  }}
                >
                  <span className="k">c</span>
                  {copied ? "Copied" : "Copy as note"}
                </button>
                <button type="button" className="btn" disabled={expandAll || entriesTotal <= 50} onClick={() => setExpandedKey(selected.key)}>
                  <span className="k">x</span>Expand all {fmtInt(selected.count)}
                </button>
              </div>
            </aside>
          )}
        </div>
      ) : (
        <section className="panel con-flat">
          <Table
            label="Console entries"
            columns={entryColumns}
            rows={levels.length ? entries : []}
            rowKey={(e) => e.id}
            selectedKey={selectedEntry}
            onSelect={(e) => setSelectedEntry(e.id)}
            onActivate={openEntry}
            rowClassName={(e) => (e.request ? "con-linked" : undefined)}
            empty={entriesQuery.isPending ? <EmptyState title="Loading…" /> : loadingOrEmpty}
            footer={
              <>
                {currentEntry && (
                  <pre className="con-stack mono con-flat-detail">
                    {[
                      currentEntry.text ?? "",
                      "",
                      ...stackLines(currentEntry.stack),
                      `${sourceLabel(currentEntry.kind, currentEntry.source)}; target: ${targetLabel(currentEntry)}; ${position(currentEntry.url, currentEntry.line, currentEntry.col)}`,
                    ].join("\n")}
                  </pre>
                )}
                {entriesQuery.hasNextPage && (
                  <div className="panel-body">
                    <button type="button" className="btn" disabled={entriesQuery.isFetchingNextPage} onClick={() => void entriesQuery.fetchNextPage()}>
                      {entriesQuery.isFetchingNextPage ? "Loading…" : "Load more"}
                    </button>
                  </div>
                )}
                {hidden && <div className="con-foot dim">{hidden}</div>}
              </>
            }
          />
        </section>
      )}
    </>
  );
}
