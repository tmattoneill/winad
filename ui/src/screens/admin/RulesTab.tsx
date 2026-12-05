// Rules & hosts: local vendor rules (checked before the shipped ones, first match wins), the
// shipped rules with a per-vendor disable switch, and ignored hosts. Hosts the session sent
// bid requests or ad-page POSTs to without a rule are listed with "add a rule" for each.
// A rule form can be checked against test URLs before it is saved (dry run on the server).

import { useMemo, useState } from "react";
import {
  useIgnoreHosts,
  useRules,
  useSaveIgnoreHosts,
  useSaveRules,
  useUnmapped,
  type RuleDef,
  type RuleMatch,
  type RulesSave,
} from "../../api/admin";
import ErrorState from "../../components/ErrorState";
import { fmtInt } from "../../components/format";
import type { OnSaved } from "./Admin";
import { VENDOR_LIST_ID, VendorList } from "./BiddersTab";
import { errorText, joinList, splitList } from "./util";

const MATCH_FIELDS: { key: keyof RuleMatch; label: string; hint: string }[] = [
  { key: "host_suffix", label: "Host suffix", hint: "host is it or ends with .it (comma separated)" },
  { key: "host_contains", label: "Host contains", hint: "substring of the host" },
  { key: "path_contains", label: "Path contains", hint: "substring of the URL path" },
  { key: "path_regex", label: "Path regex", hint: "regular expression searched in the path" },
  { key: "query_contains", label: "Query contains", hint: "substring of the query string, e.g. pid=13310" },
];

export function matchText(m: RuleMatch): string {
  return MATCH_FIELDS.filter((f) => m[f.key] !== undefined)
    .map((f) => `${f.key}: ${joinList(m[f.key])}`)
    .join(" · ");
}

interface Draft {
  vendor: string;
  category: string;
  fields: Record<string, string>;
}

const EMPTY: Draft = { vendor: "", category: "ssp", fields: {} };

function draftRule(d: Draft): RuleDef {
  const match: RuleMatch = {};
  for (const f of MATCH_FIELDS) {
    const text = (d.fields[f.key] ?? "").trim();
    if (!text) continue;
    if (f.key === "path_regex") match.path_regex = text;
    else {
      const list = splitList(text);
      match[f.key] = list.length === 1 ? list[0] : list;
    }
  }
  return { vendor: d.vendor.trim(), category: d.category, match };
}

