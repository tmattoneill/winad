// Display logic and the client-side filter for the Creatives screen (unit tested).

import type { QueryError } from "../../api/core";
import type { Creative, CreativeKind } from "../../api/creatives";
import { fmtMoney } from "../../components/format";
import { BIDDERS_BID, PREBID_CPM } from "../../components/prices";

/** Image types shown as an <img> from the blob store. SVG is among them: the blob endpoint
 * serves it as an image only to <img> loads (sandboxed, no script, no fetches) and never
 * renders it as a page. Never put SVG in an iframe or inline it as markup. */
const INLINE_IMAGE = new Set([
  "image/png",
  "image/jpeg",
  "image/jpg",
  "image/gif",
  "image/webp",
  "image/avif",
  "image/bmp",
  "image/svg+xml",
]);

export function isInlineImage(c: Pick<Creative, "kind" | "mime_type">): boolean {
  return c.kind === "image" && !!c.mime_type && INLINE_IMAGE.has(c.mime_type.toLowerCase());
}

export const KIND_LABEL: Record<CreativeKind, string> = { image: "Images", video: "Videos", html: "HTML", vast: "VAST" };

/** The placeholder text in a thumbnail that is not shown as an image: "[HTML] 300x250". */
export function placeholder(c: Pick<Creative, "kind" | "mime_type" | "size" | "video">): string[] {
  if (c.kind === "video") return ["▶ VIDEO", c.video?.duration ?? "length unknown"];
  const kind = c.kind === "image" ? (c.mime_type?.replace("image/", "").replace("+xml", "").toUpperCase() ?? "IMAGE") : c.kind.toUpperCase();
  return [`[${kind}]`, c.size ?? "size unknown"];
}

/** "PubMatic via Prebid Server", "Index Exchange", or the image's host vendor. */
export function bidderLine(c: Creative): string {
  if (c.filled === "google") return "Google-filled (no Prebid bid)";
  const bidder = c.bidder_vendor ?? c.bidder;
  if (bidder && c.bid_vendor && c.bid_vendor !== bidder) return `${bidder} via ${c.bid_vendor}`;
  if (bidder) return bidder;
  if (c.vendor) return `${c.vendor} (host, no bid joined)`;
  return c.hosts[0] ?? "no bid joined";
}

/** Which price a creative shows: the Prebid CPM (hook) or the bidder's bid (its response). */
export function priceName(source: Creative["price_source"]): string {
  return source === "hook" ? PREBID_CPM : source === "bid response" ? BIDDERS_BID : "price";
}

/** Price cell: "$1.84" or "–" when nothing was joined; priceName says which price it is. */
export function priceText(c: Pick<Creative, "price" | "currency">): string {
  return c.price === null ? "–" : fmtMoney(c.price, c.currency);
}

/** Advertiser line: declared domains, else where a Google-filled ad's click leads. */
export function advertiserText(c: Creative): string {
  if (c.adomain.length) return `${c.adomain.join(", ")} (adomain)`;
  return c.destination ? `${c.destination} (click destination, not declared)` : "unknown";
}

export function joinLabel(join: Creative["join"], filled?: Creative["filled"]): string {
  if (filled === "google" && join === "markup") return "its URL is in a Google-filled ad's HTML";
  if (filled === "google" && join === "frame") return "drawn by a frame whose request is in a Google-filled ad's HTML";
  if (filled === "google" && join === "nested") return "in a page that a Google-filled ad's frame loaded";
  if (filled === "google" && join === null) return "Google's response for this slot wasn't saved";
  switch (join) {
    case "gam":
      return "the ad's HTML in Google's GAM response (backfill)";
    case "markup":
      return "its URL is in the bid markup";
    case "frame":
      return "drawn by a frame whose request is in the bid markup";
    case "nested":
      return "in a page that the bid's frame loaded";
    case "likely":
      return "likely: the only image of this size loaded just after the win";
    case "vast":
      return "the winning bid's VAST leads to this file";
    case "bid":
      return "markup from a bid response";
    default:
      return "not joined to a bid";
  }
}

const FIELDS = ["adomain", "advertiser", "size", "buyer", "bidder", "vendor", "kind", "host", "crid", "is"] as const;
type Field = (typeof FIELDS)[number];
const TERM = /^(-?)([a-z]+):(.*)$/;

export interface CreativeFilter {
  test: (c: Creative) => boolean;
  errors: QueryError[];
  active: boolean;
}

function has(hay: string | null | undefined, needle: string): boolean {
  return !!hay && hay.toLowerCase().includes(needle);
}

