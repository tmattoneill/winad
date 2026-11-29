// Words and glyphs for auction results (colour is never the only signal, spec section 7).

import type { AuctionResult, AuctionRow, UnitRef } from "../../api/auctions";

export interface ResultLabel {
  glyph: string;
  text: string;
  tone: "ok" | "warn" | "crit" | "info" | "mute";
  title: string;
}

export const RESULT_LABELS: Record<AuctionResult, ResultLabel> = {
  viewable: { glyph: "✓", text: "viewable", tone: "ok", title: "Prebid won, the slot rendered and GPT reported it viewable" },
  rendered: { glyph: "✓", text: "rendered", tone: "ok", title: "Prebid won and the slot rendered (not reported viewable)" },
  lost_to_gam: { glyph: "i", text: "lost to GAM", tone: "info", title: "Bids came in, but GAM filled the slot with something else" },
  unpriced: { glyph: "i", text: "unpriced", tone: "mute", title: "GAM filled the slot with no Prebid bid: value unknown, not zero" },
  empty: { glyph: "▲", text: "empty slot", tone: "warn", title: "GPT rendered the slot empty" },
  open: { glyph: "…", text: "open", tone: "mute", title: "No auctionEnd seen (still running, or the capture stopped first)" },
  no_bids: { glyph: "▲", text: "no bids", tone: "warn", title: "No bidder bid in time and nothing rendered" },
  won_no_render: { glyph: "●", text: "no render", tone: "crit", title: "Prebid won but no render was seen" },
  no_render: { glyph: "▲", text: "no render", tone: "warn", title: "GAM was called but no render was seen" },
  no_gam: { glyph: "▲", text: "no GAM call", tone: "warn", title: "Bids came in but no GAM request was joined" },
  inferred: { glyph: "?", text: "inferred", tone: "mute", title: "Grouped from request timing (no Prebid hooks): wins and renders unknown" },
};

export function resultLabel(r: AuctionResult): ResultLabel {
  return RESULT_LABELS[r] ?? { glyph: "?", text: r, tone: "mute", title: r };
}

/** "/123/medaltv_desktop_336x280_1" -> "medaltv_desktop_336x280_1"; code when no path. */
export function unitName(u: UnitRef | { code: string | null; gpt_path: string | null }): string {
  const path = u.gpt_path;
  if (path) return path.split("/").filter(Boolean).pop() ?? path;
  return u.code ?? "?";
}

export function unitsText(row: AuctionRow): string {
  const names = [...new Set(row.ad_units.map(unitName))];
  return names.length ? names.join(", ") : "–";
}

export function refreshText(row: AuctionRow): string {
  const idx = row.ad_units.map((u) => u.refresh_index).filter((v): v is number => v !== null);
  if (!idx.length) return "–";
  return `#${Math.max(...idx)}`;
}

export function shortId(id: string): string {
  return id.startsWith("inferred-") ? id : `${id.slice(0, 8)}…`;
}
