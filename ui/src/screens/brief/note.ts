// "Copy as note" (spec section 4): a plain-text summary of one finding with its numbers,
// ready to paste into a message to the wrapper or an SSP. No markup, no IDs from the capture
// beyond what the finding already states.

import type { Finding, FindingSeverity, Impact } from "../../api/findings";
import { fmtInt, fmtMoney, fmtMs } from "../../components/format";

export const SEVERITY_LABEL: Record<FindingSeverity, string> = {
  critical: "CRIT",
  warn: "WARN",
  info: "INFO",
  insight: "INSIGHT",
};

export interface NoteContext {
  sessionId: number;
  sessionLabel?: string | null;
  /** e.g. "29 Nov 2026 12:11"; left out when not given. */
  when?: string | null;
}

/** The impact in words, e.g. "309 wasted requests; 40% of auctions affected". */
export function impactText(impact: Impact): string {
  const parts: string[] = [];
  if (impact.wasted_requests) parts.push(`${fmtInt(impact.wasted_requests)} wasted requests`);
  if (impact.auctions_share !== undefined && impact.auctions_share !== null) {
    const affected = impact.auctions_affected !== undefined ? ` (${fmtInt(impact.auctions_affected)})` : "";
    parts.push(`${Math.round(impact.auctions_share * 100)}% of auctions affected${affected}`);
  }
  if (impact.latency_ms) parts.push(`latency ${fmtMs(impact.latency_ms)}`);
  for (const v of impact.value_at_risk ?? []) {
    parts.push(`value at risk ${fmtMoney(v.value, v.currency)}${v.upper_bound ? " (upper bound)" : ""}`);
  }
  return parts.join("; ");
}

/** Where the evidence came from and how many rows the saved query returns. */
export function evidenceText(f: Finding): string {
  const e = f.evidence;
  let text = `${e.label} (${e.source})`;
  if (e.query) {
    text += `. Query: ${e.query}`;
    if (e.rows !== null && !e.exact) text += ` (${fmtInt(e.rows)} rows${e.note ? `: ${e.note}` : ""})`;
  }
  return text;
}

export function noteText(f: Finding, ctx: NoteContext): string {
  const session = `WinAd session #${ctx.sessionId}${ctx.sessionLabel ? ` (${ctx.sessionLabel})` : ""}`;
  const lines = [`[${SEVERITY_LABEL[f.severity]}] ${f.title}`, f.detail, `Evidence: ${evidenceText(f)}`];
  const impact = impactText(f.impact);
  if (impact) lines.push(`Impact: ${impact}`);
  lines.push(`Next: ${f.next_action}`);
  lines.push(`${session}${ctx.when ? `, ${ctx.when}` : ""}; rule ${f.rule}`);
  return lines.join("\n");
}

/** Copy text to the clipboard; resolves false when the browser refuses. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to the textarea route
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}
