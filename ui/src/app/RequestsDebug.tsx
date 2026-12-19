// U0 proof of the stack: the session's requests with the query bar applied; click or Enter
// opens the drawer. Hidden route #/s/<session>/_requests (linked from the nav footer). The
// full Network screen is Phase II (U6).

import { useEffect, useMemo, useState } from "react";
import { useRequests, useSummary, type RequestRow } from "../api/core";
import EmptyState from "../components/EmptyState";
import ErrorState from "../components/ErrorState";
import Table, { type Column } from "../components/Table";
import { fmtBytes, fmtInt, fmtMs, fmtOffset } from "../components/format";
import { useScope } from "./store";

export default function RequestsDebug() {
  const session = useScope((s) => s.session);
  const q = useScope((s) => s.q);
  const run = useScope((s) => s.run);
  const selected = useScope((s) => s.drawer.row);
  const openRequest = useScope((s) => s.openRequest);
  const setFeedback = useScope((s) => s.setFeedback);
  const [sort, setSort] = useState("time");
  const summary = useSummary(session);
  const list = useRequests(session, q, { sort, run });
  const start = summary.data?.session.started_at ?? null;

  const rows = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const first = list.data?.pages[0];

  useEffect(() => {
    if (!first) return;
    setFeedback({ text: `${fmtInt(first.total)} requests`, errors: first.query.errors });
  }, [first, setFeedback]);

  const columns: Column<RequestRow>[] = [
    { key: "t", header: "t", width: "70px", mono: true, align: "right", sortKey: "time", render: (r) => fmtOffset(r.wall_time, start) },
    { key: "method", header: "Method", width: "64px", mono: true, sortKey: "method", render: (r) => r.method ?? r.kind },
    {
      key: "status",
      header: "Status",
      width: "64px",
      mono: true,
      sortKey: "status",
      render: (r) => (
        <span className={r.failed ? "crit" : r.canceled ? "mute" : undefined}>
          {r.status ?? (r.canceled ? "canc." : r.outcome === "failed" ? "fail" : "–")}
        </span>
      ),
    },
    { key: "host", header: "Host", width: "200px", mono: true, sortKey: "host", title: (r) => r.url, render: (r) => r.host },
    { key: "path", header: "Path", mono: true, title: (r) => r.url, render: (r) => r.path },
    { key: "vendor", header: "Vendor", width: "140px", sortKey: "vendor", render: (r) => r.vendor ?? <span className="mute">–</span> },
    { key: "cat", header: "Cat", width: "100px", render: (r) => <span className="dim">{r.category ?? ""}</span> },
    { key: "type", header: "Type", width: "70px", sortKey: "type", render: (r) => <span className="dim">{r.resource_type}</span> },
    { key: "ms", header: "ms", width: "72px", align: "right", mono: true, sortKey: "ms", render: (r) => fmtMs(r.duration_ms) },
    { key: "size", header: "Size", width: "72px", align: "right", mono: true, sortKey: "size", render: (r) => fmtBytes(r.encoded_data_length) },
  ];

  return (
    <section className="panel requests" style={{ display: "flex", flexDirection: "column", minHeight: 0, flex: 1 }}>
      <div className="panel-head">
        <h2>Requests</h2>
        <span className="mono dim">{first ? `${fmtInt(rows.length)} of ${fmtInt(first.total)}` : ""}</span>
        <span className="spacer" />
        <span className="dim">Select a request to inspect its headers, timing and body.</span>
      </div>
      {list.isError ? (
        <ErrorState error={list.error} onRetry={() => void list.refetch()} />
      ) : (
        <Table
          label="Requests"
          columns={columns}
          rows={rows}
          rowKey={(r) => r.id}
          sort={sort}
          onSort={setSort}
          selectedKey={selected}
          onSelect={(r) => openRequest(r.id)}
          onActivate={(r) => openRequest(r.id)}
          rowClassName={(r) => (r.failed ? "failed" : undefined)}
          empty={list.isPending ? <EmptyState title="Loading…" /> : <EmptyState title="No requests match this filter." />}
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
  );
}
