// Small helpers shared by the Admin tabs.

import { ApiError } from "../../api/client";

export function errorText(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  return e instanceof Error ? e.message : String(e);
}

/** "a.com, b.com\nc.com" -> ["a.com", "b.com", "c.com"] */
export function splitList(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

/** A match value (string or list) as editable text. */
export function joinList(value: string | string[] | undefined): string {
  if (value === undefined) return "";
  return Array.isArray(value) ? value.join(", ") : value;
}
