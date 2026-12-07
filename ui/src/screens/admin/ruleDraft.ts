// The "New local rule" form: what each match field takes and how its text becomes a rule.
//
// A rule with several values in one field matches any of them (OR). Only host suffixes are
// split on commas, because a host never holds one. The other fields take one value per line:
// `sizes=300x250,728x90` is one query value, not two OR'd rules.

import type { RuleDef, RuleMatch } from "../../api/admin";
import { splitLines, splitList } from "./util";

export type FieldSplit = "commas" | "lines" | "none";

export const MATCH_FIELDS: { key: keyof RuleMatch; label: string; hint: string; split: FieldSplit }[] = [
  { key: "host_suffix", label: "Host suffix", hint: "host is it or ends with .it (comma separated)", split: "commas" },
  { key: "host_contains", label: "Host contains", hint: "substring of the host (one per line)", split: "lines" },
  { key: "path_contains", label: "Path contains", hint: "substring of the URL path (one per line)", split: "lines" },
  { key: "path_regex", label: "Path regex", hint: "regular expression searched in the path", split: "none" },
  { key: "query_contains", label: "Query contains", hint: "substring of the query string, e.g. pid=13310 (one per line)", split: "lines" },
];

export interface Draft {
  vendor: string;
  category: string;
  fields: Record<string, string>;
}

export const EMPTY_DRAFT: Draft = { vendor: "", category: "ssp", fields: {} };

export function draftRule(d: Draft): RuleDef {
  const match: RuleMatch = {};
  for (const f of MATCH_FIELDS) {
    const text = (d.fields[f.key] ?? "").trim();
    if (!text) continue;
    if (f.split === "none") {
      match.path_regex = text;
      continue;
    }
    const values = f.split === "commas" ? splitList(text) : splitLines(text);
    if (values.length) match[f.key as Exclude<keyof RuleMatch, "path_regex">] = values.length === 1 ? values[0] : values;
  }
  return { vendor: d.vendor.trim(), category: d.category, match };
}