function UnmappedHosts({ session, onPick }: { session: number | null; onPick: (host: string) => void }) {
  const unmapped = useUnmapped(session);
  if (session === null || !unmapped.data) return null;
  const hosts = [
    ...unmapped.data.unknown_bidder_hosts.map((h) => ({ ...h, kind: "unknown bidder" })),
    ...unmapped.data.unclassified_post_hosts.map((h) => ({ ...h, kind: "unclassified POST" })),
  ];
  if (!hosts.length) return null;
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Hosts without a rule</h2>
        <span className="dim">session {session}</span>
      </div>
      <div className="table-wrap admin-short">
        <table className="table admin-table" aria-label="Hosts without a rule">
          <thead>
            <tr>
              <th>Host</th>
              <th style={{ width: "140px" }}>Seen as</th>
              <th className="right" style={{ width: "80px" }}>
                Requests
              </th>
              <th style={{ width: "120px" }} />
            </tr>
          </thead>
          <tbody>
            {hosts.map((h) => (
              <tr key={`${h.kind}:${h.host}`}>
                <td className="mono" title={h.example}>
                  {h.host}
                  {h.now_vendor && <span className="ok small"> now matches {h.now_vendor}</span>}
                </td>
                <td className="dim">{h.kind}</td>
                <td className="right mono">{fmtInt(h.requests)}</td>
                <td className="right">
                  <button type="button" className="btn" onClick={() => onPick(h.host)}>
                    Add a rule
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function IgnoreHosts({ onSaved }: { onSaved: OnSaved }) {
  const hosts = useIgnoreHosts();
  const save = useSaveIgnoreHosts();
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (!hosts.data) return null;
  const local = hosts.data.local;
  const put = (next: string[], what: string) => {
    setError(null);
    save.mutate(next, {
      onSuccess: (r) => {
        setText("");
        onSaved(what, r, { reanalyse: true });
      },
      onError: (e) => setError(errorText(e)),
    });
  };
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Ignored hosts</h2>
        <span className="dim">first-party traffic: never classified, left out of "unclassified"</span>
      </div>
      <div className="panel-body admin-chips">
        {hosts.data.packaged.map((h) => (
          <span key={h} className="chip" title="Shipped with WinAd">
            {h}
          </span>
        ))}
        {local.map((h) => (
          <span key={h} className="chip chip-accent">
            {h}
            <button type="button" className="chip-x" aria-label={`Stop ignoring ${h}`} onClick={() => put(local.filter((x) => x !== h), `${h} no longer ignored`)}>
              ×
            </button>
          </span>
        ))}
      </div>
      <form
        className="panel-body admin-inline"
        onSubmit={(e) => {
          e.preventDefault();
          const add = splitList(text.toLowerCase());
          if (add.length) put([...local, ...add], `Ignored ${add.join(", ")}`);
        }}
      >
        <input className="admin-input wide mono" aria-label="Hosts to ignore" placeholder="example.com" value={text} onChange={(e) => setText(e.target.value)} />
        <button type="submit" className="btn" disabled={!text.trim() || save.isPending}>
          Ignore
        </button>
        {error && <span className="crit">{error}</span>}
      </form>
    </section>
  );
}

export default function RulesTab({ session, onSaved }: { session: number | null; onSaved: OnSaved }) {
  const rules = useRules();
  const save = useSaveRules();
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [testUrl, setTestUrl] = useState("");
  const [check, setCheck] = useState<RulesSave | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  const packaged = useMemo(() => {
    const all = rules.data?.packaged ?? [];
    const f = filter.trim().toLowerCase();
    return f ? all.filter((r) => r.vendor.toLowerCase().includes(f) || matchText(r.match).toLowerCase().includes(f)) : all;
  }, [rules.data, filter]);

  if (rules.isError) return <ErrorState error={rules.error} onRetry={() => void rules.refetch()} />;
  const data = rules.data;
  if (!data) return <div className="dim">Loading…</div>;

  const put = (body: { rules?: RuleDef[]; disable?: string[] }, what: string) => {
    setError(null);
    save.mutate(body, {
      onSuccess: (r) => onSaved(what, r, { reanalyse: true }),
      onError: (e) => setError(errorText(e)),
    });
  };

  const rule = draftRule(draft);
  const ready = rule.vendor !== "" && Object.keys(rule.match).length > 0;
  const tests = splitList(testUrl);

  const runCheck = () => {
    setError(null);
    setCheck(null);
    save.mutate(
      { rules: [rule, ...data.local], dry_run: true, test_urls: tests },
      { onSuccess: (r) => setCheck(r), onError: (e) => setError(errorText(e)) },
    );
  };

  const addRule = () => {
    put({ rules: [rule, ...data.local] }, `Rule for ${rule.vendor}`);
    setDraft(EMPTY);
    setCheck(null);
  };

  const move = (i: number, delta: number) => {
    const next = [...data.local];
    const j = i + delta;
    const a = next[i];
    const b = next[j];
    if (a === undefined || b === undefined) return;
    next[i] = b;
    next[j] = a;
    put({ rules: next }, "Rule order");
  };

  const disabled = new Set(data.disable);
  const toggle = (vendor: string) =>
    put(
      { disable: disabled.has(vendor) ? data.disable.filter((v) => v !== vendor) : [...data.disable, vendor] },
      disabled.has(vendor) ? `Shipped rules for ${vendor} enabled` : `Shipped rules for ${vendor} disabled`,
    );

  return (
    <div className="admin-stack">
      <VendorList vendors={data.vendors} />
      <UnmappedHosts session={session} onPick={(host) => setDraft({ ...draft, fields: { ...draft.fields, host_suffix: host } })} />
      <section className="panel">
        <div className="panel-head">
          <h2>New local rule</h2>
          <span className="dim">checked before the shipped rules; first match wins</span>
        </div>
        <form
          className="panel-body admin-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (ready) addRule();
          }}
        >
          <label>
            <span>Vendor</span>
            <input className="admin-input" list={VENDOR_LIST_ID} value={draft.vendor} onChange={(e) => setDraft({ ...draft, vendor: e.target.value })} />
          </label>
          <label>
            <span>Category</span>
            <select className="admin-input" value={draft.category} onChange={(e) => setDraft({ ...draft, category: e.target.value })}>
              {data.categories.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
          {MATCH_FIELDS.map((f) => (
            <label key={f.key} title={f.hint}>
              <span>{f.label}</span>
              <input
                className="admin-input mono"
                placeholder={f.hint}
                value={draft.fields[f.key] ?? ""}
                onChange={(e) => setDraft({ ...draft, fields: { ...draft.fields, [f.key]: e.target.value } })}
              />
            </label>
          ))}
          <label>
            <span>Test URLs</span>
            <input className="admin-input mono" placeholder="https://… (optional, space separated)" value={testUrl} onChange={(e) => setTestUrl(e.target.value)} />
          </label>
          <div className="admin-inline">
            <button type="button" className="btn" disabled={!ready || save.isPending} onClick={runCheck}>
              Check
            </button>
            <button type="submit" className="btn primary" disabled={!ready || save.isPending}>
              Add rule
            </button>
            {error && <span className="crit">{error}</span>}
            {check && !error && <span className="ok">Valid: {fmtInt(check.rules)} rules in effect.</span>}
          </div>
          {check && check.tests.length > 0 && (
            <ul className="admin-tests mono">
              {check.tests.map((t) => (
                <li key={t.url}>
                  {t.url} → {t.vendor ? <span className="ok">{t.vendor} ({t.category})</span> : <span className="warn">no rule</span>}
                </li>
              ))}
            </ul>
          )}
        </form>
      </section>
      <section className="panel">
        <div className="panel-head">
          <h2>Local rules</h2>
          <span className="dim">{fmtInt(data.local.length)}</span>
        </div>
        {data.local.length === 0 ? (
          <div className="panel-body dim">None yet. Rules added here go to rules.local.yaml in the data folder.</div>
        ) : (
          <div className="table-wrap">
            <table className="table admin-table" aria-label="Local rules">
              <thead>
                <tr>
                  <th style={{ width: "180px" }}>Vendor</th>
                  <th style={{ width: "110px" }}>Category</th>
                  <th>Match</th>
                  <th style={{ width: "170px" }} />
                </tr>
              </thead>
              <tbody>
                {data.local.map((r, i) => (
                  <tr key={`${i}:${r.vendor}:${matchText(r.match)}`}>
                    <td>{r.vendor}</td>
                    <td className="dim">{r.category}</td>
                    <td className="mono" title={matchText(r.match)}>
                      {matchText(r.match)}
                    </td>
                    <td className="right">
                      <button type="button" className="btn" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}>
                        ↑
                      </button>
                      <button type="button" className="btn" aria-label="Move down" disabled={i === data.local.length - 1} onClick={() => move(i, 1)}>
                        ↓
                      </button>
                      <button type="button" className="btn" onClick={() => put({ rules: data.local.filter((_, j) => j !== i) }, `Rule for ${r.vendor} removed`)}>
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <IgnoreHosts onSaved={onSaved} />
      <section className="panel admin-grow">
        <div className="panel-head">
          <h2>Shipped rules</h2>
          <span className="dim">
            {fmtInt(data.packaged.length)}
            {data.mode === "override" ? " (from your full rules.yaml override)" : ""}
            {data.disable.length ? ` · ${data.disable.length} vendors disabled` : ""}
          </span>
          <span className="spacer" />
          <input className="admin-input" aria-label="Filter shipped rules" placeholder="filter…" value={filter} onChange={(e) => setFilter(e.target.value)} />
        </div>
        <div className="table-wrap">
          <table className="table admin-table" aria-label="Shipped rules">
            <thead>
              <tr>
                <th style={{ width: "40px" }} className="right">
                  #
                </th>
                <th style={{ width: "180px" }}>Vendor</th>
                <th style={{ width: "110px" }}>Category</th>
                <th>Match</th>
                <th style={{ width: "110px" }} />
              </tr>
            </thead>
            <tbody>
              {packaged.map((r) => (
                <tr key={r.index} className={r.disabled ? "admin-disabled" : undefined}>
                  <td className="right mono dim">{r.index + 1}</td>
                  <td>{r.vendor}</td>
                  <td className="dim">{r.category}</td>
                  <td className="mono" title={matchText(r.match)}>
                    {matchText(r.match)}
                  </td>
                  <td className="right">
                    <button type="button" className="btn" onClick={() => toggle(r.vendor)} title={`Applies to every shipped rule for ${r.vendor}`}>
                      {r.disabled ? "Enable" : "Disable"}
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
