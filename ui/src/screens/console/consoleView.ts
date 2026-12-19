// Display logic for the Console screen, kept apart from React so it can be unit tested.

import type { Bucket, ConsoleEntry, ConsoleGroup, GroupRequest, StackFrame } from "../../api/console";
import type { Severity } from "../../components/SeverityGlyph";
import { fmtClock, fmtInt } from "../../components/format";

export const BUCKET_LABEL: Record<Bucket, string> = {
  error: "Errors",
  warning: "Warnings",
  info: "Info",
  verbose: "Verbose",
};

export const LEVEL_WORD: Record<Bucket, string> = {
  error: "ERROR",
  warning: "WARN",
  info: "INFO",
  verbose: "VERBOSE",
};

/** State glyph for a level bucket (spec section 7: never colour alone). */
export function severityOf(bucket: Bucket): Severity {
  if (bucket === "error") return "crit";
  if (bucket === "warning") return "warn";
  if (bucket === "info") return "info";
  return "ref";
}

/** Where a message came from, in words: "console API", "exception", "network log". */
export function sourceLabel(kind: string, source: string | null): string {
  if (kind === "exception") return "exception";
  if (kind === "console") return "console API";
  return source ? `${source} log` : "log";
}

/** The group's sources, joined: "javascript log, network log". */
export function groupSources(g: Pick<ConsoleGroup, "kinds" | "sources">): string {
  if (g.kinds.length === 1 && g.kinds[0] === "exception") return "exception";
  if (g.kinds.length === 1 && g.kinds[0] === "console") return "console API";
  return g.sources.map((s) => (s === "console-api" ? "console API" : s === "exception" ? s : `${s} log`)).join(", ");
}

/** "ad page", "iframe", "worker" (the server's target label) for an entry. */
export function targetLabel(e: Pick<ConsoleEntry, "target">): string {
  const t = e.target;
  if (!t) return "unknown";
  if (t.type === "page" && t.ad_context) return "ad page";
  return t.type ?? "target";
}

