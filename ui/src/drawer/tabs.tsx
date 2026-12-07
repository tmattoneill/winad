// The drawer's tab bodies. Everything captured renders as React text (escaped), never as
// markup; images come only from /api/blobs.

import { useState, type ReactNode } from "react";
import { blobUrl } from "../api/client";
import type { Body, HeaderSet, RequestDetail } from "../api/core";
import Chip from "../components/Chip";
import { fmtBytes, fmtClock, fmtMs } from "../components/format";
import { openRequest } from "../app/store";
import { bodyView, prettyAny } from "./body";
import { timingPhases } from "./timing";

function KV({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="kv">
      {rows.map(([k, v]) => (
        <div key={k} className="kv-row">
          <dt>{k}</dt>
          <dd>{v ?? <span className="mute">–</span>}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The values of one header. A header sent several times (Set-Cookie) arrives as one string
 * with the values joined by a newline, which HTML would fold into one line. Split on that
 * newline only; the values themselves are not touched. */
export function headerLines(value: unknown): string[] {
  return String(value).split("\n");
}

function HeaderTable({ title, set }: { title: string; set: HeaderSet | undefined }) {
  const entries = Object.entries(set?.headers ?? {}).map(([name, value]) => [name, headerLines(value)] as const);
  const lineCount = entries.reduce((total, [, lines]) => total + lines.length, 0);
  return (
    <section className="drawer-section">
      <h3>
        {title} <span className="mute">{lineCount}</span>
      </h3>
      {entries.length === 0 ? (
        <div className="mute">None captured.</div>
      ) : (
        <dl className="kv headers">
          {entries.map(([name, lines]) => (
            <div key={name} className="kv-row">
              <dt>{name}</dt>
              <dd>
                {lines.map((line, i) => (
                  <div key={i} className="header-line">
                    {line}
                  </div>
                ))}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

export function HeadersTab({ d }: { d: RequestDetail }) {
  const [raw, setRaw] = useState(false);
  const r = d.request;
  const pick = (dir: "request" | "response") => {
    const h = d.headers[dir];
    return raw ? (h.raw ?? h.main) : (h.main ?? h.raw);
  };
  return (
    <>
      <section className="drawer-section">
        <h3>General</h3>
        <KV
          rows={[
            ["URL", <span className="mono wrap">{r.url}</span>],
            ["Method", r.method],
            ["Status", r.status !== null ? `${r.status} ${r.status_text ?? ""}` : (r.error_text ?? r.outcome)],
            ["Vendor", r.vendor ? `${r.vendor} (${r.category ?? "?"})` : null],
            ["Type", `${r.resource_type ?? "?"}${r.kind !== "http" ? ` / ${r.kind}` : ""}`],
            ["Remote", r.remote_ip ? `${r.remote_ip}:${r.remote_port ?? ""}` : null],
            ["Protocol", r.protocol],
            ["Target", d.target ? `${d.target.type ?? "?"} ${d.target.url ?? ""}` : null],
            ["Document", r.document_url ? <span className="mono wrap">{r.document_url}</span> : null],
            ["Ad context", r.ad_context ? "yes" : "no"],
            ["Blocked", r.blocked_reason],
            ["CORS", r.cors_error ? prettyAny(r.cors_error) : null],
          ]}
        />
      </section>
      <div className="drawer-toolbar">
        <label className="dim">
          <input type="checkbox" checked={raw} onChange={(e) => setRaw(e.target.checked)} /> raw (as sent on the wire)
        </label>
      </div>
      <HeaderTable title="Request headers" set={pick("request")} />
      <HeaderTable title="Response headers" set={pick("response")} />
    </>
  );
}

export function BodyBlock({ body, label }: { body: Body | null; label: string }) {
  const view = bodyView(body);
  const notes: string[] = [];
  if (body?.truncated) notes.push("cut short at capture");
  if (body?.clipped) notes.push("clipped for display");
  return (
    <section className="drawer-section">
      <h3>
        {label}{" "}
        <span className="mute">
          {body?.mime_type ?? ""} {body?.size !== null && body?.size !== undefined ? fmtBytes(body.size) : ""}
        </span>
        {notes.map((n) => (
          <Chip key={n} tone="warn">
            {n}
          </Chip>
        ))}
      </h3>
      {view.kind === "json" && <pre className="code">{view.text}</pre>}
      {view.kind === "text" && (
        <>
          {(view.language === "html" || view.language === "xml") && (
            <div className="mute small">Shown as text. Markup is never rendered (it would fire tracking).</div>
          )}
          <pre className="code">{view.text}</pre>
        </>
      )}
      {view.kind === "image" && (
        <>
          <img className="body-image" src={blobUrl(view.sha256)} alt={`${view.mime} body`} referrerPolicy="no-referrer" />
          {view.text !== undefined && <pre className="code">{view.text}</pre>}
        </>
      )}
      {(view.kind === "binary" || view.kind === "empty") && <div className="mute">{view.note}</div>}
    </section>
  );
}

export function PayloadTab({ d }: { d: RequestDetail }) {
  const r = d.request;
  let query: [string, string][];
  try {
    query = [...new URL(r.url).searchParams.entries()];
  } catch {
    query = [];
  }
  return (
    <>
      {query.length > 0 && (
        <section className="drawer-section">
          <h3>
            Query string <span className="mute">{query.length}</span>
          </h3>
          <dl className="kv headers">
            {query.map(([k, v], i) => (
              <div key={`${k}-${i}`} className="kv-row">
                <dt>{k}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
      {r.has_post_data || d.bodies.request ? (
        <BodyBlock body={d.bodies.request} label="Request body" />
      ) : (
        query.length === 0 && <div className="mute drawer-section">No payload.</div>
      )}
    </>
  );
}

export function ResponseTab({ d }: { d: RequestDetail }) {
  return <BodyBlock body={d.bodies.response} label="Response body" />;
}

export function ParsedTab({ d }: { d: RequestDetail }) {
  if (!d.parsed.length) return <div className="mute drawer-section">No parser output for this request.</div>;
  return (
    <>
      {d.parsed.map((p) => (
        <section key={p.parser} className="drawer-section">
          <h3>
            {p.parser} <span className="mute">v{p.version}</span>
          </h3>
          <pre className="code">{prettyAny(p.data)}</pre>
        </section>
      ))}
    </>
  );
}

export function TimingTab({ d }: { d: RequestDetail }) {
  const r = d.request;
  const phases = timingPhases(r.timing, r.duration_ms);
  const total = Math.max(r.duration_ms ?? 0, ...phases.map((p) => p.start + p.ms), 1);
  return (
    <>
      <section className="drawer-section">
        <KV
          rows={[
            ["Started", r.wall_time ? fmtClock(r.wall_time) : null],
            ["Duration", fmtMs(r.duration_ms)],
            ["Transferred", fmtBytes(r.encoded_data_length)],
            ["Resource size", fmtBytes(r.data_length)],
            ["Cache", r.from_disk_cache ? "disk" : r.from_memory_cache ? "memory" : "no"],
            ["Outcome", `${r.outcome ?? "?"}${r.canceled ? " (cancelled by the page)" : ""}`],
          ]}
        />
      </section>
      <section className="drawer-section">
        <h3>Phases</h3>
        {phases.length === 0 ? (
          <div className="mute">No timing captured (cached, failed early or a WebSocket).</div>
        ) : (
          <div className="phases">
            {phases.map((p) => (
              <div key={p.name} className="phase">
                <span className="phase-name">{p.name}</span>
                <span className="phase-bar">
                  <span
                    className="phase-fill"
                    style={{ left: `${(100 * p.start) / total}%`, width: `${Math.max(0.5, (100 * p.ms) / total)}%` }}
                  />
                </span>
                <span className="num">{fmtMs(p.ms)}</span>
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  );
}

export function RelatedTab({ d }: { d: RequestDetail }) {
  return (
    <>
      <section className="drawer-section">
        <h3>
          Redirect chain <span className="mute">{d.redirects.length || "none"}</span>
        </h3>
        {d.redirects.map((h) => (
          <button
            key={h.id}
            type="button"
            className={`hop${h.id === d.request.id ? " current" : ""}`}
            onClick={() => openRequest(h.id)}
          >
            <span className="mono">{h.hop}</span>
            <span className="mono">{h.status ?? "–"}</span>
            <span className="mono wrap">{h.url}</span>
          </button>
        ))}
      </section>
      <section className="drawer-section">
        <h3>
          Console <span className="mute">{d.console.length || "none"}</span>
        </h3>
        {d.console.map((c) => (
          <div key={c.id} className="console-line">
            <span className={c.level === "error" ? "crit" : c.level === "warning" ? "warn" : "dim"}>
              {(c.level ?? c.kind).toUpperCase()}
            </span>{" "}
            <span className="mono wrap">{c.text}</span>
          </div>
        ))}
      </section>
      <section className="drawer-section">
        <h3>Initiator</h3>
        {d.request.initiator ? <pre className="code">{prettyAny(d.request.initiator)}</pre> : <div className="mute">Unknown.</div>}
      </section>
      {d.websocket_frames !== null && (
        <section className="drawer-section">
          <h3>WebSocket</h3>
          <div>{d.websocket_frames} frames stored.</div>
        </section>
      )}
    </>
  );
}
