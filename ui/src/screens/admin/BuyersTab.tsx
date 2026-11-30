// Buyers: DSPs recognised by their hosts in bid markup. A local entry replaces the shipped
// buyer of the same name (or adds one); an entry with no hosts hides a shipped buyer.

import { useState } from "react";
import { useBuyers, useSaveBuyers, type Buyer } from "../../api/admin";
import ErrorState from "../../components/ErrorState";
import type { OnSaved } from "./Admin";
import { errorText, splitList } from "./util";

export default function BuyersTab({ onSaved }: { onSaved: OnSaved }) {
  const buyers = useBuyers();
  const save = useSaveBuyers();
  const [name, setName] = useState("");
  const [hosts, setHosts] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (buyers.isError) return <ErrorState error={buyers.error} onRetry={() => void buyers.refetch()} />;
  const data = buyers.data;
  if (!data) return <div className="dim">Loading…</div>;
  const local = data.local;
  const localNames = new Set(local.map((b) => b.buyer));

  const put = (next: Buyer[], what: string) => {
    setError(null);
    save.mutate(next, {
      onSuccess: (r) => {
        setName("");
        setHosts("");
        onSaved(what, r);
      },
      onError: (e) => setError(errorText(e)),
    });
  };
  const upsert = (buyer: string, list: string[], what: string) =>
    put([...local.filter((b) => b.buyer !== buyer), { buyer, hosts: list }], what);

  return (
    <div className="admin-stack">
      <section className="panel">
        <div className="panel-head">
          <h2>Add or replace a buyer</h2>
        </div>
        <form
          className="panel-body admin-inline"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim()) upsert(name.trim(), splitList(hosts.toLowerCase()), `Buyer ${name.trim()}`);
          }}
        >
          <input className="admin-input" aria-label="Buyer name" placeholder="buyer (DSP) name" value={name} onChange={(e) => setName(e.target.value)} />
          <input
            className="admin-input wide mono"
            aria-label="Buyer hosts"
            placeholder="hosts, comma separated (empty hides a shipped buyer)"
            value={hosts}
            onChange={(e) => setHosts(e.target.value)}
          />
          <button type="submit" className="btn primary" disabled={!name.trim() || save.isPending}>
            Save
          </button>
          {error && <span className="crit">{error}</span>}
        </form>
      </section>
      <section className="panel admin-grow">
        <div className="panel-head">
          <h2>Buyers</h2>
        </div>
        <div className="table-wrap">
          <table className="table admin-table" aria-label="Buyers">
            <thead>
              <tr>
                <th style={{ width: "200px" }}>Buyer</th>
                <th>Hosts</th>
                <th style={{ width: "100px" }}>Origin</th>
                <th style={{ width: "160px" }} />
              </tr>
            </thead>
            <tbody>
              {local.map((b) => (
                <tr key={`local:${b.buyer}`}>
                  <td>{b.buyer}</td>
                  <td className="mono">{b.hosts.length ? b.hosts.join(", ") : <span className="warn">hidden (no hosts)</span>}</td>
                  <td className="ok">local</td>
                  <td className="right">
                    <button type="button" className="btn" onClick={() => put(local.filter((x) => x.buyer !== b.buyer), `Local buyer ${b.buyer} removed`)}>
                      Remove local
                    </button>
                  </td>
                </tr>
              ))}
              {data.packaged
                .filter((b) => !localNames.has(b.buyer))
                .map((b) => (
                  <tr key={`shipped:${b.buyer}`}>
                    <td>{b.buyer}</td>
                    <td className="mono">{b.hosts.join(", ")}</td>
                    <td className="dim">shipped</td>
                    <td className="right">
                      <button
                        type="button"
                        className="btn"
                        onClick={() => {
                          setName(b.buyer);
                          setHosts(b.hosts.join(", "));
                        }}
                      >
                        Edit
                      </button>
                      <button type="button" className="btn" onClick={() => upsert(b.buyer, [], `Buyer ${b.buyer} hidden`)}>
                        Hide
                      </button>
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