/** A URL without its query and fragment, scheme dropped: "api.rlcdn.com/api/identity/envelope". */
export function shortUrl(url: string | null | undefined, max = 80): string {
  if (!url) return "";
  let s = url.replace(/^[a-z]+:\/\//i, "");
  s = s.replace(/[?#].*$/, (m) => (m.length > 1 ? "?…" : ""));
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
}

/** "file.js:12:5" for a console line's source position. The store keeps CDP's 0-based line and
 * column; DevTools and stack traces count from 1, so this adds one to each. */
export function position(url: string | null, line: number | null, col: number | null): string {
  if (!url) return "";
  const file = shortUrl(url, 60);
  if (line === null || line === undefined) return file;
  return col === null || col === undefined ? `${file}:${line + 1}` : `${file}:${line + 1}:${col + 1}`;
}

/** Stack frames as DevTools prints them: "at fn (url:line:col)". CDP lines are 0-based. */
export function stackLines(stack: StackFrame[] | null | undefined): string[] {
  if (!Array.isArray(stack)) return [];
  return stack.map((f) => {
    const fn = f.functionName || "(anonymous)";
    const where = f.url
      ? `${shortUrl(f.url, 100)}:${(f.lineNumber ?? 0) + 1}:${(f.columnNumber ?? 0) + 1}`
      : "native";
    return `at ${fn} (${where})`;
  });
}

/** How many of a group's linked requests failed. The server sends the full count as
 * `failed_linked`. Without it (an older server) the count comes from the listed slots, which are
 * only the busiest eight, so when they hold fewer requests than the group links the unlisted ones
 * are unknown and `failed` is a floor (`exact` is false). */
export function failedLinked(g: Pick<ConsoleGroup, "linked" | "requests" | "failed_linked">): { failed: number; exact: boolean } {
  if (typeof g.failed_linked === "number") return { failed: g.failed_linked, exact: true };
  let failed = 0;
  let listed = 0;
  for (const r of g.requests) {
    listed += r.count;
    if (r.failed) failed += r.count;
  }
  return { failed, exact: listed >= g.linked };
}

/** The grey line under a message: what it links to. */
export function groupNote(g: ConsoleGroup): string {
  const parts: string[] = [];
  if (g.linked > 0) parts.push(`${fmtInt(g.linked)} linked request${g.linked === 1 ? "" : "s"}`);
  const { failed, exact } = failedLinked(g);
  if (failed > 0 && failed === g.linked) parts.push("all failed");
  else if (failed > 0) parts.push(`${exact ? "" : "at least "}${fmtInt(failed)} failed`);
  const levels = Object.entries(g.levels).filter(([, n]) => (n ?? 0) > 0);
  if (levels.length > 1) parts.push(levels.map(([b, n]) => `${fmtInt(n ?? 0)} ${b}`).join(", "));
  if (g.count > 1 && g.first_seen !== null && g.last_seen !== null && g.last_seen > g.first_seen) {
    parts.push(`${fmtRate(g.count, g.last_seen - g.first_seen)}`);
  }
  return parts.join(", ");
}

/** "about 40 / min" or "one every 12 min". */
export function fmtRate(count: number, spanSeconds: number): string {
  if (spanSeconds <= 0 || count < 2) return `${count} time${count === 1 ? "" : "s"}`;
  if (spanSeconds < 60) return `all within ${Math.max(1, Math.round(spanSeconds))} s`;
  const perMin = ((count - 1) / spanSeconds) * 60;
  if (perMin >= 1) return `about ${perMin >= 10 ? Math.round(perMin) : perMin.toFixed(1)} / min`;
  const every = 1 / perMin;
  return `one every ${every >= 10 ? Math.round(every) : every.toFixed(1)} min`;
}

/** The state of a linked request as shown in a cell: "CORS blocked", "401", "failed". */
export function requestState(r: Pick<GroupRequest, "state">): string {
  if (r.state.startsWith("CORS ")) return "CORS blocked";
  return r.state;
}

/** A histogram bin width in words: "20 s", "4 min", "1.5 h". */
export function binLabel(seconds: number): string {
  if (seconds < 90) return `${Math.max(1, Math.round(seconds))} s`;
  if (seconds < 90 * 60) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

/** Bar heights (0..1) for a histogram, scaled to its max. */
export function bars(counts: number[]): number[] {
  const max = Math.max(0, ...counts);
  return counts.map((c) => (max ? c / max : 0));
}

/** Plain-text note for a group, to paste into a ticket or chat ("c" copies it). */
export function groupAsNote(g: ConsoleGroup, sessionId: number | string): string {
  const lines = [
    `${LEVEL_WORD[g.level]} ${g.vendor ?? "Unclassified"}: ${g.count} occurrence${g.count === 1 ? "" : "s"} (YieldScope session ${sessionId})`,
    g.message,
    `first ${fmtClock(g.first_seen)}, last ${fmtClock(g.last_seen)}, ${groupSources(g)}, target ${g.target ?? "unknown"}`,
  ];
  if (g.requests.length) {
    lines.push("Linked requests:");
    for (const r of g.requests) {
      lines.push(`  ${r.method ?? ""} ${r.host ?? ""}${r.path}  ${requestState(r)}  x${r.count}`.trimEnd());
    }
  }
  return lines.join("\n");
}

/** Query-bar feedback text: "7 groups, 414 messages". */
export function feedbackText(groups: number | null, messages: number): string {
  const m = `${fmtInt(messages)} message${messages === 1 ? "" : "s"}`;
  return groups === null ? m : `${fmtInt(groups)} group${groups === 1 ? "" : "s"}, ${m}`;
}

/** The footer line about what the filters hide. */
export function hiddenNote(hidden: { level: number; app: number }): string | null {
  const parts: string[] = [];
  if (hidden.level) parts.push(`${fmtInt(hidden.level)} message${hidden.level === 1 ? "" : "s"} at hidden levels`);
  if (hidden.app) parts.push(`${fmtInt(hidden.app)} app message${hidden.app === 1 ? "" : "s"} (not ad context)`);
  if (!parts.length) return null;
  return `${parts.join(" and ")} hidden by the filter.`;
}
