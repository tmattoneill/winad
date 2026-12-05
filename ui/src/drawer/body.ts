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

/** Pretty-print JSON when the text parses as JSON (whatever the declared type). */
export function prettyJson(text: string): string | null {
  const t = text.trim();
  if (!t || !(t.startsWith("{") || t.startsWith("[")) || t.length > PRETTY_LIMIT) return null;
  try {
    return JSON.stringify(JSON.parse(t), null, 2);
  } catch {
    return null;
  }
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
