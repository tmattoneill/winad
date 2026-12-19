// API keys: masked status only (the server never sends a value back). Set, replace or clear a
// key in secrets.env. Environment variables win over the file; the repo's .env.local is read
// last, and only from a source checkout.

import { useState } from "react";
import { useDeleteSecret, useSecrets, useSetSecret, type SecretStatus } from "../../api/admin";
import ErrorState from "../../components/ErrorState";
import { errorText } from "./util";

const SOURCE_TEXT: Record<string, string> = {
  env: "environment variable",
  file: "secrets.env",
  dev: ".env.local (dev checkout)",
};

function StatusCell({ s }: { s: SecretStatus }) {
  if (!s.set) return <span className="mute">not set</span>;
  return (
    <span>
      <span className="ok">●</span> set{s.last4 ? <span className="mono"> ••••{s.last4}</span> : null}{" "}
      <span className="dim">from {SOURCE_TEXT[s.source ?? ""] ?? s.source}</span>
      {s.source === "env" && s.in_file && <span className="dim"> (overrides secrets.env)</span>}
    </span>
  );
}

function KeyRow({ s, local }: { s: SecretStatus; local: boolean }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const save = useSetSecret();
  const clear = useDeleteSecret();
  const submit = () => {
    setError(null);
    save.mutate({ name: s.name, value }, { onSuccess: () => setValue(""), onError: (e) => setError(errorText(e)) });
  };
  // The value cannot be read back, so a cleared key is gone until it is pasted in again.
  const clearKey = () => {
    if (!window.confirm(`Clear ${s.name} from secrets.env?\n\nYieldScope cannot show it again. Paste the key in again to restore it.`)) return;
    setError(null);
    clear.mutate(s.name, { onError: (e) => setError(errorText(e)) });
  };
  return (
    <tr>
      <td>
        <div className="mono">{s.name}</div>
        {s.label && <div className="dim small">{s.label}</div>}
      </td>
      <td>
        <StatusCell s={s} />
      </td>
      <td>
        <form
          className="admin-inline"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <input
            type={s.secret ? "password" : "text"}
            className="admin-input"
            aria-label={`New value for ${s.name}`}
            placeholder={s.set ? "replace…" : "paste value…"}
            autoComplete="off"
            spellCheck={false}
            value={value}
            disabled={!local}
            onChange={(e) => setValue(e.target.value)}
          />
          <button type="submit" className="btn primary" disabled={!local || !value.trim() || save.isPending}>
            {s.set ? "Replace" : "Save"}
          </button>
          {s.in_file && (
            <button
              type="button"
              className="btn"
              disabled={!local || clear.isPending}
              onClick={clearKey}
            >
              Clear
            </button>
          )}
        </form>
        {error && <div className="crit small">{error}</div>}
      </td>
    </tr>
  );
}

export default function KeysTab() {
  const secrets = useSecrets();
  const [custom, setCustom] = useState("");
  const [extra, setExtra] = useState<string[]>([]);
  if (secrets.isError) return <ErrorState error={secrets.error} onRetry={() => void secrets.refetch()} />;
  const data = secrets.data;
  if (!data) return <div className="dim">Loading…</div>;
  const names = new Set(data.items.map((i) => i.name));
  const rows: SecretStatus[] = [
    ...data.items,
    ...extra
      .filter((n) => !names.has(n))
      .map((name) => ({ name, label: null, secret: true, set: false, source: null, last4: null, in_file: false })),
  ];
  const validCustom = /^[A-Z][A-Z0-9_]{0,63}$/.test(custom);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>API keys</h2>
      </div>
      <div className="panel-body admin-help dim">
        Stored in <span className="mono">{data.path}</span>: plain text, readable by your user only. An environment variable
        with the same name always wins over the file
        {data.dev_path ? (
          <>
            ; in this source checkout <span className="mono">{data.dev_path}</span> is read last
            {data.dev_exists ? "" : " (not present)"}
          </>
        ) : null}
        . Values are never shown again, only the last four characters of long ones.
        {!data.local_client && (
          <div className="warn">Keys can only be changed from this machine (open the UI on 127.0.0.1).</div>
        )}
      </div>
      <div className="table-wrap">
        <table className="table admin-table">
          <colgroup>
            <col style={{ width: "260px" }} />
            <col style={{ width: "40%" }} />
            <col />
          </colgroup>
          <thead>
            <tr>
              <th>Name</th>
              <th>Status</th>
              <th>Set</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => (
              <KeyRow key={s.name} s={s} local={data.local_client} />
            ))}
          </tbody>
        </table>
      </div>
      <form
        className="panel-body admin-inline"
        onSubmit={(e) => {
          e.preventDefault();
          if (validCustom) setExtra((x) => [...x, custom]);
          setCustom("");
        }}
      >
        <input
          className="admin-input mono"
          aria-label="Another key name"
          placeholder="ANOTHER_KEY_NAME"
          value={custom}
          onChange={(e) => setCustom(e.target.value.toUpperCase())}
        />
        <button type="submit" className="btn" disabled={!validCustom}>
          Add a key name
        </button>
        <span className="dim small">Enrichment sources name their key with key_env.</span>
      </form>
    </section>
  );
}
