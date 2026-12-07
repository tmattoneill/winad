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

/** One value per line: commas and spaces stay inside the value.
 * "sizes=300x250,728x90\nslot=a b" -> ["sizes=300x250,728x90", "slot=a b"] */
export function splitLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
}

/** A match value (string or list) as editable text. */
export function joinList(value: string | string[] | undefined): string {
  if (value === undefined) return "";
  return Array.isArray(value) ? value.join(", ") : value;
}
