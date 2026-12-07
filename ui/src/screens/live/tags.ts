// Event tail lines: one per request completion, hook event or console error, tagged in path
// order (spec 5.2): REQ, BID, NOBID, TMO, WIN, GAM, RND, VIEW, VAST, SYNC, ERR. A few hook
// events the spec does not name get AUC (auction start/end), EMPTY (a GPT slot with no ad), HOOK
// (a hook event the capture could not keep) or EVT.

import type { TailEvent } from "../../api/live";
import { fmtBytes } from "../../components/format";

export type Tag =
  | "REQ"
  | "BID"
  | "NOBID"
  | "TMO"
  | "WIN"
  | "GAM"
  | "RND"
  | "VIEW"
  | "VAST"
  | "SYNC"
  | "ERR"
  | "AUC"
  | "EMPTY"
  | "HOOK"
  | "EVT";

export interface TailLine {
  key: string;
  t: number | null;
  tag: Tag;
  who: string;
  where: string;
  cpm: number | null;
  currency: string | null;
  ms: number | null;
  detail: string;
  row: number | null; // stored request row (opens the drawer), when known
  vendor: string | null;
  bidder: string | null;
  /** Kept by "errors only": failures, and a hook event the capture dropped (data was lost). */
  error: boolean;
  /** Set when the capture cut this hook event's payload to fit its size limit. */
  cut: string | null;
}

/** What the capture adds to a hook event it could not store whole (capture/adevents.py): the stub
 * of a payload it dropped (`reason`, `bytes`, and the `lib` and `type` it could read), or the
 * mark of one it cut (`original_bytes`, `limit_bytes`, `fields`). The page can send any
 * payload, so both are `unknown` and checked before use. */
export interface HookNotes {
  dropped?: unknown;
  truncated?: unknown;
}

export type NotedEvent = TailEvent & HookNotes;

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** "hook event dropped: oversized, 5.2 MB (prebid auctionEnd)": why, how big, and what it was. */
function droppedDetail(dropped: unknown): string {
  const d = record(dropped);
  const why = [typeof d?.reason === "string" ? d.reason : null, finite(d?.bytes) ? fmtBytes(d.bytes) : null].filter(Boolean).join(", ");
  const what = [d?.lib, d?.type].filter((v): v is string => typeof v === "string" && v !== "").join(" ");
  return `hook event dropped${why ? `: ${why}` : ""}${what ? ` (${what})` : ""}`;
}

/** "payload cut to fit: 128.0 KB to 64.0 KB (data.targeting)", or null when the event is whole. */
function cutNote(truncated: unknown): string | null {
  const t = record(truncated);
  if (t === null) return null;
  let text = "payload cut to fit";
  if (finite(t.original_bytes) && finite(t.limit_bytes)) text += `: ${fmtBytes(t.original_bytes)} to ${fmtBytes(t.limit_bytes)}`;
  else if (finite(t.original_bytes)) text += `: was ${fmtBytes(t.original_bytes)}`;
  const fields = Array.isArray(t.fields) ? t.fields.filter((f): f is string => typeof f === "string") : [];
  if (fields.length) text += ` (${fields.join(", ")})`;
  return text;
}

function pathOf(url: string): string {
  try {
    const u = new URL(url);
    return `${u.pathname}${u.search}`;
  } catch {
    return url;
  }
}

function short(text: string, max = 140): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

const AD_EVENT_TAGS: Record<string, Tag> = {
  bidResponse: "BID",
  noBid: "NOBID",
  bidTimeout: "TMO",
  bidWon: "WIN",
  adRenderSucceeded: "RND",
  adRenderFailed: "ERR",
  impressionViewable: "VIEW",
  bidRequested: "REQ",
  bidRejected: "ERR",
  hookError: "ERR",
  auctionInit: "AUC",
  auctionEnd: "AUC",
};

export function tagFor(e: TailEvent): Tag {
  if (e.kind === "console") return "ERR";
  if (e.kind === "request") {
    if (e.failed) return "ERR";
    if (e.category === "identity") return "SYNC";
    if (e.category === "video" || /vast|vmap/i.test(e.url)) return "VAST";
    if (/\/gampad\/ads/.test(e.url)) return "GAM";
    return "REQ";
  }
  if (e.library === "winad" && e.type === "hookDropped") return "HOOK";
  if (e.library === "gpt" && e.type === "slotRenderEnded") return e.status === "empty" ? "EMPTY" : "RND";
  return AD_EVENT_TAGS[e.type] ?? "EVT";
}

