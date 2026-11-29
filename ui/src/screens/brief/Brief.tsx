// Brief screen. Placeholder created by U0; owned by step U1 (see project/ui-phase-1.md).
// Read the scope with useScope (session, run, q); open a request with openRequest(row).

import EmptyState from "../../components/EmptyState";

export default function Brief() {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Brief</h2>
      </div>
      <EmptyState title="Coming in U1">
        This screen is built in step U1 of UI Phase I. Meanwhile the request list (debug) in
        the left bar shows the session's requests with the query bar applied.
      </EmptyState>
    </section>
  );
}
