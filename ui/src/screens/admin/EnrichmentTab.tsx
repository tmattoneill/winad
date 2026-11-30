// Enrichment & mappings: the sources in enrichment.yaml (keys are named with key_env and set
// under API keys, never written here) and each wrapper source's mapping file: its bidder
// values, channels, suffixes, ignored values, ad units and media types -> what WinAd sees.
// Coverage comes from the latest snapshot `winad enrich` fetched; the UI never fetches.

import { useState } from "react";
import {
  useCoverage,
  useEnrichment,
  useMapping,
  useSaveMapping,
  useSaveSource,
  type EnrichSource,
  type MappingSection,
  type MappingSections,
} from "../../api/admin";
import ErrorState from "../../components/ErrorState";
import { fmtPct } from "../../components/format";
import { errorText } from "./util";

const SECTIONS: { key: MappingSection; label: string; valueHint: string }[] = [
  { key: "bidder.map", label: "Bidder → vendor", valueHint: "WinAd vendor" },
  { key: "bidder.channels", label: "Channels (not Prebid bidders)", valueHint: "label" },
  { key: "bidder.suffixes", label: "Suffixes", valueHint: "path (server)" },
  { key: "bidder.ignore", label: "Ignored values", valueHint: "" },
  { key: "ad_unit.map", label: "Ad unit → observed path", valueHint: "observed path or glob" },
  { key: "media_type.map", label: "Media type", valueHint: "WinAd media type" },
];

const PLAIN_OPTION = /^[a-z_][a-z0-9_]*$/;

function optionsText(options: Record<string, unknown>): string {
  return Object.entries(options)
    .filter(([k]) => k !== "key_env")
    .map(([k, v]) => `${k}: ${String(v)}`)
    .join("\n");
}

function parseOptions(text: string): Record<string, string> | string {
  const out: Record<string, string> = {};
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const i = line.indexOf(":");
    const key = (i < 0 ? line : line.slice(0, i)).trim();
    if (!PLAIN_OPTION.test(key)) return `"${key}" is not a setting name (lower case, digits, _).`;
    out[key] = i < 0 ? "" : line.slice(i + 1).trim();
  }
  return out;
}

function entries(m: MappingSections, section: MappingSection): [string, string | null][] {
  if (section === "bidder.ignore") return m.bidder.ignore.map((v) => [v, null]);
  const [group, field] = section.split(".") as [keyof MappingSections, string];
  const table = (m[group] as Record<string, Record<string, string | null>>)[field] ?? {};
  return Object.entries(table);
}

