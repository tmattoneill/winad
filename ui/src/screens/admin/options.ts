// The Settings box of the enrichment source form: one `name: value` per line. Each value keeps
// the type its source reads. The form once saved every value as a string, so `enabled: false`
// became "false" (which the CLI read as on) and a list of domains became one comma string.
//
// Type of a setting, first match wins:
//   1. the names the sources know (enabled, ttl_hours, domains, app_domains, path, mapping)
//   2. the type the setting had when the form opened
//   3. what the text looks like (true/false, a plain number), else text
// A line left as it was keeps its original value untouched, whatever that value is.

type Kind = "flag" | "number" | "list" | "text";

const KNOWN: Record<string, Kind> = {
  enabled: "flag",
  ttl_hours: "number",
  domains: "list",
  app_domains: "list",
  path: "text",
  mapping: "text",
};

const PLAIN_OPTION = /^[a-z_][a-z0-9_]*$/;
const TRUE_WORDS = ["true", "yes", "on"];
const FALSE_WORDS = ["false", "no", "off"];

/** A setting as the text shown after its name. Lists read as "a.com, b.com". */
export function optionText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "boolean" || typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(String).join(", ");
  return JSON.stringify(value);
}

export function optionsText(options: Record<string, unknown>): string {
  return Object.entries(options)
    .filter(([key]) => key !== "key_env")
    .map(([key, value]) => `${key}: ${optionText(value)}`)
    .join("\n");
}

function kindOf(key: string, text: string, original: unknown): Kind {
  const known = KNOWN[key];
  if (known) return known;
  if (typeof original === "boolean") return "flag";
  if (typeof original === "number") return "number";
  if (Array.isArray(original)) return "list";
  if (typeof original === "string") return "text";
  const word = text.toLowerCase();
  if (word === "true" || word === "false") return "flag";
  if (text !== "" && String(Number(text)) === text) return "number";
  return "text";
}

/** Settings from the form text, typed, or a message saying which line is wrong. A setting
 * left empty is dropped; `original` is the source's settings as the form opened. */
export function parseOptions(text: string, original: Record<string, unknown> = {}): Record<string, unknown> | string {
  const out: Record<string, unknown> = {};
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const i = line.indexOf(":");
    const key = (i < 0 ? line : line.slice(0, i)).trim();
    if (!PLAIN_OPTION.test(key)) return `"${key}" is not a setting name (lower case, digits, _).`;
    const value = i < 0 ? "" : line.slice(i + 1).trim();
    if (key in original && optionText(original[key]) === value) {
      out[key] = original[key];
      continue;
    }
    if (value === "") {
      delete out[key];
      continue;
    }
    switch (kindOf(key, value, original[key])) {
      case "flag": {
        const word = value.toLowerCase();
        if (TRUE_WORDS.includes(word)) out[key] = true;
        else if (FALSE_WORDS.includes(word)) out[key] = false;
        else return `"${key}" must be true or false.`;
        break;
      }
      case "number": {
        const number = Number(value);
        if (!Number.isFinite(number) || number < 0) return `"${key}" must be a number.`;
        out[key] = number;
        break;
      }
      case "list": {
        const items = value.split(/[\s,]+/).filter(Boolean);
        if (items.length) out[key] = items;
        else delete out[key];
        break;
      }
      default:
        out[key] = value;
    }
  }
  return out;
}
