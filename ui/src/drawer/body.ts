// How a captured body is shown: pretty JSON, XML/HTML/JS as plain text, images from the
// blob store as <img> (SVG too, with its markup as text below; never inlined), everything else as a size line. Nothing captured is ever rendered as markup
// or allowed to load remote resources (principle 1: observe, never modify).

import type { Body } from "../api/core";

export type BodyView =
  | { kind: "empty"; note: string }
  | { kind: "json"; text: string }
  | { kind: "text"; text: string; language: "xml" | "html" | "js" | "css" | "form" | "text" }
  | { kind: "image"; sha256: string; mime: string; text?: string }
  | { kind: "binary"; note: string };

const PRETTY_LIMIT = 2_000_000; // characters; larger JSON is shown as-is

export function languageOf(mime: string | null | undefined, text: string): "xml" | "html" | "js" | "css" | "form" | "text" {
  const m = (mime ?? "").toLowerCase();
  if (m.includes("html")) return "html";
  if (m.includes("xml") || /^\s*<\?xml|^\s*<VAST/i.test(text)) return "xml";
  if (m.includes("javascript") || m.includes("ecmascript")) return "js";
  if (m.includes("css")) return "css";
  if (m.includes("x-www-form-urlencoded")) return "form";
  if (/^\s*<(!doctype|html)/i.test(text)) return "html";
  return "text";
}

const INDENT = "  ";
const WHITESPACE = /[ \t\n\r]*/y;
// A number or literal (true, false, null): everything up to the next structural character.
const BARE_TOKEN = /[^ \t\n\r{}[\],:"]+/y;

/** Re-indent well-formed JSON text. Every token is copied as it arrived (strings with their
 * escapes, numbers with their digits, keys in their order, repeated keys); only the whitespace
 * between tokens changes. Parsing and printing would round big integers, drop a trailing zero,
 * reorder numeric keys, merge repeated keys and decode escapes: the viewer must not do that. */
function reindent(text: string): string {
  const out: string[] = [];
  const end = text.length;
  let depth = 0;
  let at = 0;
  const lineBreak = () => out.push("\n" + INDENT.repeat(depth));
  const skipWhitespace = (from: number): number => {
    WHITESPACE.lastIndex = from;
    return from + (WHITESPACE.exec(text)?.[0].length ?? 0);
  };
  while (at < end) {
    const ch = text.charAt(at);
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") {
      at = skipWhitespace(at);
    } else if (ch === '"') {
      let stop = at + 1;
      while (stop < end && text.charAt(stop) !== '"') stop += text.charAt(stop) === "\\" ? 2 : 1;
      out.push(text.slice(at, stop + 1));
      at = stop + 1;
    } else if (ch === "{" || ch === "[") {
      const close = ch === "{" ? "}" : "]";
      const next = skipWhitespace(at + 1);
      if (text.charAt(next) === close) {
        out.push(ch + close);
        at = next + 1;
      } else {
        depth += 1;
        out.push(ch);
        lineBreak();
        at += 1;
      }
    } else if (ch === "}" || ch === "]") {
      depth -= 1;
      lineBreak();
      out.push(ch);
      at += 1;
    } else if (ch === ",") {
      out.push(",");
      lineBreak();
      at += 1;
    } else if (ch === ":") {
      out.push(": ");
      at += 1;
    } else {
      BARE_TOKEN.lastIndex = at;
      const token = BARE_TOKEN.exec(text)?.[0] ?? ch;
      out.push(token);
      at += token.length;
    }
  }
  return out.join("");
}

/** Pretty-print JSON when the text is well-formed JSON (whatever the declared type), without
 * changing any value in it. Returns null for anything else, so the caller shows the raw text. */
export function prettyJson(text: string): string | null {
  const t = text.trim();
  if (!t || !(t.startsWith("{") || t.startsWith("[")) || t.length > PRETTY_LIMIT) return null;
  try {
    JSON.parse(t); // only a well-formedness check; the parsed value is thrown away
  } catch {
    return null;
  }
  return reindent(t);
}

export function bodyView(body: Body | null | undefined): BodyView {
  if (!body) return { kind: "empty", note: "No body was captured." };
  if (body.is_image && body.blob_sha256 && body.mime_type) {
    const view: BodyView = { kind: "image", sha256: body.blob_sha256, mime: body.mime_type };
    // SVG is markup as well as an image: keep its source readable (as text, never rendered)
    if (body.mime_type === "image/svg+xml" && body.encoding === "text" && body.text !== null) view.text = body.text;
    return view;
  }
  if (body.encoding === "text" && body.text !== null) {
    const json = prettyJson(body.text);
    if (json !== null) return { kind: "json", text: json };
    return { kind: "text", text: body.text, language: languageOf(body.mime_type, body.text) };
  }
  if (body.encoding === "base64") {
    return { kind: "binary", note: `Binary ${body.mime_type ?? "data"}, ${body.size ?? "?"} bytes.` };
  }
  if (body.error) return { kind: "empty", note: `Not captured: ${body.error}` };
  return { kind: "empty", note: `Only metadata kept (${body.mime_type ?? "unknown type"}, ${body.size ?? "?"} bytes).` };
}

export function prettyAny(value: unknown): string {
  if (typeof value === "string") return prettyJson(value) ?? value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}