function fieldTest(field: Field, value: string): ((c: Creative) => boolean) | string {
  const v = value.toLowerCase();
  switch (field) {
    case "adomain":
    case "advertiser":
      return (c) => c.adomain.some((d) => has(d, v)) || has(c.destination, v);
    case "size":
      return (c) => (c.size ?? "").toLowerCase() === v;
    case "buyer":
      return (c) => c.buyers.some((b) => has(b, v));
    case "bidder":
      return (c) => has(c.bidder, v) || has(c.bidder_vendor, v);
    case "vendor":
      return (c) => has(c.vendor, v) || has(c.bid_vendor, v) || has(c.bidder_vendor, v);
    case "kind":
      return v === "image" || v === "video" || v === "html" || v === "vast" ? (c) => c.kind === v : `kind takes image, video, html or vast, not ${value}`;
    case "host":
      return (c) => c.hosts.some((h) => has(h, v));
    case "crid":
      return (c) => has(c.crid, v);
    case "is":
      if (v === "priced") return (c) => c.price !== null;
      if (v === "unpriced") return (c) => c.price === null;
      if (v === "won") return (c) => c.won > 0;
      if (v === "google") return (c) => c.filled === "google";
      if (v === "joined") return (c) => c.join !== null;
      return `is: takes priced, unpriced, won, joined or google here, not ${value}`;
  }
}

/** The query bar applied to creatives: free text (advertiser, bidder, vendor, host, buyer),
 * adomain:, size:, buyer:, bidder:, vendor:, kind:, host:, crid:, is:priced|unpriced|won|joined|google;
 * "-" negates, commas OR. Unknown fields come back as errors. */
export function compileCreativeFilter(q: string): CreativeFilter {
  const tests: ((c: Creative) => boolean)[] = [];
  const errors: QueryError[] = [];
  for (const token of q.match(/(?:[^\s"]+|"[^"]*")+/g) ?? []) {
    const t = token.replace(/"/g, "");
    if (!t || t === "-") continue;
    const m = TERM.exec(t);
    let negate: boolean;
    let test: (c: Creative) => boolean;
    if (m && !m[3]!.startsWith("//")) {
      negate = m[1] === "-";
      const field = m[2] as Field;
      if (!FIELDS.includes(field)) {
        errors.push({ term: token, reason: `unknown field '${m[2]}' for creatives` });
        continue;
      }
      const values = m[3]!.split(",").filter(Boolean);
      if (!values.length) {
        errors.push({ term: token, reason: `${field} needs a value` });
        continue;
      }
      const parts = values.map((v) => fieldTest(field, v));
      const bad = parts.find((p) => typeof p === "string");
      if (typeof bad === "string") {
        errors.push({ term: token, reason: bad });
        continue;
      }
      const fns = parts as ((c: Creative) => boolean)[];
      test = (c) => fns.some((f) => f(c));
    } else {
      negate = t.startsWith("-") && t.length > 1;
      const needle = (negate ? t.slice(1) : t).toLowerCase();
      test = (c) =>
        c.adomain.some((d) => has(d, needle)) ||
        has(c.destination, needle) ||
        has(c.video?.title, needle) ||
        has(c.video?.advertiser, needle) ||
        has(c.bidder, needle) ||
        has(c.bidder_vendor, needle) ||
        has(c.bid_vendor, needle) ||
        has(c.vendor, needle) ||
        c.hosts.some((h) => has(h, needle)) ||
        c.buyers.some((b) => has(b, needle));
    }
    tests.push(negate ? (c) => !test(c) : test);
  }
  return { test: (c) => tests.every((f) => f(c)), errors, active: tests.length > 0 };
}

/** Lay items out under their group headers, keeping the server's order. */
export function sections(items: Creative[]): { key: string | null; items: Creative[] }[] {
  const out: { key: string | null; items: Creative[] }[] = [];
  for (const item of items) {
    const last = out[out.length - 1];
    if (last && last.key === item.group) last.items.push(item);
    else out.push({ key: item.group, items: [item] });
  }
  return out;
}

/** Plain-text note for a creative ("c" copies it). */
export function creativeAsNote(c: Creative, sessionId: number | string): string {
  return [
    `Creative ${c.kind} ${c.size ?? ""} served ${c.served}x (WinAd session ${sessionId})`.replace(/\s+/g, " "),
    `advertiser: ${advertiserText(c)}`,
    `bidder: ${bidderLine(c)}`,
    `buyer: ${c.buyers.join(", ") || "unknown"}`,
    `${priceName(c.price_source)}: ${priceText(c)}`,
    `crid: ${c.crid ?? "–"}`,
    c.video ? `video: ${c.video.title ?? "untitled"} ${c.video.url}` : `sha256: ${c.sha256}`,
  ].join("\n");
}