/** Tail line for an event. `seq` keeps keys unique for events without a stored row. */
export function lineFor(e: NotedEvent, seq: number): TailLine {
  const tag = tagFor(e);
  const base = {
    key: `${e.kind}:${e.row ?? `n${seq}`}`,
    t: e.t,
    tag,
    row: null as number | null,
    cpm: null as number | null,
    currency: null as string | null,
    ms: null as number | null,
    vendor: null as string | null,
    bidder: null as string | null,
    error: tag === "ERR" || tag === "HOOK",
    cut: null as string | null,
  };
  if (e.kind === "console") {
    return {
      ...base,
      who: e.url ? hostOf(e.url) : (e.source ?? "console"),
      where: "console",
      detail: short(e.text.split("\n")[0] ?? ""),
    };
  }
  if (e.kind === "request") {
    const status = e.status ?? e.outcome ?? "";
    const detail = e.failed
      ? `${e.error ?? "failed"}${e.status ? ` ${e.status}` : ""}  ${pathOf(e.url)}`
      : `${status} ${e.method ?? ""} ${pathOf(e.url)}`;
    return {
      ...base,
      row: e.row,
      who: e.vendor ?? e.host ?? "(ad page)",
      where: e.ad_context ? "ad page" : (e.category ?? ""),
      ms: e.ms,
      vendor: e.vendor,
      detail: short(detail.trim()),
    };
  }
  const s2s = e.source === "s2s" || (e.bidder ?? "").endsWith("_s2s");
  let detail: string;
  switch (e.type) {
    case "bidResponse":
      detail = [e.size, e.media_type && e.media_type !== "banner" ? e.media_type : null, s2s ? "s2s" : null]
        .filter(Boolean)
        .join(", ");
      break;
    case "noBid":
      detail = s2s ? "Prebid Server seat, no bid" : "no bid";
      break;
    case "bidTimeout":
      detail = "timed out";
      break;
    case "bidWon":
      detail = `Prebid win${e.ad_id ? `, ad ${e.ad_id}` : ""}`;
      break;
    case "bidRequested":
      detail = `asked for ${e.slots ?? 1} bid${(e.slots ?? 1) === 1 ? "" : "s"}${e.timeout ? `, timeout ${e.timeout} ms` : ""}`;
      break;
    case "slotRenderEnded":
      detail = e.status === "empty" ? "empty slot" : `rendered${e.size ? ` ${e.size}` : ""}`;
      break;
    case "adRenderSucceeded":
      detail = "Prebid creative rendered";
      break;
    case "adRenderFailed":
      detail = `render failed${e.status ? `: ${e.status}` : ""}`;
      break;
    case "impressionViewable":
      detail = "impression viewable";
      break;
    case "auctionInit":
      detail = "auction started";
      break;
    case "auctionEnd":
      detail = "auction ended";
      break;
    case "hookDropped":
      detail = droppedDetail(e.dropped);
      break;
    default:
      detail = e.status ?? "";
  }
  if (e.backfill) detail = `${detail} (earlier)`.trim();
  return {
    ...base,
    who: e.bidder ?? e.library,
    where: e.ad_unit ?? "",
    cpm: e.cpm,
    currency: e.currency,
    ms: e.ttr,
    vendor: e.vendor,
    bidder: e.bidder,
    detail: short(detail),
    cut: cutNote(e.truncated),
  };
}

function hostOf(url: string): string {
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}

export const TAG_TONE: Record<Tag, "ok" | "warn" | "crit" | "info" | "dim" | ""> = {
  REQ: "dim",
  BID: "ok",
  NOBID: "dim",
  TMO: "warn",
  WIN: "ok",
  GAM: "info",
  RND: "ok",
  VIEW: "ok",
  VAST: "info",
  SYNC: "dim",
  ERR: "crit",
  AUC: "",
  EMPTY: "warn",
  HOOK: "warn",
  EVT: "dim",
};