function SourceForm({ source, types, onDone }: { source: EnrichSource | null; types: string[]; onDone: () => void }) {
  const save = useSaveSource();
  const [name, setName] = useState(source?.name ?? "");
  const [type, setType] = useState(source?.type ?? types.find((t) => t !== "ads_txt") ?? "file");
  const [keyEnv, setKeyEnv] = useState(source?.key_env ?? "");
  const [options, setOptions] = useState(optionsText(source?.options ?? {}));
  const [error, setError] = useState<string | null>(null);
  const submit = () => {
    const parsed = parseOptions(options);
    if (typeof parsed === "string") {
      setError(parsed);
      return;
    }
    setError(null);
    save.mutate(
      { name: name.trim(), settings: { ...parsed, type, key_env: keyEnv.trim() || null } },
      { onSuccess: onDone, onError: (e) => setError(errorText(e)) },
    );
  };
  return (
    <form
      className="panel-body admin-form"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <label>
        <span>Name</span>
        <input className="admin-input mono" value={name} disabled={source !== null} onChange={(e) => setName(e.target.value)} />
      </label>
      <label>
        <span>Type</span>
        <select className="admin-input" value={type} onChange={(e) => setType(e.target.value)}>
          {[...new Set([...types, type])].map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
      </label>
      <label title="The name the key is stored under (set its value under API keys)">
        <span>key_env</span>
        <input className="admin-input mono" placeholder="e.g. SINCERA_API_KEY" value={keyEnv} onChange={(e) => setKeyEnv(e.target.value.toUpperCase())} />
      </label>
      <label>
        <span>Settings</span>
        <textarea
          className="admin-input mono"
          rows={4}
          placeholder={"path: baselines/wrapper.csv\nwindow: 7d"}
          value={options}
          onChange={(e) => setOptions(e.target.value)}
        />
      </label>
      <div className="admin-inline">
        <button type="submit" className="btn primary" disabled={!name.trim() || save.isPending}>
          Save source
        </button>
        <button type="button" className="btn" onClick={onDone}>
          Cancel
        </button>
        {error && <span className="crit">{error}</span>}
      </div>
    </form>
  );
}

function MappingEditor({ source, session }: { source: string; session: number | null }) {
  const mapping = useMapping(source);
  const coverage = useCoverage(source, session);
  const save = useSaveMapping(source);
  const [section, setSection] = useState<MappingSection>("bidder.map");
  const [key, setKey] = useState("");
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (mapping.isError) return <ErrorState error={mapping.error} />;
  const data = mapping.data;
  if (!data) return <div className="panel-body dim">Loading…</div>;
  const put = (vars: { section: MappingSection; key: string; value: string | boolean | null; remove?: boolean }) => {
    setError(null);
    save.mutate(vars, {
      onSuccess: () => {
        setKey("");
        setValue("");
      },
      onError: (e) => setError(errorText(e)),
    });
  };
  const valueHint = SECTIONS.find((s) => s.key === section)?.valueHint ?? "";
  const cov = coverage.data;
  return (
    <>
      <div className="panel-body dim">
        Mapping file <span className="mono">{data.path}</span>
        {data.exists ? "" : " (created on the first save)"}
      </div>
      <form
        className="panel-body admin-inline"
        onSubmit={(e) => {
          e.preventDefault();
          if (!key.trim()) return;
          put({ section, key: key.trim(), value: section === "bidder.ignore" ? true : value.trim() || null });
        }}
      >
        <select className="admin-input" aria-label="Mapping section" value={section} onChange={(e) => setSection(e.target.value as MappingSection)}>
          {SECTIONS.map((s) => (
            <option key={s.key} value={s.key}>
              {s.label}
            </option>
          ))}
        </select>
        <input className="admin-input mono" aria-label="External value" placeholder="external value" value={key} onChange={(e) => setKey(e.target.value)} />
        {section !== "bidder.ignore" && (
          <input
            className="admin-input"
            aria-label="Maps to"
            list={section === "bidder.map" ? "admin-vendors" : undefined}
            placeholder={valueHint}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        )}
        <button type="submit" className="btn primary" disabled={!key.trim() || save.isPending}>
          {section === "bidder.ignore" ? "Ignore" : "Save"}
        </button>
        {error && <span className="crit">{error}</span>}
      </form>
      <div className="admin-sections">
        {SECTIONS.map((s) => {
          const rows = entries(data.mapping, s.key);
          if (!rows.length) return null;
          return (
            <div key={s.key} className="admin-section">
              <div className="caps dim small">{s.label}</div>
              <table className="table admin-table">
                <tbody>
                  {rows.map(([k, v]) => (
                    <tr key={k}>
                      <td className="mono">{k}</td>
                      {s.key !== "bidder.ignore" && <td>{v ?? <span className="warn">to fill in</span>}</td>}
                      <td className="right" style={{ width: "90px" }}>
                        <button
                          type="button"
                          className="btn"
                          onClick={() => put({ section: s.key, key: k, value: s.key === "bidder.ignore" ? false : null, remove: true })}
                        >
                          Remove
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        })}
      </div>
      <div className="panel-body">
        <div className="caps dim small">Coverage</div>
        {!cov ? (
          <span className="dim">Loading…</span>
        ) : !cov.available ? (
          <span className="dim">{cov.message}</span>
        ) : (
          <div>
            <div>
              {cov.coverage.share === null ? "No bidder values in the snapshot." : `${fmtPct(cov.coverage.share * 100, 1)} of bidder impressions resolve to a WinAd vendor.`}
            </div>
            {cov.unmapped.length > 0 && (
              <div className="warn">
                Unmapped:{" "}
                {cov.unmapped.map((u) => (
                  <button key={u} type="button" className="admin-link mono" onClick={() => setKey(u)}>
                    {u}
                  </button>
                ))}
              </div>
            )}
            {cov.session_vendors_missing && cov.session_vendors_missing.length > 0 && (
              <div className="dim">
                Seen in session {cov.session_id} with no counterpart: {cov.session_vendors_missing.join(", ")}
              </div>
            )}
          </div>
        )}
      </div>
    </>
  );
}

export default function EnrichmentTab({ session }: { session: number | null }) {
  const enrichment = useEnrichment();
  const save = useSaveSource();
  const [editing, setEditing] = useState<EnrichSource | "new" | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  if (enrichment.isError) return <ErrorState error={enrichment.error} onRetry={() => void enrichment.refetch()} />;
  const data = enrichment.data;
  if (!data) return <div className="dim">Loading…</div>;
  const wrappers = data.sources.filter((s) => s.type !== "ads_txt");
  const current = selected ?? wrappers[0]?.name ?? null;
  return (
    <div className="admin-stack">
      <section className="panel">
        <div className="panel-head">
          <h2>Enrichment sources</h2>
          <span className="dim mono">{data.path}</span>
          <span className="spacer" />
          <button type="button" className="btn" onClick={() => setEditing("new")}>
            Add source
          </button>
        </div>
        <div className="panel-body admin-help dim">
          Optional outside context, used only by <span className="mono">winad enrich</span> (nothing is fetched during capture
          or from this page). Keys are named by <span className="mono">key_env</span> and stored under API keys.
          {data.error && <div className="crit">{data.error}</div>}
        </div>
        {editing !== null && (
          <SourceForm key={editing === "new" ? "new" : editing.name} source={editing === "new" ? null : editing} types={data.types} onDone={() => setEditing(null)} />
        )}
        <div className="table-wrap">
          <table className="table admin-table" aria-label="Enrichment sources">
            <thead>
              <tr>
                <th style={{ width: "160px" }}>Source</th>
                <th style={{ width: "160px" }}>Type</th>
                <th>Key</th>
                <th style={{ width: "220px" }} />
              </tr>
            </thead>
            <tbody>
              {data.sources.map((s) => (
                <tr key={s.name} className={s.name === current ? "selected" : undefined}>
                  <td className="mono">{s.name}</td>
                  <td className="dim">
                    {s.type}
                    {!s.configured && " (always on)"}
                    {!s.enabled && <span className="warn"> disabled</span>}
                  </td>
                  <td>
                    {s.key_env ? (
                      <span>
                        <span className="mono">{s.key_env}</span>{" "}
                        {s.key_set ? <span className="ok">set</span> : <span className="warn">not set</span>}
                      </span>
                    ) : (
                      <span className="mute">none</span>
                    )}
                  </td>
                  <td className="right">
                    {s.type !== "ads_txt" && (
                      <button type="button" className="btn" onClick={() => setSelected(s.name)}>
                        Mapping
                      </button>
                    )}
                    {s.configured && (
                      <>
                        <button type="button" className="btn" onClick={() => setEditing(s)}>
                          Edit
                        </button>
                        <button type="button" className="btn" disabled={save.isPending} onClick={() => save.mutate({ name: s.name, settings: null })}>
                          Remove
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      {current && (
        <section className="panel">
          <div className="panel-head">
            <h2>Mapping: {current}</h2>
          </div>
          <MappingEditor key={current} source={current} session={session} />
        </section>
      )}
    </div>
  );
}
