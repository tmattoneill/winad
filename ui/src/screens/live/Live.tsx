// Live screen. Placeholder created by U0; owned by step U2 (see project/ui-phase-1.md).
// Read the scope with useScope (session, run, q); open a request with openRequest(row).

import EmptyState from "../../components/EmptyState";

export default function Live() {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Live</h2>
      </div>
      <EmptyState title="Coming in U2">
        This screen is built in step U2 of UI Phase I. Meanwhile the request list (debug) in
        the left bar shows the session's requests with the query bar applied.
      </EmptyState>
    </section>
  );
}
